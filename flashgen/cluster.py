"""Build a FLASH setup on the cluster and submit it with Slurm.

The workflow is a list of small steps (see plan()); each one is a short bash script
that runs on the login node, so they can be run one by one or all at once:

  stage       upload generated files + job scripts (tar over ssh) to ~/.flashgen_stage/<sim>
  copy_setup  -> <flash_dir>/source/Simulation/SimulationMain/<sim>/
  setup       inside the build container: ./setup ... -objdir=obj_<sim>
  make        inside the build container: make -j N
  run_folder  new run folder <run_base>/<run_name>/ with flash4, flash.par and job scripts
  tables      EOS/opacity tables into the run folder
  submit      cd <run folder> && ./flash-job.sh submit -c ... -r ... -m ... -q ...

Everything runs over plain `ssh` (ProxyCommand for the jump host, skipped when the GUI
already runs on it), so the keys / agent / Kerberos ticket / ~/.ssh/config of the user are
used. Connection settings are personal and stored in
~/.flashgen/cluster.yaml; job settings (cores, queue, time) belong to the project.
"""
from __future__ import annotations

import copy
import functools
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

import yaml

from .generator import (extra_sources, generate, make_config, make_customize_prolong, make_data, make_init,
                        make_initblock, make_makefile, setup_command, table_files)
from .model import Project, _from_plain, _to_plain

SETTINGS_FILE = os.path.join(os.path.expanduser("~"), ".flashgen", "cluster.yaml")

FLASH_IMAGE = "/cvmfs/phelix.gsi.de/sifs/cpu/dev/rlx9_ompi_ucx_flash.sif"
# what the alias `pp-dask` (~/.bashrc on the GSI cluster) runs, without its final `bash -l`
GSI_CONTAINER = ("singularity exec -B /usr/lib64/slurm -B /etc/slurm -B /var/run/munge "
                 "-B /var/spool/slurm -B /var/lib/sss/pipes -B /cvmfs -B /lustre " + FLASH_IMAGE)


@dataclass
class ClusterSettings:
    """Personal connection settings (not stored in the project)."""
    login_host: str = ""             # cluster login node, e.g. login.example.org
    jump_host: str = ""              # optional, e.g. user@gateway.example.org
    user: str = ""                   # cluster user name (empty: ssh default)
    ssh_options: str = ""            # extra options; BatchMode and ConnectTimeout are always set
    ssh_command: str = "ssh"
    # build
    flash_dir: str = "~/FLASH4.8"    # FLASH installation on the cluster
    # optional own folder for the simulation sources, e.g. /u/USER/WorkDirectory/Simulations.
    # The files go to <sim_base>/<sim>; SimulationMain/<sim> becomes a link to it.
    sim_base: str = ""
    # ./setup -site=<site>; empty = the login host (e.g. virgo4.hpc.gsi.de)
    site: str = ""
    # finished builds (flash4 + build.json + sources), one folder per build
    build_library: str = "/u/USER/WorkDirectory/flash_builds"
    # command that runs its argument inside the build container. The build command is
    # appended as:  <container_command> bash -lc '<setup or make>'
    # Empty: build without a container.
    container_command: str = GSI_CONTAINER
    make_jobs: int = 8
    # run
    run_base: str = "/lustre/phx/USER"            # personal lustre folder
    table_store: str = "/lustre/phx/USER/tables"  # where the EOS/opacity tables live
    run_image: str = FLASH_IMAGE
    bind_paths: str = "/lustre/phx/USER,/cvmfs"
    mail: str = ""                   # Slurm --mail-user (empty: no mail)

    def target(self) -> str:
        return f"{self.user}@{self.login_host}" if self.user else self.login_host

    def expand(self, s: str) -> str:
        return s.replace("USER", self.user) if self.user else s

    @classmethod
    def load(cls, path: str = SETTINGS_FILE) -> "ClusterSettings":
        try:
            with open(path, encoding="utf-8") as f:
                return _from_plain(cls, yaml.safe_load(f) or {})
        except FileNotFoundError:
            return cls()

    def save(self, path: str = SETTINGS_FILE) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            yaml.safe_dump(_to_plain(self), f, sort_keys=False)


@dataclass
class Steps:
    """Switch whole groups of steps on/off."""
    upload: bool = True
    build: bool = True
    prepare: bool = True
    submit: bool = True


# ---------------------------------------------------------------- job scripts
def tables_on_node(p: Project) -> bool:
    return p.job.tables_location == "node_tmp"


JOB_SCRIPT = "flash-job.sh"


