#!/usr/bin/env python3
"""MOC 5.0 streaming container: any file size, one block in memory.

The in-memory container (`moc5_rc.py`) needs the whole file in RAM, so its size
stops where memory stops: the page caps an upload at its memory limit.  This
module wraps MOC's own containers in a block stream, so the input can be as
large as the disk and the process keeps one block in RAM (1 MiB by default).

    python3 moc5_stream.py compress big.bin big.moc5s
    python3 moc5_stream.py decompress big.moc5s back.bin

Every block is MOC's own codec (`moc_only` or the range coder) or the input
bytes stored unchanged.  No block is ever handed to deflate, Brotli or LZMA:
the `deflate` codec exists only to compare against, and a reader still decodes
old files that carry deflate blocks.

Format ("MOC5S1"):

    magic      7 bytes   b"MOC5S1\\n"
    u32        block size the writer used
    u32        flags (0)
    records    until the trailer:
        u8     tag: 0 stored, 1 deflate (old files only), 2 MOC5 container
        u32    body length
        bytes  body
    trailer    tag 0xFF, u32 0, u64 total input bytes, sha256 of the whole input

Blocks are independent, so a damaged or truncated file fails loudly: the
trailer hash covers the input byte for byte, and the decoder stops at the first
short record.  The writer decodes its own output before it reports success.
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

# codec "moc5" is the production path; "deflate" is the outside reference the
# benchmark uses, and it never runs unless a caller asks for it by name.
CODECS = ("moc5", "deflate")
EFFORT_FAST, EFFORT_SEARCH = "fast", "search"
EFFORTS = (EFFORT_FAST, EFFORT_SEARCH)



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


def moc_block(data: bytes, effort: str = EFFORT_FAST, jobs: int = 1) -> tuple[bytes, int]:
    """The smallest MOC-only container for one block, or the block stored.

    Both efforts go through `moc5_rc.production`, the one production encoder.
    "fast" is the range coder, about a second per MiB; "search" is the full
    search, minutes per MiB, so only blocks up to `MOC5_LIMIT` should ask for
    it.  Nothing here can call deflate, Brotli or LZMA.
    """
    import moc5_rc as R
    blob, _tag = R.production(data, EFFORT_SEARCH if effort == EFFORT_SEARCH
                              else "fast", grids=(R.LZ_COMBOS,), fast=True,
                              jobs=jobs)
    if len(blob) < len(data):
        return blob, TAG_MOC5
    return data, TAG_STORED


def compress_stream(src, dst, block: int = BLOCK, level: int = 9,
                    codec: str = "moc5", effort: str = EFFORT_FAST,
                    moc5_limit: int = MOC5_LIMIT, jobs: int = 1,
                    verify: bool = True, progress=None) -> dict:
    """Compress `src` into `dst`, one block at a time, with MOC's codec alone.

    `codec` "moc5" (the production default) never calls an outside compressor;
    "deflate" is the benchmark's reference and must be asked for by name.
    `effort` "fast" uses the range coder, "search" runs the full search on
    blocks up to `moc5_limit` (a larger `block` is cut down to it, and the
    header records the size actually used).  `verify` decodes the result and
    compares it with the input before this returns.
    """
    if codec not in CODECS:
        raise ValueError(f"unknown codec {codec!r}")
    if effort not in EFFORTS:
        raise ValueError(f"unknown effort {effort!r}")
    if block < 1024:
        raise ValueError("block size must be at least 1024 bytes")
    if block > BLOCK_MAX:
        raise ValueError(f"block size must be at most {BLOCK_MAX} bytes")
    if codec == "moc5" and effort == EFFORT_SEARCH:
        if moc5_limit < 1024:
            raise ValueError("moc5_limit must be at least 1024 bytes")
        block = min(block, moc5_limit)     # the search is minutes per MiB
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
            if codec == "moc5":
                body, tag = moc_block(chunk, effort, jobs)
            else:
                body, tag = zlib.compress(chunk, level), TAG_DEFLATE
                if len(body) >= len(chunk):
                    body, tag = chunk, TAG_STORED
            counts[tag] += 1
            fo.write(REC.pack(tag, len(body)))
            fo.write(body)
            if progress:
                progress(total)
        fo.write(TRAILER.pack(TAG_END, 0, total, digest.digest()))
    res = {"bytes": total, "packed": os.path.getsize(dst),
           "secs": time.perf_counter() - t0, "blocks": counts,
           "codec": codec, "effort": effort, "block": block}
    if verify:
        _verify(dst, digest.digest(), total)
        res["verified"] = True
    return res


def _verify(src: str, want_hash: bytes, want_total: int) -> None:
    """Decode `src` and compare it with the input, then delete the copy.

    The block stream's trailer check already recomputes the hash while it
    decodes, so a wrong byte anywhere fails here.  The decoded copy goes to a
    temporary file beside the stream, never into memory.
    """
    tmp = f"{src}.check"
    try:
        decompress_stream(src, tmp)
        if os.path.getsize(tmp) != want_total:
            raise ValueError("the verified copy has the wrong length")
        digest = hashlib.sha256()
        with open(tmp, "rb") as fi:
            while True:
                chunk = fi.read(1 << 20)
                if not chunk:
                    break
                digest.update(chunk)
        if digest.digest() != want_hash:
            raise ValueError("the verified copy does not match the input")
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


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
    c.add_argument("--level", type=int, default=9,
                   help="deflate level; used by --codec deflate only (default 9)")
    c.add_argument("--codec", choices=CODECS, default="moc5",
                   help="moc5 compresses every block with MOC's own codec "
                        "(default); deflate is the benchmark reference only")
    c.add_argument("--effort", choices=EFFORTS, default=EFFORT_FAST,
                   help="fast = range coder, about a second per MiB (default); "
                        "search = the full search, minutes per MiB, blocks "
                        "cut to --moc5-limit")
    c.add_argument("--moc5-limit", type=int, default=MOC5_LIMIT)
    c.add_argument("--jobs", type=int, default=1)
    c.add_argument("--no-verify", action="store_true",
                   help="skip the decode-and-compare check of the output")
    d = sub.add_parser("decompress")
    d.add_argument("src")
    d.add_argument("dst")
    args = ap.parse_args(argv)

    mb = lambda n: n / 1e6
    if args.cmd == "compress":
        res = compress_stream(args.src, args.dst, args.block, args.level,
                              args.codec, args.effort, args.moc5_limit,
                              args.jobs, verify=not args.no_verify,
                              progress=reporter(os.path.getsize(args.src)))
        b, p, s = res["bytes"], res["packed"], res["secs"]
        blocks = [f"stored {res['blocks'][TAG_STORED]}"]
        if res["blocks"][TAG_DEFLATE]:
            blocks.append(f"deflate {res['blocks'][TAG_DEFLATE]}")
        blocks.append(f"moc5 {res['blocks'][TAG_MOC5]}")
        check = ", verified" if res.get("verified") else ""
        print(f"{b} -> {p} bytes ({100 * (1 - p / max(1, b)):.1f}% smaller) in "
              f"{s:.1f} s, {mb(b) / s:.1f} MB/s, peak RSS {peak_mb():.0f} MiB, "
              f"block {res['block']}, codec {res['codec']}/{res['effort']}"
              f"{check} [{', '.join(blocks)}]")
    else:
        res = decompress_stream(args.src, args.dst,
                                progress=reporter(declared_total(args.src)))
        b, s = res["bytes"], res["secs"]
        print(f"{b} bytes rebuilt in {s:.1f} s, {mb(b) / s:.1f} MB/s, "
              f"checksum ok, peak RSS {peak_mb():.0f} MiB")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
