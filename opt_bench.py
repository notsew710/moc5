#!/usr/bin/env python3
"""A/B harness for encoder and decoder changes.

    python3 opt_bench.py --dir .                 # the working tree
    python3 opt_bench.py --dir runs/baseline     # a pristine copy to compare against

Compresses each corpus file with the shipped default grid, times the search,
then times the decoder on the container that would actually ship.  Every
container is decoded and compared with the input, so a speed number is never
reported for a stream that does not round-trip.

Times are the fastest of --repeat runs (default 2 for encoding, 3 for
decoding); the corpus is small enough that a single pass is noisy.  Sizes are
exact bytes, header included, and are printed so two builds can be compared
byte for byte as well as second for second.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile

FILES = ["corpus/text.bin", "corpus/table.csv", "corpus/raster.bin",
         "corpus/volume3d.bin", "corpus/noise.bin",
         "holdout/text2.bin", "holdout/csv2.csv"]

CHILD = r'''
import json, os, sys, time, zlib
sys.path.insert(0, os.getcwd())
import moc5_rc as M
from moc5_volume import HEADER, MAGIC

files = json.loads(sys.argv[1])
repeat_enc = int(sys.argv[2])
out = []
for path in files:
    data = open(path, "rb").read()
    n = len(data)
    enc = float("inf")
    entry = None
    for _ in range(repeat_enc):
        t0 = time.perf_counter()
        entry = M.lz_best_file(data, 1, grids=(M.LZ_COMBOS,))[0]
        enc = min(enc, time.perf_counter() - t0)
    plain = HEADER.pack(MAGIC, 2, 0, 0, 0, 0, n, 0, 0) + zlib.compress(data, 9)
    if entry is None or len(entry[0]) > len(plain):
        blob, combo = plain, "deflate"
    else:
        blob, combo, sh, geom = entry
        combo = f"{combo[0]}/{1 << combo[1]}/{combo[2]}/{combo[3]}"
    dec = float("inf")
    back = None
    for _ in range(3):
        t0 = time.perf_counter()
        back = M.decompress_lz(blob)
        dec = min(dec, time.perf_counter() - t0)
    out.append({"file": os.path.basename(path), "n": n, "bytes": len(blob),
                "enc": enc, "dec": dec, "combo": combo,
                "roundtrip": back == data})
print(json.dumps(out))
'''


def run(directory: str, files, repeat: int, jobs: int = 1):
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as fh:
        fh.write(CHILD)
        child = fh.name
    try:
        res = subprocess.run([sys.executable, child, json.dumps(files), str(repeat)],
                             cwd=directory, capture_output=True, text=True, check=True,
                             env=dict(os.environ, MOC5_JOBS=str(jobs)))
    finally:
        os.unlink(child)
    return json.loads(res.stdout.strip().splitlines()[-1])


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=".")
    ap.add_argument("--repeat", type=int, default=2)
    ap.add_argument("--files", nargs="*", default=None)
    ap.add_argument("--json", default=None, help="also write the raw rows here")
    ap.add_argument("--compare", default=None,
                    help="directory of the other build, to print both side by side")
    ap.add_argument("--jobs", type=int, default=1,
                    help="worker processes for the search (sets MOC5_JOBS in the child)")
    args = ap.parse_args(argv)
    files = [os.path.abspath(f) for f in (args.files or FILES)]
    rows = run(args.dir, files, args.repeat, args.jobs)
    for r in rows:
        if not r["roundtrip"]:
            raise SystemExit(f"ROUND TRIP FAILED: {r['file']}")
    head = (f"{'file':<14}{'bytes':>8}{'enc s':>8}{'dec s':>8}{'dec MB/s':>10}"
            f"{'enc MB/s':>10}{'combo':>12}  roundtrip")
    print(head)
    print("-" * len(head))
    for r in rows:
        print(f"{r['file']:<14}{r['bytes']:>8}{r['enc']:>8.1f}{r['dec']:>8.3f}"
              f"{r['n'] / r['dec'] / 1e6:>10.2f}{r['n'] / r['enc'] / 1e6:>10.3f}"
              f"{r['combo']:>12}  {'ok' if r['roundtrip'] else 'FAIL'}")
    print(f"{'TOTAL':<14}{sum(r['bytes'] for r in rows):>8}"
          f"{sum(r['enc'] for r in rows):>8.1f}{sum(r['dec'] for r in rows):>8.3f}")
    if args.json:
        with open(args.json, "w") as fh:
            json.dump(rows, fh, indent=1)
    if not args.compare:
        return 0
    other = run(args.compare, files, args.repeat, args.jobs)
    for r in other:
        if not r["roundtrip"]:
            raise SystemExit(f"ROUND TRIP FAILED in {args.compare}: {r['file']}")
    base = {r["file"]: r for r in other}
    print(f"\n{'file':<14}{'old B':>8}{'new B':>8}{'dB':>6}"
          f"{'old enc':>9}{'new enc':>9}{'speed':>8}"
          f"{'old dec':>9}{'new dec':>9}{'speed':>8}")
    print("-" * 92)
    tot = dict(ob=0, nb=0, oe=0.0, ne=0.0, od=0.0, nd=0.0)
    for r in rows:
        b = base[r["file"]]
        tot["ob"] += b["bytes"]
        tot["nb"] += r["bytes"]
        tot["oe"] += b["enc"]
        tot["ne"] += r["enc"]
        tot["od"] += b["dec"]
        tot["nd"] += r["dec"]
        print(f"{r['file']:<14}{b['bytes']:>8}{r['bytes']:>8}{r['bytes'] - b['bytes']:>+6d}"
              f"{b['enc']:>9.1f}{r['enc']:>9.1f}{b['enc'] / r['enc']:>7.2f}x"
              f"{b['dec']:>9.3f}{r['dec']:>9.3f}{b['dec'] / r['dec']:>7.2f}x")
    print(f"{'TOTAL':<14}{tot['ob']:>8}{tot['nb']:>8}{tot['nb'] - tot['ob']:>+6d}"
          f"{tot['oe']:>9.1f}{tot['ne']:>9.1f}{tot['oe'] / tot['ne']:>7.2f}x"
          f"{tot['od']:>9.3f}{tot['nd']:>9.3f}{tot['od'] / tot['nd']:>7.2f}x")
    same = all(base[r["file"]]["bytes"] == r["bytes"] for r in rows)
    print(f"\nsizes identical on every file: {same}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