def job_scripts(p: Project, s: ClusterSettings) -> dict[str, str]:
    """One job script with sub-commands, replacing submit.sh, run-file.sh, execute.sh,
    flash-initialize.sh and flash-finalize.sh:

      ./flash-job.sh [submit] [-c ranks] [-r ranks/node] [-m mem] [-q queue]   (login node)
      run    Slurm batch part (what run-file.sh did); sbatch calls it
      init   copy the tables to /tmp/$USER, once per node   (flash-initialize.sh)
      exec   start flash4 inside the container              (execute.sh)
      fini   remove the tables from /tmp/$USER again        (flash-finalize.sh)
    """
    j = p.job
    tables = " ".join(os.path.basename(t) for t in table_files(p))
    mail = (f"--mail-type ALL --mail-user {s.mail} " if s.mail else "")
    node = tables_on_node(p)
    if node:
        run_body = ('  srun --export=ALL "$SELF" init\n'
                    '  srun --export=ALL singularity exec "$CONT" "$SELF" exec\n'
                    '  srun --export=ALL "$SELF" fini\n')
        where = "EOS/opacity tables: run folder -> /tmp/$USER on every node (see flash.par)"
    else:
        run_body = '  srun --export=ALL singularity exec "$CONT" "$SELF" exec\n'
        where = "EOS/opacity tables: read from this run folder (see flash.par)"
    script = f"""#!/usr/bin/env bash
# Generated by flashgen for {p.sim_name}
# {where}
#
# Usage (in the run folder, on the login node):
#   ./{JOB_SCRIPT} [submit] [-c <mpi ranks>] [-r <ranks per node>] [-m <mem per cpu>] [-q <queue>]
# Sub-commands used by the job itself: run, init, exec, fini

CMD=submit
case "${{1:-}}" in
  submit|run|init|exec|fini ) CMD=$1; shift ;;
esac
# sbatch runs a copy of this file, so always call the one in the run folder
SELF="${{SLURM_SUBMIT_DIR:-$PWD}}/{JOB_SCRIPT}"
TABLES="{tables}"
FLASH_TMP="/tmp/$USER"

case "$CMD" in

submit)
  CLIENT={j.ntasks}
  RANK={j.ranks_per_node}
  MEMORY={j.mem_per_cpu}
  QUEUE={j.partition}
  while true; do
    case "${{1:-}}" in
      -c | --client ) CLIENT=$2; shift 2 ;;
      -r | --ranks ) RANK=$2; shift 2 ;;
      -m | --memory ) MEMORY="$2"; shift 2 ;;
      -q | --queue ) QUEUE="$2"; shift 2 ;;
      -- ) shift; break ;;
      * ) break ;;
    esac
  done
  if [[ $RANK -eq 0 ]] || [[ $CLIENT -eq 0 ]]; then
    echo "$0 [submit] -c <number_of_mpi_ranks> -r <mpi_ranks_per_node> -q <queue> -m <memory>"
    exit 1
  fi
  echo 'tasks: ' $CLIENT ' per node: ' $RANK ' mem_per_cpu: ' $MEMORY ' on queue: ' $QUEUE
  sbatch --ntasks $CLIENT --ntasks-per-node $RANK --no-requeue --job-name {j.job_name or p.sim_name} \\
    --mem-per-cpu $MEMORY {mail}--time {j.time} --partition=$QUEUE \\
    -D . -o %j.out.log -e %j.err.log "$SELF" run
  ;;

run)
  set -x
  export OMP_NUM_THREADS=1
  export CONT={s.run_image}
  export APPTAINER_BINDPATH={s.expand(s.bind_paths)}
  export APPTAINER_SHARENS=true
  export APPTAINER_CONFIGDIR=/tmp/$USER
{run_body}  ;;

init)
  if [ "$SLURM_LOCALID" -eq "0" ]; then
    mkdir -p "$FLASH_TMP"
    for f in $TABLES; do
      cp "$SLURM_SUBMIT_DIR/$f" "$FLASH_TMP/"
    done
    echo " Flash table files copied on " $(hostname) " node: " $SLURM_NODEID " local_id: " $SLURM_LOCALID
  fi
  ;;

exec)
  export LD_PRELOAD=/usr/local/lib/libdarshan.so:/usr/local/lib/libhdf5_hl.so:/usr/local/lib/libhdf5_hl_fortran.so:/usr/local/lib/libhdf5.so
  # Darshan
  #export DARSHAN_LOG_PATH=<where_the_darshan_logs_should_be_written>
  ./flash4
  ;;

fini)
  if [ "$SLURM_LOCALID" -eq "0" ]; then
    for f in $TABLES; do
      rm -f "${{FLASH_TMP:?}}/${{f:?}}"
    done
    echo " Flash table files removed on " $(hostname) " node: " $SLURM_NODEID " local_id: " $SLURM_LOCALID
  fi
  ;;
esac
"""
    return {JOB_SCRIPT: script}


def default_run_name(p: Project) -> str:
    return f"{p.sim_name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"


def check(p: Project, s: ClusterSettings) -> list[str]:
    """Problems that stop the workflow (empty = OK)."""
    err = []
    if not s.login_host.strip():
        err.append("Cluster: no login host set.")
    if not s.flash_dir.strip():
        err.append("Cluster: no FLASH directory set.")
    if "USER" in s.expand(s.run_base) or "USER" in s.expand(s.table_store):
        err.append("Cluster: set your user name (paths still contain 'USER').")
    return err


