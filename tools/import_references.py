"""Import an explicit selection of manual references (D03.1a)."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from laboratory.incremental_import import main

if __name__ == "__main__":
    raise SystemExit(main())
