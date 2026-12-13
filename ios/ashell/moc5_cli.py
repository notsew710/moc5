#!/usr/bin/env python3
"""MOC5 command line for a-Shell on iPad (free; no Mac needed).

    python3 moc5_cli.py compress FILE [fast|balanced|best]   -> FILE.moc5
    python3 moc5_cli.py restore  FILE.moc5                   -> FILE   (or FILE.restored if it exists)

Works from the repo layout (ios/ashell/moc5_cli.py) or from a flat folder that holds
moc5_rc.py, moc5_volume.py and moc5_tab.py next to this file.  Pure-Python engine: correct but slow
(use "fast" for big files).
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
for p in (HERE, os.path.abspath(os.path.join(HERE, "..", ".."))):
    if os.path.exists(os.path.join(p, "moc5_rc.py")):
        sys.path.insert(0, p)
        break
else:
    sys.exit("moc5_rc.py not found: keep moc5_rc.py, moc5_volume.py, moc5_tab.py next to this script.")
os.environ.setdefault("MOC5_NO_C", "1")     # no compiler on iOS
os.environ.setdefault("MOC5_JOBS", "1")     # no worker processes on iOS

import moc5_rc  # noqa: E402


def write_atomic(path, data):
    tmp = path + ".partial"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def main(argv):
    if len(argv) < 3 or argv[1] not in ("compress", "restore"):
        print(__doc__)
        return 2
    src = argv[2]
    with open(src, "rb") as f:
        data = f.read()
    t0 = time.time()
    if argv[1] == "compress":
        effort = argv[3] if len(argv) > 3 else "fast"
        if effort not in ("fast", "balanced", "best"):
            print("effort must be fast, balanced or best")
            return 2
        print("compressing %s (%d bytes, %s) ..." % (src, len(data), effort))
        out = moc5_rc.ship_best(data, effort=effort)[0]
        dest = src + ".moc5"
        write_atomic(dest, out)
        print("%d -> %d bytes (%.1f%%) in %.1fs -> %s" % (
            len(data), len(out), 100.0 * len(out) / max(1, len(data)), time.time() - t0, dest))
    else:
        print("restoring %s ..." % src)
        out = moc5_rc.decompress_lz(data)
        dest = src[:-5] if src.endswith(".moc5") else src + ".restored"
        if os.path.exists(dest):
            dest += ".restored"
        write_atomic(dest, out)
        print("%d -> %d bytes in %.1fs -> %s" % (len(data), len(out), time.time() - t0, dest))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
