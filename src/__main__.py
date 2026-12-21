"""Allow `python -m pgmu ...`. Importing this module has no side effects."""

from pgmu.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
