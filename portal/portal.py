#!/usr/bin/env python3
"""Independent portal lifecycle using the bundled or an external checkout."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
import portal_local


def main(argv=None):
    return portal_local.main(argv, standalone=True)


if __name__ == "__main__":
    raise SystemExit(main())
