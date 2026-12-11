#!/usr/bin/env python3
"""Launch MOC 5.0: the live page, or a container for one file.

    python3 launch.py                  # sample text, then print the live page
    python3 launch.py myfile.bin       # write myfile.bin.moc5 next to it

On GitHub: Actions -> "Launch MOC 5.0" -> Run workflow.  That run does the same
thing in this checkout without the C core, writes the numbers to its summary
page and uploads the container as an artifact.  Set the optional `text` input
to compress your own text instead of the sample.

The container is the page's own method: `moc5_rc.moc_only`, so the search, the
1-D delta, the table transform and the stored form, and nothing else.
"""

from __future__ import annotations

import os
import pathlib
import sys
import time

import moc5_rc as M
import moc5_volume as V

LIVE = "https://omni-s-core-wf0hga.freebuff.site/"
SAMPLE = "Omni's Core keeps one block in memory at a time. " * 160


def compress(name: str, data: bytes) -> tuple[bytes, str, float]:
    t0 = time.perf_counter()
    blob, tag, _ = M.moc_only(data, 1, M.GRIDS["default"], level=9, jobs=1)
    return blob, tag, time.perf_counter() - t0


def main(argv: list[str]) -> int:
    if len(argv) > 1:
        src = pathlib.Path(argv[1])
        data = src.read_bytes()
        dst = src.with_name(src.name + ".moc5")
        name = src.name
    else:
        data = (os.environ.get("TEXT") or SAMPLE).encode()
        dst = pathlib.Path("out") / "sample.txt.moc5"
        name = "sample.txt"
    if not data:
        print("nothing to compress: the input is empty")
        return 1
    blob, tag, secs = compress(name, data)
    ok = V.decompress(blob) == data
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(blob)
    print(f"{name}: {len(data)} B -> {len(blob)} B ({tag}) in {secs:.2f} s, "
          f"{'PASS' if ok else 'FAIL'}")
    print(f"written: {dst}")
    print(f"live page: {LIVE}")

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as out:
            out.write("# Launch MOC 5.0\n\n")
            out.write(f"[Open the live page]({LIVE})\n\n")
            out.write("| input | bytes | container | tag | time | check |\n")
            out.write("| --- | --- | --- | --- | --- | --- |\n")
            out.write(f"| {name} | {len(data)} | {len(blob)} | {tag} | "
                      f"{secs:.2f} s | {'PASS' if ok else 'FAIL'} |\n")
            out.write("\nThe container is the artifact `moc5-container`.\n")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
