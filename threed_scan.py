#!/usr/bin/env python3
"""Measure MOC 5.0 against Brotli 11 and GZIP 9 on corpus3d/.

    python3 runs/threed_scan.py [files...]

Writes rows to results/threed_results.txt as it goes and prints them.  The MOC5
search runs at --jobs 2 and every container it returns is round-tripped.
"""

from __future__ import annotations

import gzip
import os
import sys
import time
import zlib

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import brotli            # noqa: E402
import moc5_rc as R      # noqa: E402

CORPUS = os.path.join(HERE, "corpus3d")
OUT = os.path.join(HERE, "results", "threed_results.txt")
FILES = ["mesh.obj", "cloud.ply", "voxels.bin", "points.las", "slices.bin"]
DESC = {
    "mesh.obj": "ASCII OBJ sphere: 3 120 vertices with 6 decimals, 6 160 triangles",
    "cloud.ply": "binary PLY, 21 000 float32 points on a noisy unit sphere",
    "voxels.bin": "uint8 voxel grid 64x64x64: sphere shell with a sine pattern",
    "points.las": "LAS-like: 227 B header + 16 600 records (int32 xyz, uint16, uint8)",
    "slices.bin": "uint16 volume 48x96x96: bright organ, sine background, noise",
}


def moc5_size(data: bytes) -> tuple[int, bool, float]:
    spend: dict = {}
    t0 = time.perf_counter()
    best = R.lz_best_file(data, 1, jobs=2, spend=spend)
    secs = time.perf_counter() - t0
    blobs = [e[0] for e in best if e]
    plain = R.HEADER.pack(R.MAGIC, 2, 0, 0, 0, 0, len(data), 0, 0) + zlib.compress(data, 9)
    ok = all(R.decompress_lz(b) == data for b in blobs)
    size = min([len(b) for b in blobs] + [len(plain)])
    return size, ok, secs


def main(argv: list[str]) -> int:
    names = argv or FILES
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    fresh = not os.path.exists(OUT)
    with open(OUT, "a") as log:
        if fresh:
            log.write(
                "Part 42 - MOC 5.0 against Brotli 11 and GZIP 9 on 3D / spatial data\n"
                "===================================================================\n\n"
                "Host: 2 vCPU, CPython 3.12, no GPU.  Files from runs/make3d.py (deterministic,\n"
                "stdlib only).  MOC5 = whole-file container, both grids, top-1 geometry,\n"
                "jobs=2; when the search loses to deflate the size is deflate level 9 + 24 B.\n"
                "Brotli = quality 11, GZIP = level 9.  Sizes in bytes, margins in %.\n\n")
            for n in names:
                log.write(f"  {n:12s} {DESC.get(n, '')}\n")
            log.write("\n")
        head = (f"{'file':12s}{'bytes':>9}{'MOC5':>9}{'Brotli':>9}{'GZIP':>9}"
                f"{'winner':>10}{'margin':>9}{'search s':>10}")
        print(head, flush=True)
        log.write(head + "\n" + "-" * len(head) + "\n")
        log.flush()
        wins = {}
        all_ok = []
        for name in names:
            data = open(os.path.join(CORPUS, name), "rb").read()
            m, ok, secs = moc5_size(data)
            all_ok.append(ok)
            br = len(brotli.compress(data, quality=11))
            gz = len(gzip.compress(data, 9))
            winner = min((("MOC5", m), ("Brotli", br), ("GZIP", gz)), key=lambda kv: kv[1])
            others = [v for k, v in (("MOC5", m), ("Brotli", br), ("GZIP", gz)) if k != winner[0]]
            margin = 100.0 * (1 - winner[1] / min(others))
            wins[winner[0]] = wins.get(winner[0], 0) + 1
            row = (f"{name:12s}{len(data):9d}{m:9d}{br:9d}{gz:9d}"
                   f"{winner[0]:>10}{margin:8.1f}%{secs:10.1f}"
                   f"{'' if ok else '  ROUND-TRIP FAILED'}")
            print(row, flush=True)
            log.write(row + "\n")
            log.flush()
        summary = "winner count: " + ", ".join(f"{k} {v}" for k, v in sorted(wins.items()))
        print(summary, flush=True)
        log.write("\n" + summary + "\n")
        log.write("all MOC5 containers round-tripped\n" if all(all_ok)
                  else "ROUND-TRIP FAILURE in the rows above\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