def for_cluster(p: Project, s: ClusterSettings) -> Project:
    """Copy of the project as it is built for the cluster.

    tables_location "run_dir" (default): the tables are copied into the run folder, where
    flash4 is started inside the container, and flash.par names them without a path.
    "node_tmp": "flash-job.sh init" copies them to /tmp/<user> on every node."""
    q = copy.deepcopy(p)
    q.site = s.site.strip() or s.login_host.strip()
    if tables_on_node(q):
        q.output.cluster_table_dir = f"/tmp/{s.user}" if s.user else "/tmp"
    else:
        q.output.cluster_table_dir = ""
    q.output.copy_datafiles = False      # the tables come from the table store, not setup
    return q


# ---------------------------------------------------------------- build library
def _strip_defaults(config: str) -> str:
    """Config without the default values of PARAMETERs: flash.par sets all of them."""
    out = []
    for line in config.splitlines():
        if line.startswith("PARAMETER"):
            line = " ".join(line.split()[:3])
        elif line.startswith("#") or line.startswith("D "):
            continue
        out.append(line)
    return "\n".join(out)


def build_parts(p: Project) -> dict[str, str]:
    """Everything that is compiled into flash4 (numbers in flash.par are not)."""
    sim = re.compile(r"\b" + re.escape(p.sim_name) + r"\b")
    # -site only picks compiler settings; the binary does not depend on its name
    parts = {"setup": " ".join(t for t in setup_command(p).split() if not t.startswith("-site=")),
             "Config": _strip_defaults(make_config(p)),
             "Simulation_data.F90": make_data(p),
             "Simulation_init.F90": make_init(p),
             "Simulation_initBlock.F90": make_initblock(p),
             "Simulation_customizeProlong.F90": make_customize_prolong(p),
             "Makefile": make_makefile(p)}
    parts.update(extra_sources(p))
    # the simulation name is not compiled into anything that matters
    return {k: sim.sub("<SIM>", v) for k, v in parts.items()}


def build_fingerprint(p: Project) -> str:
    """Same fingerprint = the same flash4 can run this project (only flash.par differs)."""
    h = hashlib.sha256()
    for k, v in build_parts(p).items():
        h.update(k.encode() + b"\0" + "\n".join(l.rstrip() for l in v.splitlines()).encode()
                 + b"\0")
    return h.hexdigest()[:12]


def build_name(p: Project) -> str:
    return f"{p.sim_name}_{build_fingerprint(p)[:8]}"


def build_record(p: Project, s: ClusterSettings) -> dict:
    return {"name": build_name(p), "sim": p.sim_name, "fingerprint": build_fingerprint(p),
            "setup_command": setup_command(p), "flash_dir": s.flash_dir,
            "species": [m.name for m in p.materials],
            "regions": [f"{r.material}:{r.shape}" for r in p.regions],
            "made_by": "flashgen"}


def setup_options(cmd: str) -> dict[str, str]:
    """Split a setup line into {option: value} (sim name under 'simulation')."""
    toks = cmd.split()
    out = {}
    if len(toks) > 2:
        out["simulation"] = toks[2]
    for t in toks[3:]:
        if t.startswith(("-objdir=", "-site=")):
            continue
        k, _, v = t.partition("=")
        out[k] = v or "on"
    return out


def compare_build(entry: dict, p: Project) -> list[str]:
    """Differences between a library build and the current project (empty = compatible)."""
    if entry.get("fingerprint") == build_fingerprint(p):
        return []
    diffs = []
    a, b = setup_options(entry.get("setup_command", "")), setup_options(setup_command(p))
    for k in sorted(set(a) | set(b)):
        if k == "simulation":
            continue
        if a.get(k) != b.get(k):
            diffs.append(f"setup {k}: build has {a.get(k, '(not set)')}, "
                         f"project needs {b.get(k, '(not set)')}")
    if entry.get("species") and entry["species"] != [m.name for m in p.materials]:
        diffs.append(f"materials: build has {', '.join(entry['species'])}, project has "
                     f"{', '.join(m.name for m in p.materials)}")
    regs = [f"{r.material}:{r.shape}" for r in p.regions]
    if entry.get("regions") is not None and entry.get("regions") != regs:
        diffs.append("regions (number, shape or material) differ, and they are compiled "
                     "into Simulation_initBlock")
    if not diffs:
        diffs.append("the compiled source files differ (e.g. a different flashgen version "
                     "or hand edits)")
    return diffs


