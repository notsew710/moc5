#!/usr/bin/env python3
"""Copy the codec modules into the site, so the page runs the same code.

    python3 site/sync_py.py          # copy
    python3 site/sync_py.py --check  # exit 1 when a copy is stale

The copies are committed, because a Site uploads static files and cannot reach
the repository.  tests.py checks that they stay identical to the originals.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEST = ROOT / "site" / "public" / "py"
FILES = ("moc5_rc.py", "moc5_volume.py", "moc5_tab.py")


def main(argv: list[str]) -> int:
    check = "--check" in argv
    DEST.mkdir(parents=True, exist_ok=True)
    stale = []
    for name in FILES:
        src, dst = ROOT / name, DEST / name
        same = dst.is_file() and dst.read_bytes() == src.read_bytes()
        if not same:
            stale.append(name)
            if not check:
                shutil.copyfile(src, dst)
    if check:
        if stale:
            print("stale site copies: " + ", ".join(stale))
            return 1
        print("site copies are current")
        return 0
    print("copied " + ", ".join(FILES) + " to site/public/py/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
