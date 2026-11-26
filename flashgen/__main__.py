"""Command line: python -m flashgen project.yaml [output_folder]
Without arguments the GUI starts."""
import sys


def main() -> int:
    args = sys.argv[1:]
    if not args:
        from .gui import main as gui_main
        return gui_main()
    from .generator import generate
    from .model import Project
    p = Project.load(args[0])
    out = args[1] if len(args) > 1 else p.sim_name
    try:
        files = generate(p, out)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    print(f"Files written to {out}/")
    if files["_missing_tables"]:
        print("These tables are still missing in the folder (see README.txt):\n  "
              + files["_missing_tables"].replace("\n", "\n  "))
    return 0


if __name__ == "__main__":
    sys.exit(main())