def list_builds(s: ClusterSettings, log: Callable[[str], None]) -> list[dict] | None:
    """build.json of every build in the library (newest first)."""
    lib = shlex.quote(s.expand(s.build_library).rstrip("/"))
    cmd = (f"for d in $(ls -1dt {lib}/*/ 2>/dev/null); do "
           "if [ -f \"$d/build.json\" ] && [ -x \"$d/flash4\" ]; then "
           "echo \"@@BUILD $d\"; cat \"$d/build.json\"; echo; fi; done; echo @@END")
    rc, out = _ssh(s, cmd, None, lambda _l: None)
    if rc != 0 or "@@END" not in out:
        log(out.strip() or f"ssh failed (exit code {rc})")
        return None
    builds = []
    for chunk in out.split("@@BUILD ")[1:]:
        path, _, body = chunk.partition("\n")
        body = body.split("@@END")[0]
        try:
            d = json.loads(body)
        except ValueError:
            d = {}
        d.setdefault("name", os.path.basename(path.strip().rstrip("/")))
        builds.append(d)
    return builds


GROUPS = {"stage": "upload", "copy_setup": "upload", "setup": "build", "make": "build",
          "run_folder": "prepare", "tables": "prepare", "submit": "submit",
          "cleanup": "prepare", "save_build": "build", "use_build": "build"}


@dataclass
class RemoteStep:
    key: str
    title: str
    script: str               # bash that runs on the login node (ssh … bash -s)
    upload: bool = False      # True: stdin is the staged tar.gz and script is one command
    enabled: bool = True
    status: str = ""          # "", "running", "ok", "failed"


def plan(p: Project, s: ClusterSettings, run_name: str) -> list[RemoteStep]:
    """The workflow as single steps. p must already be for_cluster(p, s)."""
    q = shlex.quote
    sim = p.sim_name
    objdir = f"obj_{sim}"
    run_dir = f"{s.expand(s.run_base).rstrip('/')}/{run_name}"
    stage = f'"${{HOME:?}}/.flashgen_stage/{sim}"'
    tables = [os.path.basename(t) for t in table_files(p)]
    j = p.job
    lib = s.expand(s.build_library).rstrip("/")
    reuse = bool(j.build.strip())
    rec = build_record(p, s)
    js = json.dumps(rec, indent=2).replace("\\", "\\\\").replace("$", "\\$").replace("`", "\\`")
    pre = "\n".join(["set -euo pipefail",
                     f"FLASH_DIR={s.flash_dir}",     # unquoted on purpose: allow ~ and $HOME
                     f"STAGE=$HOME/.flashgen_stage/{sim}",
                     f"RUN_DIR={q(run_dir)}",
                     f"OBJ={q(objdir)}",
                     f"LIB={q(lib)}"]
                    + ([f"BUILD={q(lib + '/' + p.job.build)}"] if reuse else [])) + "\n"

    def in_container(cmd: str) -> str:
        # </dev/null: the container must not read the rest of the script from stdin
        if s.container_command.strip():
            return f"{s.container_command} bash -lc {q(cmd)} </dev/null"
        return f"bash -lc {q(cmd)} </dev/null"

    where = " (in the build container)" if s.container_command.strip() else ""
    table_lines = [f'if [ -f "$STAGE/setup/{t}" ]; then cp "$STAGE/setup/{t}" "$RUN_DIR"/; '
                   f"else cp {q(s.expand(s.table_store).rstrip('/') + '/' + t)} \"$RUN_DIR\"/; fi"
                   for t in tables]
    main = f"$FLASH_DIR/source/Simulation/SimulationMain/{sim}"
    if s.sim_base.strip():
        base = s.expand(s.sim_base.strip()).rstrip("/")
        sim_dest = f"{base}/{sim} (linked from SimulationMain)"
        copy_lines = [
            f'SIMDIR={q(base + "/" + sim)}',
            f'LINK="{main}"',
            'mkdir -p "$SIMDIR"',
            'cp "$STAGE"/setup/* "$SIMDIR"/',
            '# FLASH setup only looks in SimulationMain, so put a link there',
            'if [ -e "$LINK" ] && [ ! -L "$LINK" ]; then',
            '  echo "$LINK is a real folder; move or delete it, then run this step again"; exit 1',
            'fi',
            'ln -sfn "$SIMDIR" "$LINK"',
            'ls -l "$LINK"',
            'ls -l "$SIMDIR"']
    else:
        sim_dest = f"SimulationMain/{sim}"
        copy_lines = [
            f'SIMDIR="{main}"',
            'mkdir -p "$SIMDIR"',
            'cp "$STAGE"/setup/* "$SIMDIR"/',
            'ls -l "$SIMDIR"']
    steps = [
        RemoteStep("stage", "Upload generated files and job scripts",
                   f"rm -rf {stage} && mkdir -p {stage} && tar xzf - -C {stage} && ls -R {stage}",
                   upload=True),
        RemoteStep("copy_setup", f"Copy setup to {sim_dest}", pre + "\n".join(copy_lines)),
        RemoteStep("setup", "FLASH setup" + where, pre + in_container(
            f"set -e; cd {s.flash_dir} && {setup_command(p)} -objdir={objdir}")),
        RemoteStep("make", "Compile (make)" + where, pre + in_container(
            f"set -e; cd {s.flash_dir}/{objdir} && make -j {int(s.make_jobs)} && ls -l flash4")
            + "\n" + 'test -x "$FLASH_DIR/$OBJ/flash4" || { echo "flash4 was not built"; exit 1; }'),
        RemoteStep("run_folder", "Create run folder" + (f" with build {p.job.build}"
                                                         if reuse else ""), pre + "\n".join([
            'mkdir -p "$RUN_DIR"',
            f'cp "$BUILD"/flash4 "$RUN_DIR"/' if reuse else 'cp "$FLASH_DIR/$OBJ/flash4" "$RUN_DIR"/',
            'cp "$STAGE"/setup/flash.par "$RUN_DIR"/',
            'cp "$STAGE"/jobs/* "$RUN_DIR"/',
            'chmod +x "$RUN_DIR"/*.sh',
            'ls -l "$RUN_DIR"'])),
        RemoteStep("tables", "Copy EOS/opacity tables into the run folder",
                   pre + "\n".join(table_lines + ['ls -l "$RUN_DIR"'])),
        RemoteStep("submit", f"Submit ({JOB_SCRIPT})", pre + "\n".join([
            'cd "$RUN_DIR"',
            f"./{JOB_SCRIPT} submit </dev/null -c {int(j.ntasks)} -r {int(j.ranks_per_node)} "
            f"-m {q(j.mem_per_cpu)} -q {q(j.partition)}"])),
        RemoteStep("cleanup", "Delete the temporary upload folder",
                   pre + 'rm -rf "${STAGE:?}"\necho "deleted $STAGE"'),
    ]
    save = RemoteStep("save_build", f"Save build to the library as {rec['name']}", pre + "\n".join([
        f'DEST="$LIB/{rec["name"]}"',
        'mkdir -p "$DEST/source"',
        'cp "$FLASH_DIR/$OBJ/flash4" "$DEST"/',
        'for f in Config Makefile setup_command.txt flash.par "$STAGE"/setup/*.F90; do',
        '  f=$(basename "$f"); cp "$STAGE/setup/$f" "$DEST/source/" 2>/dev/null || true',
        'done',
        "cat > \"$DEST/build.json\" <<EOF_BUILD",
        js[:-2] + f',\n  "built": "$(date \'+%Y-%m-%d %H:%M\')",\n  "built_on": "$(hostname)"\n}}',
        "EOF_BUILD",
        'ls -l "$DEST" && cat "$DEST/build.json"']))
    if reuse:
        check = RemoteStep("use_build", f"Check build {j.build} in the library", pre + "\n".join([
            'test -x "$BUILD/flash4" || { echo "no flash4 in $BUILD"; exit 1; }',
            'cat "$BUILD/build.json" 2>/dev/null || true']))
        steps = [st for st in steps if st.key not in ("copy_setup", "setup", "make")]
        steps.insert(1, check)
    else:
        i = [st.key for st in steps].index("make")
        steps.insert(i + 1, save)
    return steps


