# flash_gui: FLASH Interface (flashgen)

Builds the files for a FLASH 4.8 simulation from a project description:
`Config`, `flash.par`, `Simulation_data.F90`, `Simulation_init.F90`,
`Simulation_initBlock.F90`, plus the matching setup line and a README.
Modelled on the LaserSlab example; any number of materials and regions
(layer, rectangle, circle/sphere) in 1D and 2D.

## Installation

    pip install -r requirements.txt      # PyYAML, PyQt6 (PyQt5 works too)

## Usage

GUI:

    python -m flashgen                    # starts with the LaserSlab example
    python -m flashgen examples/foam.yaml

Tabs: Domain & mesh, Materials, Regions, Laser, Physics & time, Output,
Files (live preview of every generated file). On the right: geometry preview
with the laser's central ray, 1/e-intensity rays and outermost rays.
"Generate files …" writes a folder `<simulation name>/` that goes to
`<FLASH>/source/Simulation/SimulationMain/` on the cluster. The project file
(`project.yaml`) is stored next to it.

Command line (no GUI):

    python -m flashgen examples/multilayer.yaml output/LaserMultiLayer

## Materials

- **Composition:** the "Composition …" button builds a material from elements
  (type a formula such as `C5H8O2` or pick elements). Mean A and Z are
  computed as atom-fraction weighted means and written together with
  `ms_<name>ZElems_i`, `AElems_i`, `Fractions_i`, `NumElems`.
- **Species names** are set automatically: the background material is `cham`,
  the others are `mata`, `matb`, `matc`, … in table order. Use the Label column
  for your own names. Untick "Automatic species names" to type them yourself.
  Neutral names also make flash4 builds reusable across projects.
- **EOS/opacity files** are picked from a list: the files in the local table
  folder (Output tab) and, after "List cluster tables", the table store on the
  cluster (Cluster tab). Choosing an EOS table also sets the opacity file if it
  was the same file before (not for SESAME, which has no opacities). You can
  still type any name. The table type is detected from the extension:
  `.cn4`/`.imx` → `ionmix4`, `.cn6`/`.ionmix6` → `ionmix6`, `.prp` → `propaceos`,
  `.ses` → `sesame`, `.tops` → `tops`. Only other extensions need the type set
  by hand ("Show advanced columns", which also shows Ti, Trad, Zmin and the
  opacity kinds).
- **Numbers** are shown with two decimals (scientific for very small/large
  values); the full value is kept and shown when you hover the cell.
- **Temperatures:** only Te is shown. Ti and Trad are advanced columns; an
  empty cell means "same as Te".
- **SESAME settings** (negative P/E mode, grid points) appear below the table
  as soon as a material uses a `.ses` file, see "SESAME EOS tables".
- **Library:** built-in entries plus your own. "Save selected to library"
  stores a material in `~/.flashgen/materials.yaml` (marked ★ in the list).
- **Tables on the cluster:** in the Output tab, set "Table folder on the
  cluster", e.g. `/tmp/lwegert`. flash.par then refers to every table as
  `/tmp/lwegert/<file>` and Config gets no `DATAFILES`. Leave it empty to
  keep the tables next to Config (copied via `DATAFILES`).

Where a material ends up:

| Place | What |
|---|---|
| setup line | `species=cham,mata,...` |
| Config | `sim_rho<Name>`, `sim_tele<Name>`, `sim_tion<Name>`, `sim_trad<Name>`, `DATAFILES` |
| Simulation_data | constant `SIM_MAT_<NAME>`, state arrays |
| Simulation_init | reads the runtime parameters, links them to `<NAME>_SPEC` |
| Simulation_initBlock | background + regions in order, the last one wins |
| flash.par | `ms_<name>...`, `eos_<name>...`, `op_<name>...`, start values, `plot_var` |

### SESAME EOS tables

Choose EOS table type `sesame` for a material (e.g. `aluminum_3717.ses`). flashgen then
puts a patched `eos_tabReadSesameTables.F90` into the simulation folder; FLASH's setup
uses it instead of its own reader. The SESAME box in the Materials tab picks what
happens to negative pressures/energies (cold, stretched matter) in the table:

| mode | what it does | Al 3717 |
|---|---|---|
| `strict` | removes every temperature row up to the highest T with a negative P or E at any density | table starts at 5802 K; colder matter is clamped to that row |
| `ideal` | keeps every T > 0 row, raises the ion pressure to at least the ideal-gas value rho·R·T/A, shifts E by a constant to make it ≥ 0 | keeps room temperature; no zero or negative pressure anywhere |
| `zero` | like `ideal`, but negative P becomes 0 | P = 0 over most of the expanding region below ~1 eV, so the sound speed vanishes there; this crashed a 2D run (NaN, Newton-Raphson failure) |
| `flash` | original FLASH 4.8 cut (for comparison) | cut at 580 K, 388 negative pressures remain |

The mode (`sim_sesNegMode`) and the common grid size (`sim_sesGridPoints`, FLASH uses
100, default here 300) are runtime parameters, so one flash4 build runs all modes:
change them in flash.par to compare. The reader also detects the number format of
the file (E15.8 or E22.15) on its own.
For every table it writes a line like
`[SESAME] material 3717 table 303 mode strict: T_min = 5.8024E+03 K = 5.0001E-01 eV (19 of 50 T rows removed)`
to the FLASH log file (`<basenm>.log`) and to stdout, so the cut temperature of a run is kept.

## Laser

- **Placement:** give the target point (grid coordinates) and an angle. 0° =
  the beam travels along +y (in r-z: along the axis, upwards), positive angles
  put the lens on the +x side, 180° = along −y. In 1D: 0° = along +x,
  180° = along −x. With an empty lens distance the lens is put just outside the
  domain (the whole lens disc, plus 2 % of the domain size); a lens inside the
  domain is reported as an error. "Manual" placement takes FLASH's lens/target
  coordinates directly (in r-z with 3D-in-2D: X = r, Z = z).
- **3D-in-2D ray tracing** (`ed_laser3Din2D`, 2D only): switched off, the rays
  stay in the grid plane and each beam only gets X and Y (in r-z: X = r,
  Y = z); in 1D only X. flash.par then leaves out the Z coordinates, the minor
  semi-axes, torsion and radial tics, and the beam needs a 1D grid type
  (`regular1D`, `statistical1D`) and cross section `gaussian1D` or `uniform`.
  Toggling the checkbox converts the beams' grid type, cross section and manual
  r-z coordinates.
- **Spot size:** either the Gaussian (1/e) radius or the FWHM, with
  R = FWHM / (2 · ln2^(1/(2γ))), γ = super-Gaussian exponent.
- **Power or peak intensity:** each pulse is given either as power [W] (what
  FLASH wants) or as peak intensity I0 [W/cm²]. Intensities are converted with
  P = I0 · A, where A is the integral of exp(−[(x/Rx)² + (y/Ry)²]^γ) over the
  target ellipse (FLASH only launches rays inside the target semi-axes).
- **ed_adjustBeamsTargetIntensity = .true.** is written by default (checkbox in
  the Laser tab): FLASH then rescales the ray powers so that the beam reaches
  I0 = P / A in 1D, 2D cartesian and 2D cylindrical runs alike, so the
  intensity mode works in every geometry.

Geometry values (`sim_reg<i>_xmin` …) and material start values are runtime
parameters, so they can be changed in `flash.par` without recompiling. A new
material or region needs a new `setup` + `make`.

## Limits

- 1D (cartesian, spherical) and 2D (cartesian, cylindrical) only; no 3D yet.
- Hydro, EOS and conduction details use the LaserSlab values. Other values go
  into `extra_par` in the project file.
- Table names in the material library other than Al and He are placeholders.
- Tested: the generated Fortran compiles with gfortran against stub interfaces;
  the cluster workflow was tested against a simulated cluster (fake ssh, setup,
  make and sbatch), not yet against the real one.

## Screenshots

![Laser tab](docs/screenshot_laser.png)
![Materials tab](docs/screenshot_materials.png)
![Cluster tab](docs/screenshot_cluster.png)

## Build and submit on the cluster ("Cluster" tab)

