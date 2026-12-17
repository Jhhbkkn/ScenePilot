"""Compatibility entry point for the independent Task Desk regression suite.

Legacy cases.json is historical material, never used to generate inputs.
"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if __name__ == "__main__":
    from assistant_app.__main__ import main
    sys.argv = [sys.argv[0], "--data", "var/regression", "eval", *sys.argv[1:]]
    main()