def filter_plan(steps: list[RemoteStep], groups: Steps) -> list[RemoteStep]:
    """Switch steps on/off by group (upload, build, prepare, submit)."""
    for st in steps:
        st.enabled = getattr(groups, GROUPS[st.key]) or (st.key == "stage" and groups.prepare)
    return steps


# ---------------------------------------------------------------- ssh runner
# Never let ssh ask for a password or a host key: there is no terminal to answer in
# (on Windows the prompt would appear in the console window and the GUI would hang).
FORCED_OPTIONS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=20"]


def _split(cmd: str) -> list[str]:
    return shlex.split(cmd, posix=os.name != "nt")


def _ssh_cmd(s: ClusterSettings) -> list[str]:
    """ssh command line. A plain "ssh" that comes from the Python environment the GUI
    runs in (e.g. conda's openssh package) is replaced by the system ssh: it does not
    read /etc/ssh/ssh_config and may lack Kerberos (GSSAPI), so it can fail where the
    ssh of a normal terminal logs in fine."""
    cmd = _split(s.ssh_command)
    if os.name != "nt" and cmd == ["ssh"]:
        found = os.path.realpath(shutil.which("ssh") or "")
        env_dirs = {os.path.realpath(sys.prefix), os.path.realpath(sys.base_prefix),
                    os.path.realpath(os.environ.get("CONDA_PREFIX", "") or sys.prefix)}
        system_dirs = ("/usr/", "/bin/")
        if (found and not found.startswith(system_dirs)
                and any(found.startswith(d + os.sep) for d in env_dirs)):
            for system in ("/usr/bin/ssh", "/bin/ssh"):
                if os.path.exists(system):
                    return [system]
    return cmd


def _host_of(spec: str) -> str:
    """'user@host:port' or 'user@host' -> 'host'."""
    return spec.strip().rsplit("@", 1)[-1].split(":")[0].strip().lower()


