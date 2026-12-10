#!/usr/bin/env python3
"""MOC 5.0 streaming container: any file size, one block in memory.

The in-memory container (`moc5_rc.py`) needs the whole file in RAM, so its size
stops where memory stops: the lab page caps an upload at 4 MiB and the CLI
takes what it can hold.  This module wraps the same deflate and MOC5 payloads in
a block stream, so the input can be as large as the disk and the process keeps
one block in RAM (1 MiB by default).

    python3 moc5_stream.py compress big.bin big.moc5s
    python3 moc5_stream.py decompress big.moc5s back.bin

Format ("MOC5S1"):

    magic      7 bytes   b"MOC5S1\\n"
    u32        block size the writer used
    u32        flags (0)
    records    until the trailer:
        u8     tag: 0 stored, 1 deflate, 2 MOC5 container
        u32    body length
        bytes  body
    trailer    tag 0xFF, u32 0, u64 total input bytes, sha256 of the whole input

Blocks are independent, so a damaged or truncated file fails loudly: the
trailer hash covers the input byte for byte, and the decoder stops at the first
short record.
"""

from __future__ import annotations

import hashlib
import os
import struct
import sys
import time
import zlib

from moc5_volume import MAX_DECLARED, inflate_bounded

MAGIC = b"MOC5S1\n"
HDR = struct.Struct("<7sII")
REC = struct.Struct("<BI")
TRAILER = struct.Struct("<BIQ32s")
TAG_STORED, TAG_DEFLATE, TAG_MOC5, TAG_END = 0, 1, 2, 0xFF

BLOCK = 1 << 20            # 1 MiB: 500 GB is 512 000 blocks, 2.5 MB of framing
BLOCK_MAX = MAX_DECLARED   # the decoder's own bound on one record
MOC5_LIMIT = 1 << 18       # the search runs at a few KB/s; only small blocks get it


def reporter(total_size: int, every: float = 10.0):
    """A progress line every `every` seconds, for a run that takes hours.

    200 GB at the speeds this host reaches is measured in hours, so a silent
    process looks dead.  The line goes to stderr and does not touch stdout,
    which stays one summary line for a script to read.
    """
    start = time.perf_counter()
    state = {"last": start}
    if total_size < (64 << 20):        # a small file finishes before a line helps
        return None

    def report(done: int) -> None:
        now = time.perf_counter()
        if now - state["last"] < every and done != total_size:
            return
        state["last"] = now
        secs = now - start
        rate = done / secs if secs > 0 else 0.0
        left = (total_size - done) / rate if rate > 0 else 0.0
        print(f"  {done / 1e9:.2f} of {total_size / 1e9:.2f} GB, "
              f"{rate / 1e6:.1f} MB/s, about {left / 60:.0f} min left",
              file=sys.stderr, flush=True)

    return report


def compress_stream(src, dst, block: int = BLOCK, level: int = 6,
                    codec: str = "deflate", moc5_limit: int = MOC5_LIMIT,
                    jobs: int = 1, progress=None) -> dict:
    """Compress `src` into `dst`, one block at a time.

    `codec` "deflate" (default) never runs the search, which is what makes a
    large file practical; "moc5" also tries MOC 5.0 on blocks up to
    `moc5_limit` bytes and keeps the smaller of the two.  Returns counts.
    """
    if codec not in ("deflate", "moc5"):
        raise ValueError(f"unknown codec {codec!r}")
    if block < 1024:
        raise ValueError("block size must be at least 1024 bytes")
    if block > BLOCK_MAX:
        raise ValueError(f"block size must be at most {BLOCK_MAX} bytes")
    R = None
    if codec == "moc5":
        import moc5_rc as R  # noqa: F401  (only needed when the search runs)
    digest = hashlib.sha256()
    total = 0
    counts = {TAG_STORED: 0, TAG_DEFLATE: 0, TAG_MOC5: 0}
    t0 = time.perf_counter()
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        fo.write(HDR.pack(MAGIC, block, 0))
        while True:
            chunk = fi.read(block)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
            body, tag = zlib.compress(chunk, level), TAG_DEFLATE
            if len(body) >= len(chunk):
                body, tag = chunk, TAG_STORED
            elif codec == "moc5" and len(chunk) <= moc5_limit:
                entry = R.lz_best_file(chunk, 1, grids=(R.LZ_COMBOS,),
                                       level=level, jobs=jobs, fast=True)[0]
                if entry is not None and len(entry[0]) < len(body):
                    body, tag = entry[0], TAG_MOC5
            counts[tag] += 1
            fo.write(REC.pack(tag, len(body)))
            fo.write(body)
            if progress:
                progress(total)
        fo.write(TRAILER.pack(TAG_END, 0, total, digest.digest()))
    return {"bytes": total, "packed": os.path.getsize(dst),
            "secs": time.perf_counter() - t0, "blocks": counts}