The GUI can do the whole cluster part for you, over `ssh` (through a jump host if
needed):

1. **Upload** the generated files and job scripts, then copy the setup to
   `<FLASH>/source/Simulation/SimulationMain/<simulation>/`. If you set a
   **Simulation folder** (e.g. `/u/<user>/WorkDirectory/Simulations`), the files
   go to `<Simulation folder>/<simulation>/` instead, and
   `SimulationMain/<simulation>` becomes a link to it, because FLASH's
   `./setup` only looks for simulations in SimulationMain
2. **Build** inside the build container: `./setup … -objdir=obj_<simulation>`,
   then `make`
3. **Run folder**: create `<run base>/<simulation>_<date>_<time>/` on lustre with
   `flash4`, `flash.par` and the job script `flash-job.sh`
4. **Tables**: copy the EOS/opacity tables into the run folder (from the local
   table folder if it has them, otherwise from the table store on the cluster)
5. **Submit** with `./flash-job.sh submit -c <ranks> -r <ranks per node> -m <mem> -q <queue>`

`flash-job.sh` is one script that replaces `submit.sh`, `run-file.sh`, `execute.sh`,
`flash-initialize.sh` and `flash-finalize.sh`. `submit` (the default) calls sbatch
with `flash-job.sh run`, which runs `init` (tables to `/tmp/$USER`), `exec` (flash4
in the container) and `fini` (remove the tables) with srun.
6. **Clean up**: delete the temporary upload folder `~/.flashgen_stage/<simulation>`
   on the login node

Click **Prepare steps** to get the list of steps. Select a step to see its
commands; you can edit them before running. Then use **Run next step** to click
through them one at a time, **Run selected step** to (re)run one step, or
**Run all checked steps**. Each step shows ○ (not run), ✓ (done) or ✗ (failed);
a failed step can be fixed and run again. "Job status" runs `squeue`/`sacct`.

Connection settings (hosts, user, FLASH directory, container command, paths) are
personal and live in `~/.flashgen/cluster.yaml`; the job settings are saved with
the project. The button **Use GSI container (pp-dask)** fills in the command
behind the `pp-dask` alias:
`singularity exec -B /usr/lib64/slurm -B /etc/slurm -B /var/run/munge -B /var/spool/slurm -B /var/lib/sss/pipes -B /cvmfs -B /lustre /cvmfs/phelix.gsi.de/sifs/cpu/dev/rlx9_ompi_ucx_flash.sif`.