@functools.lru_cache(maxsize=None)
def is_this_host(spec: str) -> bool:
    """True if spec (e.g. 'user@lxpool.gsi.de') names the machine the GUI runs on.

    lxpool.gsi.de is a pool alias for several machines, so names alone are not enough:
    also compare the addresses the alias resolves to with our own."""
    host = _host_of(spec)
    if not host:
        return False
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        own = {socket.gethostname().lower(), socket.getfqdn().lower()}
        if host in own:
            return True
        mine = set(socket.gethostbyname_ex(socket.getfqdn())[2])
        theirs = set(socket.gethostbyname_ex(host)[2])
    except OSError:
        return False
    return bool({a for a in mine & theirs if not a.startswith("127.")})


def jump_host(s: ClusterSettings) -> str:
    """The jump host to use: none if empty or if the GUI already runs on it."""
    j = s.jump_host.strip()
    return "" if not j or is_this_host(j) else j


def ssh_argv(s: ClusterSettings, remote_cmd: str) -> list[str]:
    cmd = _ssh_cmd(s)
    argv = cmd + FORCED_OPTIONS + _split(s.ssh_options)
    j = jump_host(s)
    if j:
        # ProxyCommand instead of -J: options given with -o are not passed on to the
        # jump connection by -J, so it could still hang on a password prompt there.
        exe = shutil.which(cmd[0]) or cmd[0]
        if " " in exe:
            exe = f'"{exe}"'
        argv += ["-o", f"ProxyCommand={exe} {' '.join(FORCED_OPTIONS)} -W %h:%p {j}"]
    argv += [s.target(), remote_cmd]
    return argv


def diagnose(s: ClusterSettings, log: Callable[[str], None]) -> None:
    """After a failed login: show what the GUI's ssh sees (binary, environment, which
    keys it offers), to compare with the terminal where ssh works."""
    argv = ssh_argv(s, "true")
    exe = shutil.which(argv[0]) or argv[0]
    log("--- ssh diagnosis (compare with the terminal where ssh works) ---")
    try:
        ver = subprocess.run([exe, "-V"], capture_output=True, text=True, timeout=10)
        version = (ver.stderr or ver.stdout).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        version = str(e)
    log(f"ssh binary      : {exe}  ({version})   terminal: type -a ssh; ssh -V")
    try:
        import getpass
        who = getpass.getuser()
    except Exception:          # noqa: BLE001
        who = "?"
    log(f"local user/HOME : {who}  {os.path.expanduser('~')}")
    for var in ("SSH_AUTH_SOCK", "KRB5CCNAME", "LD_LIBRARY_PATH", "SSH_ASKPASS"):
        val = os.environ.get(var)
        note = ""
        if var == "SSH_AUTH_SOCK" and val and not os.path.exists(val):
            note = "  (socket does not exist: agent gone)"
        log(f"{var:<16}: {val if val else '(not set)'}{note}")
    if shutil.which("klist"):
        rc = subprocess.run(["klist", "-s"], stdin=subprocess.DEVNULL, timeout=10).returncode
        log(f"Kerberos ticket : {'yes' if rc == 0 else 'none (klist -s failed)'}")
    log("ssh -v (authentication part):")
    keys = re.compile(r"configuration data|identity file|Offering|Trying private key|"
                      r"Will attempt|Authentications that can continue|Server accepts|"
                      r"Next authentication|gssapi|No more authentication|"
                      r"Authenticated to|Permission denied|agent|passphrase|ProxyCommand",
                      re.I)
    try:
        r = subprocess.run(argv[:1] + ["-v"] + argv[1:], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=40)
        for line in (r.stderr or "").splitlines():
            if keys.search(line):
                log("  " + line)
    except (OSError, subprocess.TimeoutExpired) as e:
        log(f"  ssh -v failed: {e}")
    log("--- end of diagnosis ---")


HINTS = [
    ("Permission denied", "ssh could not log in without a password. If the same command works "
     "in a terminal, start the GUI from that terminal and compare the diagnosis below with it "
     "(ssh binary, SSH_AUTH_SOCK for a key with passphrase, Kerberos ticket). Otherwise set up "
     "key login (see README, 'SSH login')."),
    ("Host key verification failed", "The host key is unknown or has changed. Connect once by "
     "hand in a terminal (ssh <host>), check the fingerprint and answer 'yes'."),
    ("REMOTE HOST IDENTIFICATION HAS CHANGED", "The stored host key does not match. Verify the "
     "new fingerprint with your IT, then run: ssh-keygen -R <host>"),
    ("Could not resolve hostname", "Host name not found: check login/jump host and network/VPN."),
    ("timed out", "Connection timed out: check host names, VPN, or whether the jump host is needed."),
    ("Connection refused", "The host refused the connection: check the host name and port."),
]


def explain(output: str) -> list[str]:
    return [h for key, h in HINTS if key.lower() in output.lower()]


def _stage_tar(p: Project, s: ClusterSettings) -> bytes:
    """tar.gz with setup/ (generated files, local tables) and jobs/ (job scripts)."""
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "setup")
        generate(p, out)
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            tar.add(out, arcname="setup")
            for name, text in job_scripts(p, s).items():
                data = text.encode()
                ti = tarfile.TarInfo("jobs/" + name)
                ti.size = len(data)
                ti.mode = 0o755
                tar.addfile(ti, io.BytesIO(data))
        return buf.getvalue()