def decompress_stream(src, dst, progress=None) -> dict:
    """Rebuild `src` into `dst`, checking every block and the trailer hash."""
    import moc5_rc as R
    digest = hashlib.sha256()
    t0 = time.perf_counter()
    tmp = f"{dst}.partial"
    try:
        _decode_into(src, tmp, digest, R, progress)
        total = os.path.getsize(tmp)
        os.replace(tmp, dst)             # the output appears only once it verified
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return {"bytes": total, "secs": time.perf_counter() - t0}


def _decode_into(src, dst, digest, R, progress) -> None:
    total = 0
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        head = fi.read(HDR.size)
        if len(head) != HDR.size:
            raise ValueError("truncated stream header")
        magic, block, _flags = HDR.unpack(head)
        if magic != MAGIC:
            raise ValueError("not a MOC5 stream")
        if not 1024 <= block <= MAX_DECLARED:
            raise ValueError(f"implausible block size {block} in the stream header")
        while True:
            rec = fi.read(REC.size)
            if len(rec) != REC.size:
                raise ValueError(f"truncated record header after {total} bytes")
            tag, length = REC.unpack(rec)
            if tag == TAG_END:
                tail = fi.read(TRAILER.size - REC.size)
                if len(tail) != TRAILER.size - REC.size:
                    raise ValueError("truncated trailer")
                want_total, want_hash = struct.unpack("<Q32s", tail)
                if want_total != total:
                    raise ValueError(
                        f"stream declares {want_total} bytes, decoded {total}")
                if want_hash != digest.digest():
                    raise ValueError("checksum mismatch: the stream is damaged")
                break
            body = fi.read(length)
            if len(body) != length:
                raise ValueError(f"truncated record body after {total} bytes")
            try:
                if tag == TAG_STORED:
                    chunk = body
                elif tag == TAG_DEFLATE:
                    chunk = inflate_bounded(body, block)
                elif tag == TAG_MOC5:
                    chunk = R.decompress_lz(body)
                else:
                    raise ValueError(f"unknown record tag {tag}")
            except (zlib.error, ValueError, MemoryError) as exc:
                raise ValueError(
                    f"block at {total} bytes does not decode: {exc}") from exc
            if len(chunk) > block:
                raise ValueError(f"record of {len(chunk)} bytes exceeds the {block} "
                                 "byte block declared in the header")
            digest.update(chunk)
            total += len(chunk)
            fo.write(chunk)
            if progress:
                progress(total)


def declared_total(src) -> int:
    """The input length the stream's trailer promises, for a progress line."""
    with open(src, "rb") as fi:
        fi.seek(0, os.SEEK_END)
        size = fi.tell()
        if size < TRAILER.size:
            return 0
        fi.seek(size - TRAILER.size)
        tail = fi.read(TRAILER.size)
    if len(tail) != TRAILER.size:
        return 0
    return TRAILER.unpack(tail)[2]


def peak_mb() -> float:
    """Peak resident memory of this process, in MiB."""
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="MOC 5.0 block stream (any file size)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("compress")
    c.add_argument("src")
    c.add_argument("dst")
    c.add_argument("--block", type=int, default=BLOCK,
                   help="payload block size in bytes (default 1 MiB)")
    c.add_argument("--level", type=int, default=6, help="deflate level (default 6)")
    c.add_argument("--codec", choices=("deflate", "moc5"), default="deflate",
                   help="deflate never searches (fast, the default); moc5 also "
                        "tries the search on blocks up to --moc5-limit")
    c.add_argument("--moc5-limit", type=int, default=MOC5_LIMIT)
    c.add_argument("--jobs", type=int, default=1)
    d = sub.add_parser("decompress")
    d.add_argument("src")
    d.add_argument("dst")
    args = ap.parse_args(argv)

    mb = lambda n: n / 1e6
    if args.cmd == "compress":
        res = compress_stream(args.src, args.dst, args.block, args.level,
                              args.codec, args.moc5_limit, args.jobs,
                              progress=reporter(os.path.getsize(args.src)))
        b, p, s = res["bytes"], res["packed"], res["secs"]
        print(f"{b} -> {p} bytes ({100 * (1 - p / max(1, b)):.1f}% smaller) in "
              f"{s:.1f} s, {mb(b) / s:.1f} MB/s, peak RSS {peak_mb():.0f} MiB "
              f"[stored {res['blocks'][TAG_STORED]}, deflate "
              f"{res['blocks'][TAG_DEFLATE]}, moc5 {res['blocks'][TAG_MOC5]}]")
    else:
        res = decompress_stream(args.src, args.dst,
                                progress=reporter(declared_total(args.src)))
        b, s = res["bytes"], res["secs"]
        print(f"{b} bytes rebuilt in {s:.1f} s, {mb(b) / s:.1f} MB/s, "
              f"checksum ok, peak RSS {peak_mb():.0f} MiB")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