**Where the tables go.** By default the tables are copied into the run folder,
and the job (`flash-job.sh init`) copies them to `/tmp/$USER` on every node
before flash4 starts (`flash-job.sh fini` removes them afterwards).
flash.par reads them from `/tmp/<user>/<file>`. The other option ("Run folder
only") skips the node copy and lets flash.par name the tables without a path.

Requirements: an OpenSSH client and key-based login to the jump host and the
login node (see below), because ssh runs with `BatchMode=yes` and cannot ask
for a password. The jump host is skipped automatically when the GUI already
runs on it (e.g. started on lxpool.gsi.de).

The setup line of a cluster build gets `-site=<site>` (Cluster tab "FLASH
site"; empty = the login host, e.g. `-site=virgo4.hpc.gsi.de`), so FLASH uses
the compiler settings in `sites/<site>/Makefile.h`.

### Build library (reuse flash4)

Every build made by the GUI is saved to the **Build library** (default
`/u/<user>/WorkDirectory/flash_builds/<simulation>_<id>/`): `flash4`,
`build.json` (setup line, FLASH directory, materials, regions, date, host) and
`source/` (Config, Makefile, Simulation_*.F90, flash.par, setup_command.txt).

In the Cluster tab, **flash4** is either "Build new" or a build from the library
(**List builds** reads it over ssh). With a library build, setup and make are
skipped and its `flash4` is copied into the run folder.

**Compatibility.** Densities, temperatures, region sizes and positions, laser,
time, etc. are runtime parameters in flash.par, so they can change freely. What
is compiled into flash4 is the setup line (dimension, geometry, block size,
species, units), the number of materials and the number, shape and material of
the regions. The GUI compares exactly these (a fingerprint of the compiled
sources, ignoring the simulation name) and marks each build ✓ (fits) or ⚠, with
the reason (e.g. `setup -nxb: build has 16, project needs 8`). If the library
already holds a build of exactly the current sources, the GUI says so.

### Jobs tab

![Jobs tab](docs/screenshot_jobs.png)

Every job submitted from the Cluster tab is remembered in `~/.flashgen/jobs.yaml`
and listed in the **Jobs** tab. **Refresh** (or "Refresh every …") asks the cluster
in one ssh call for the Slurm state (`squeue`, or `sacct` for finished jobs) and the
last `step: n=… t=… dt=…` line of the FLASH log file in the run folder (or of the
job output `<job id>.out.log`). Progress is the simulation time divided by `tmax`.
**Show FLASH log** / **Show job output** print their last 40 lines, **Cancel job**
runs `scancel` (the run folder is kept). Jobs submitted by hand can be added with
**Add job …**.

### Files preview

The Files tab shows the files exactly as they are uploaded to the cluster
(table paths in flash.par from the Cluster tab settings, plus `flash-job.sh`);
**Generate files …** writes the same version. Switch the preview to "Local" to
get the files as set in the Output tab instead.

### SSH login

**Login fails in the GUI but works in a terminal?** The GUI's ssh runs with the
environment of the process that started the GUI. When **Test connection** fails
with "Permission denied", the log shows a diagnosis: which `ssh` binary is used,
`SSH_AUTH_SOCK` (ssh agent, needed for a key with a passphrase), `KRB5CCNAME` /
Kerberos ticket, and the keys `ssh -v` offers. Compare it with the terminal
(`type -a ssh; ssh -V; echo $SSH_AUTH_SOCK; klist`). Common causes:

- the GUI was started from another shell, a desktop launcher or a container,
  without the terminal's ssh agent or Kerberos ticket: start it from the terminal
  where `ssh -o BatchMode=yes <user>@<login host> hostname` works
- the Python environment (e.g. conda) brings its own `ssh`, which does not read
  `/etc/ssh/ssh_config` and may lack Kerberos. A plain `ssh` from inside the
  Python environment is replaced by `/usr/bin/ssh` automatically.

### SSH keys on Windows

The GUI runs `ssh` without a terminal, so it cannot ask for a password and fails
right away instead (BatchMode). Set up key login once, in PowerShell:

```powershell
# 1. create a key (press Enter for the default file; a passphrase is fine if you
#    load the key into the ssh-agent service)
ssh-keygen -t ed25519

# 2. copy the public key to the jump host (asks for your password one last time)
type $env:USERPROFILE\.ssh\id_ed25519.pub | ssh lwegert@lxpool.gsi.de "mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"

# 3. same for the login node, through the jump host
#    (skip if both hosts share the same home directory)
type $env:USERPROFILE\.ssh\id_ed25519.pub | ssh -J lwegert@lxpool.gsi.de lwegert@virgo4.hpc.gsi.de "mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"

# 4. check: this must print the host name without asking for a password
ssh -o BatchMode=yes -J lwegert@lxpool.gsi.de lwegert@virgo4.hpc.gsi.de hostname
```

With a passphrase, start the agent once (as administrator:
`Get-Service ssh-agent | Set-Service -StartupType Automatic; Start-Service ssh-agent`)
and add the key with `ssh-add`. Host keys must already be known: connect once by
hand to each host and answer `yes` after checking the fingerprint.

If your site does not allow key login, the GUI cannot log in for you; use
"Prepare steps" and copy the commands of each step into your own terminal.

The build container command is run as `<command> bash -lc '<setup && make>'`.
If you enter the container through a `~/.bashrc` alias (e.g. `pp-dask`), put
the command the alias stands for here (`type pp-dask` on the cluster shows it),
because aliases are not available in non-interactive ssh sessions.

Without the GUI:

```python
from flashgen import Project
from flashgen.cluster import ClusterSettings, Steps, run_workflow
p = Project.load("examples/foam.yaml")
run_workflow(p, ClusterSettings.load(), Steps(), "LaserFoam_test", print)
```