def _run(argv, stdin: bytes | None, log: Callable[[str], None]) -> tuple[int, str]:
    log("$ " + " ".join(shlex.quote(a) for a in argv[:-1]) + " '…'")
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)
    except FileNotFoundError:
        log(f"ERROR: '{argv[0]}' not found. Install an OpenSSH client "
            "(on Windows: Settings > Optional features > OpenSSH Client).")
        return 127, ""
    try:
        if stdin is not None:
            proc.stdin.write(stdin)
        proc.stdin.close()
    except (BrokenPipeError, OSError):
        pass                          # ssh ended early; its output says why
    lines = []
    for raw in proc.stdout:
        line = raw.decode(errors="replace").rstrip("\n")
        lines.append(line)
        log(line)
    rc = proc.wait()
    out = "\n".join(lines)
    if rc != 0:
        for h in explain(out):
            log("HINT: " + h)
    return rc, out


def _ssh(s: ClusterSettings, remote_cmd: str, stdin: bytes | None,
         log: Callable[[str], None]) -> tuple[int, str]:
    """Run remote_cmd on the login node (bash -s reads the script from stdin)."""
    return _run(ssh_argv(s, remote_cmd), stdin, log)


def test_connection(s: ClusterSettings, log: Callable[[str], None]) -> bool:
    if s.jump_host.strip() and not jump_host(s):
        log(f"(already on the jump host {s.jump_host.strip()}: connecting directly)")
    rc, out = _ssh(s, "echo connected to $(hostname) as $(whoami)", None, log)
    if rc != 0 and "permission denied" in out.lower():
        diagnose(s, log)
    return rc == 0


def run_step(st: RemoteStep, p: Project, s: ClusterSettings,
             log: Callable[[str], None]) -> dict:
    """Run one step. p must be for_cluster(p, s). Returns {"ok", "job_id", "output"}."""
    log(f"\n=== [flashgen] {st.title}")
    if st.upload:
        rc, out = _ssh(s, st.script, _stage_tar(p, s), log)
    else:
        rc, out = _ssh(s, "bash -s", st.script.encode(), log)
    m = re.search(r"Submitted batch job (\d+)", out)
    st.status = "ok" if rc == 0 else "failed"
    if rc != 0:
        log(f"ERROR: step failed (exit code {rc})")
    return {"ok": rc == 0, "job_id": m.group(1) if m else None, "output": out}


def run_workflow(p: Project, s: ClusterSettings, steps: Steps, run_name: str,
                 log: Callable[[str], None]) -> dict:
    """Run all enabled steps in order. Returns {"ok", "job_id", "run_dir"}."""
    p = for_cluster(p, s)
    problems = p.validate() + check(p, s)
    if problems:
        for e in problems:
            log("ERROR: " + e)
        return {"ok": False, "job_id": None, "run_dir": None}
    job = None
    for st in filter_plan(plan(p, s, run_name), steps):
        if not st.enabled:
            continue
        r = run_step(st, p, s, log)
        job = r["job_id"] or job
        if not r["ok"]:
            return {"ok": False, "job_id": job, "run_dir": None}
    run_dir = f"{s.expand(s.run_base).rstrip('/')}/{run_name}"
    log(f"\n=== [flashgen] done\nRUN_DIR={run_dir}")
    return {"ok": True, "job_id": job, "run_dir": run_dir}


def job_status(s: ClusterSettings, job_id: str, log: Callable[[str], None]) -> None:
    jid = shlex.quote(job_id)
    _ssh(s, f"squeue -j {jid} 2>/dev/null || true; "
            f"sacct -j {jid} --format=JobID,JobName,State,Elapsed,NNodes 2>/dev/null || true",
         None, log)


# ---------------------------------------------------------------- submitted jobs
JOBS_FILE = os.path.join(os.path.expanduser("~"), ".flashgen", "jobs.yaml")


@dataclass
class JobRecord:
    """A submitted job, remembered in ~/.flashgen/jobs.yaml."""
    job_id: str = ""
    sim: str = ""
    run_dir: str = ""
    log_file: str = ""        # FLASH log file name (flash.par log_file), in run_dir
    tmax: float = 0.0         # end time of the simulation [s], for the progress
    submitted: str = ""       # local time of submission
    login_host: str = ""


def load_jobs(path: str = JOBS_FILE) -> list[JobRecord]:
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or []
    except FileNotFoundError:
        return []
    return [_from_plain(JobRecord, d) for d in data if isinstance(d, dict)]


def save_jobs(jobs: list[JobRecord], path: str = JOBS_FILE) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump([_to_plain(j) for j in jobs], f, sort_keys=False)


def record_job(p: Project, s: ClusterSettings, job_id: str, run_dir: str,
               path: str = JOBS_FILE) -> JobRecord:
    rec = JobRecord(job_id=str(job_id), sim=p.sim_name, run_dir=run_dir,
                    log_file=p.output.log_file, tmax=float(p.physics.tmax),
                    submitted=datetime.now().strftime("%Y-%m-%d %H:%M"),
                    login_host=s.login_host)
    jobs = [j for j in load_jobs(path) if j.job_id != rec.job_id]
    save_jobs([rec] + jobs, path)
    return rec


# FLASH log file:  [ 11-27-2026  10:15:32.123 ] step: n=123 t=1.234560E-10 dt=1.000000E-13
_LOG_STEP = re.compile(r"step:\s*n=\s*(\d+)\s+t=\s*(\S+)\s+dt=\s*(\S+)")
# FLASH stdout:      123 1.2346E-10 1.0000E-13  ( ... ) | ...
_OUT_STEP = re.compile(r"^\s*(\d+)\s+([-+0-9.Ee]+)\s+([-+0-9.Ee]+)\s")


def _info_script(jobs: list[JobRecord]) -> str:
    q = shlex.quote
    lines = []
    for j in jobs:
        jid = q(j.job_id)
        d = q(j.run_dir)
        lines += [
            f"echo '@@JOB '{jid}",
            f"st=$(squeue -h -j {jid} -o '%T|%M|%D' 2>/dev/null | head -1)",
            f"if [ -z \"$st\" ]; then st=$(sacct -n -X -P -j {jid} -o State,Elapsed,NNodes "
            "2>/dev/null | head -1); fi",
            "echo \"@@STATE ${st:-UNKNOWN}\"",
            f"echo \"@@LOG $(grep -h 'step: n=' {d}/{q(j.log_file or 'none')} 2>/dev/null | tail -1)\"",
            f"echo \"@@OUT $(grep -hE '^ +[0-9]+ +[-+0-9.Ee]+ +[-+0-9.Ee]+ ' "
            f"{d}/{jid}.out.log 2>/dev/null | tail -1)\"",
        ]
    return "\n".join(lines) + "\n"


def parse_info(text: str, jobs: list[JobRecord]) -> dict[str, dict]:
    """{job_id: {"state", "elapsed", "nodes", "step", "time", "dt", "progress"}}"""
    tmax = {j.job_id: j.tmax for j in jobs}
    out: dict[str, dict] = {}
    cur = None
    for line in text.splitlines():
        if line.startswith("@@JOB "):
            cur = line[6:].strip()
            out[cur] = {"state": "?", "elapsed": "", "nodes": "", "step": None,
                        "time": None, "dt": None, "progress": None}
        elif cur is None:
            continue
        elif line.startswith("@@STATE "):
            parts = line[8:].strip().split("|")
            out[cur]["state"] = parts[0].split()[0] if parts[0].strip() else "?"
            if len(parts) > 1:
                out[cur]["elapsed"] = parts[1]
            if len(parts) > 2:
                out[cur]["nodes"] = parts[2]
        elif line.startswith(("@@LOG ", "@@OUT ")) and out[cur]["step"] is None:
            body = line[6:]
            m = (_LOG_STEP.search(body) if line.startswith("@@LOG ") else _OUT_STEP.match(body))
            if m:
                try:
                    n, t, dt = int(m.group(1)), float(m.group(2)), float(m.group(3))
                except ValueError:
                    continue
                out[cur].update(step=n, time=t, dt=dt)
                if tmax.get(cur):
                    out[cur]["progress"] = min(100.0, 100.0 * t / tmax[cur])
    return out


def job_info(s: ClusterSettings, jobs: list[JobRecord],
             log: Callable[[str], None]) -> dict[str, dict] | None:
    """Slurm state and the last FLASH step of every job, in one ssh call."""
    if not jobs:
        return {}
    rc, out = _ssh(s, "bash -s", _info_script(jobs).encode(), lambda _l: None)
    if rc != 0:
        log(out.strip() or f"ssh failed (exit code {rc})")
        for h in explain(out):
            log("hint: " + h)
        return None
    return parse_info(out, jobs)


def cancel_job(s: ClusterSettings, job_id: str, log: Callable[[str], None]) -> bool:
    rc, _ = _ssh(s, f"scancel {shlex.quote(job_id)} && echo cancelled job {shlex.quote(job_id)}",
                 None, log)
    return rc == 0


def tail_file(s: ClusterSettings, path: str, lines: int,
              log: Callable[[str], None]) -> None:
    _ssh(s, f"tail -n {int(lines)} {shlex.quote(path)}", None, log)


def list_tables(s: ClusterSettings, log: Callable[[str], None]) -> list[str] | None:
    """File names in the table store on the cluster."""
    d = shlex.quote(s.expand(s.table_store).rstrip("/"))
    rc, out = _ssh(s, f"ls -1p {d} && echo @@END", None, lambda _l: None)
    if rc != 0 or "@@END" not in out:
        log(out.strip() or f"ssh failed (exit code {rc})")
        return None
    names = out.split("@@END")[0].splitlines()
    return [n.strip() for n in names if n.strip() and not n.endswith("/")]
