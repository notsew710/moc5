#!/usr/bin/env python3
"""
MOC 5.0 -- 3D volumetric compression engine (lossless, round-trip verified).

A byte stream is laid out as a volume V(x, y, z) with an explicit shape
(nx, ny, nz) that is stored in the container, then transformed before DEFLATE.

Modes
  perm    Volumetric sweep: emit bytes in the order of their projection onto a
          spherical direction.  The order is regenerated from an integer
          direction triple, so the header only carries 3 x int16.
  delta   Prediction: each byte is replaced by its residue against an already
          decoded neighbour.
            x / y / z   single-axis DPCM (z is the true 3D neighbour)
            avg         mean of the three causal neighbours
            med         LOCO-I median predictor on the x/y plane
            adapt       every 1 KiB block picks its own axis (pattern fusion)

compress() always compares its result against a plain deflate fallback (mode
2) and, when the brotli module is installed, against Brotli quality 11 (mode
5), so the container can never be larger than either one.  It also tries a
reversible filter in front of Brotli or LZMA (mode 7): a delta for flat data
and a column grouping for tables, because a table repeats down a column and
Brotli on the raw bytes cannot see that.  pick_container() is that one choice,
and every CLI path uses it.

Container (24 bytes, little endian):
    magic "MOC5"  4 | mode 1 | axis 1 | dx,dy,dz int16 6 | n uint32 4
    nx uint32 4 | ny uint32 4        (nz = ceil(n / (nx*ny)))

Usage
    python3 moc5_volume.py verify
    python3 moc5_volume.py bench [--step 30] [--level 9]
    python3 moc5_volume.py compress in.bin out.moc5 [--mode delta --axis 5 --nx 512]
    python3 moc5_volume.py decompress out.moc5 back.bin
"""

from __future__ import annotations

import argparse
import lzma
import math
import os
import random
import struct
import sys
import time
import zlib

MAGIC = b"MOC5"
HEADER = struct.Struct("<4sBBhhhIII")
AXES = {0: "x", 1: "y", 2: "z", 3: "avg", 4: "med", 5: "adapt"}
BLOCK = 1024
ADAPT_RAW = 3
DIR_SCALE = 1024
NOISE_SEED = 2026

# Container modes that carry no transform of their own.  Mode 2 is deflate on
# the raw bytes, mode 5 is a bare Brotli payload (Part 42).  Brotli is optional.
BROTLI_MODE = 5
BROTLI_QUALITY = 11

try:                      # optional: one more candidate for the container
    import brotli as _brotli
except Exception:         # pragma: no cover - the module is optional
    _brotli = None


# --------------------------------------------------------------------------
# geometry
# --------------------------------------------------------------------------
def icbrt(n: int) -> int:
    if n <= 1:
        return 1
    r = int(round(n ** (1.0 / 3.0)))
    while r * r * r < n:
        r += 1
    while r > 1 and (r - 1) ** 3 >= n:
        r -= 1
    return r


def grid_shape(n: int) -> tuple[int, int, int]:
    """Cube layout: the default when the caller has no better geometry."""
    if n <= 0:
        return (1, 1, 1)
    nx = icbrt(n)
    ny = nx
    nz = -(-n // (nx * ny))
    return nx, ny, nz


def shape_from(n: int, nx: int, ny: int | None = None) -> tuple[int, int, int]:
    nx = max(1, min(int(nx), max(1, n)))
    ny = -(-n // nx) if ny is None else int(ny)
    ny = max(1, ny)
    nz = max(1, -(-n // (nx * ny)))
    return nx, ny, nz


def candidate_shapes(n: int) -> list[tuple[int, int]]:
    """Volumes worth testing: cube, flat strips of common widths, square slabs."""
    if n <= 0:
        return [(1, 1)]
    out: list[tuple[int, int]] = []
    cube = grid_shape(n)
    out.append((cube[0], cube[1]))
    for w in (32, 64, 128, 256, 512, 1024):
        if w <= n:
            out.append((w, -(-n // w)))
    for w in (16, 32, 64, 128, 256):
        if w * w <= n:
            out.append((w, w))
    seen = set()
    uniq = []
    for s in out:
        if s not in seen:
            seen.add(s)
            uniq.append(s)
    return uniq


def direction(az: float, el: float, scale: int = DIR_SCALE) -> tuple[int, int, int]:
    a = math.radians(az)
    e = math.radians(el)
    v = (math.cos(e) * math.cos(a), math.cos(e) * math.sin(a), math.sin(e))
    d = [int(round(c * scale)) for c in v]
    if d == [0, 0, 0]:
        d = [0, 0, scale]
    g = math.gcd(math.gcd(abs(d[0]), abs(d[1])), abs(d[2])) or 1
    return (d[0] // g, d[1] // g, d[2] // g)


def scan_order(n: int, d: tuple[int, int, int], shape=None) -> list[int]:
    """Byte indices in volumetric sweep order (exact integer keys)."""
    nx, ny, nz = shape or grid_shape(n)
    dx, dy, dz = d
    xy = nx * ny
    offset = 1 << 24
    keys = []
    append = keys.append
    for i in range(n):
        x = i % nx
        y = (i // nx) % ny
        z = i // xy
        append(((x * dx + y * dy + z * dz + offset) << 32) | i)
    keys.sort()
    mask = (1 << 32) - 1
    return [k & mask for k in keys]


# --------------------------------------------------------------------------
# single-axis DPCM
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# native predictors: the loops below have C twins in moc5_lit.c (same arithmetic,
# checked byte for byte by tests.py).  _native() is None when there is no
# compiler or MOC5_NO_C is set, and every function then runs its Python loop.
# --------------------------------------------------------------------------
_NATIVE = [False, None]


def _native():
    if not _NATIVE[0]:
        _NATIVE[0] = True
        try:
            import ctypes
            import moc5_rc
            lib = moc5_rc._lit_c_lib()
            if lib is not None:
                u8p, i64 = ctypes.POINTER(ctypes.c_uint8), ctypes.c_int64
                lib.moc5_delta.argtypes = [u8p, u8p, i64, ctypes.c_int, i64, i64, ctypes.c_int]
                lib.moc5_med.argtypes = [u8p, u8p, i64, i64, i64, ctypes.c_int]
                lib.moc5_adaptive_enc.argtypes = [u8p, u8p, u8p, i64, i64, i64]
                lib.moc5_adaptive_dec.argtypes = [u8p, u8p, u8p, i64, i64, i64, i64]
                for f in (lib.moc5_delta, lib.moc5_med, lib.moc5_adaptive_enc,
                          lib.moc5_adaptive_dec):
                    f.restype = ctypes.c_int
                _NATIVE[1] = lib
        except Exception:
            _NATIVE[1] = None
    return _NATIVE[1]


def _buf(data):
    import ctypes
    return (ctypes.c_uint8 * max(1, len(data))).from_buffer_copy(data or b"\0")


def _out(n):
    import ctypes
    return (ctypes.c_uint8 * max(1, n))()



def delta_encode_py(data: bytes, axis: int, nx: int, ny: int) -> bytes:
    n = len(data)
    out = bytearray(n)
    if axis == 0:
        for i in range(n):
            out[i] = data[i] if i % nx == 0 else (data[i] - data[i - 1]) & 255
    elif axis == 1:
        if nx >= n:
            return bytes(data)
        for i in range(n):
            out[i] = data[i] if (i // nx) % ny == 0 else (data[i] - data[i - nx]) & 255
    elif axis == 2:
        step = nx * ny
        if step >= n:
            return bytes(data)
        out[:step] = data[:step]
        for i in range(step, n):
            out[i] = (data[i] - data[i - step]) & 255
    elif axis == 3:
        xy = nx * ny
        for i in range(n):
            x = i % nx
            y = (i // nx) % ny
            z = i // xy
            total = 0
            count = 0
            if x:
                total += data[i - 1]
                count += 1
            if y:
                total += data[i - nx]
                count += 1
            if z:
                total += data[i - xy]
                count += 1
            pred = total // count if count else 0
            out[i] = (data[i] - pred) & 255
    else:
        raise ValueError(f"unknown axis {axis}")
    return bytes(out)


def delta_decode_py(data: bytes, axis: int, nx: int, ny: int) -> bytes:
    n = len(data)
    out = bytearray(n)
    if axis == 0:
        for i in range(n):
            out[i] = data[i] if i % nx == 0 else (data[i] + out[i - 1]) & 255
    elif axis == 1:
        if nx >= n:
            return bytes(data)
        for i in range(n):
            out[i] = data[i] if (i // nx) % ny == 0 else (data[i] + out[i - nx]) & 255
    elif axis == 2:
        step = nx * ny
        if step >= n:
            return bytes(data)
        out[:step] = data[:step]
        for i in range(step, n):
            out[i] = (data[i] + out[i - step]) & 255
    elif axis == 3:
        xy = nx * ny
        for i in range(n):
            x = i % nx
            y = (i // nx) % ny
            z = i // xy
            total = 0
            count = 0
            if x:
                total += out[i - 1]
                count += 1
            if y:
                total += out[i - nx]
                count += 1
            if z:
                total += out[i - xy]
                count += 1
            pred = total // count if count else 0
            out[i] = (data[i] + pred) & 255
    else:
        raise ValueError(f"unknown axis {axis}")
    return bytes(out)


# --------------------------------------------------------------------------
# median predictor (LOCO-I on the x/y plane)
# --------------------------------------------------------------------------
def _med_predict(a, b, c):
    if a is None and b is None:
        return 0
    if b is None:
        return a
    if a is None:
        return b
    if c is None:
        return (a + b) >> 1
    hi = a if a > b else b
    lo = b if a > b else a
    if c >= hi:
        return lo
    if c <= lo:
        return hi
    return a + b - c


def med_encode_py(data: bytes, nx: int, ny: int) -> bytes:
    n = len(data)
    out = bytearray(n)
    for i in range(n):
        x = i % nx
        y = (i // nx) % ny
        a = data[i - 1] if x else None
        b = data[i - nx] if y else None
        c = data[i - nx - 1] if (x and y) else None
        out[i] = (data[i] - _med_predict(a, b, c)) & 255
    return bytes(out)


def med_decode_py(data: bytes, nx: int, ny: int) -> bytes:
    n = len(data)
    out = bytearray(n)
    for i in range(n):
        x = i % nx
        y = (i // nx) % ny
        a = out[i - 1] if x else None
        b = out[i - nx] if y else None
        c = out[i - nx - 1] if (x and y) else None
        out[i] = (data[i] + _med_predict(a, b, c)) & 255
    return bytes(out)


# --------------------------------------------------------------------------
# per-block adaptive axis (pattern fusion)
# --------------------------------------------------------------------------
def _block_pred(buf, i, axis, nx, ny):
    if axis == ADAPT_RAW:
        return 0
    if axis == 0:
        return buf[i - 1] if i % nx else 0
    if axis == 1:
        return buf[i - nx] if (i // nx) % ny else 0
    return buf[i - nx * ny] if i >= nx * ny else 0


def adaptive_encode_py(data: bytes, nx: int, ny: int):
    n = len(data)
    nblocks = -(-n // BLOCK)
    choices = bytearray(nblocks)
    resid = bytearray(n)
    for b in range(nblocks):
        start = b * BLOCK
        end = min(n, start + BLOCK)
        best_cost = None
        best_axis = ADAPT_RAW
        for axis in (0, 1, 2, ADAPT_RAW):
            cost = 0
            for i in range(start, end):
                d = (data[i] - _block_pred(data, i, axis, nx, ny)) & 255
                cost += d if d < 128 else 256 - d
            if best_cost is None or cost < best_cost:
                best_cost = cost
                best_axis = axis
        choices[b] = best_axis
        for i in range(start, end):
            resid[i] = (data[i] - _block_pred(data, i, best_axis, nx, ny)) & 255
    return bytes(choices), bytes(resid)


def adaptive_decode_py(resid: bytes, choices: bytes, nx: int, ny: int) -> bytes:
    n = len(resid)
    out = bytearray(n)
    for b, axis in enumerate(choices):
        start = b * BLOCK
        end = min(n, start + BLOCK)
        for i in range(start, end):
            out[i] = (resid[i] + _block_pred(out, i, axis, nx, ny)) & 255
    return bytes(out)


def delta_encode(data: bytes, axis: int, nx: int, ny: int) -> bytes:
    lib = _native()
    if lib is not None and data and 0 <= axis <= 3 and nx > 0 and ny > 0:
        out = _out(len(data))
        if lib.moc5_delta(_buf(data), out, len(data), axis, nx, ny, 0) == 0:
            return bytes(out[:len(data)])
    return delta_encode_py(data, axis, nx, ny)


def delta_decode(data: bytes, axis: int, nx: int, ny: int) -> bytes:
    lib = _native()
    if lib is not None and data and 0 <= axis <= 3 and nx > 0 and ny > 0:
        out = _out(len(data))
        if lib.moc5_delta(_buf(data), out, len(data), axis, nx, ny, 1) == 0:
            return bytes(out[:len(data)])
    return delta_decode_py(data, axis, nx, ny)


def med_encode(data: bytes, nx: int, ny: int) -> bytes:
    lib = _native()
    if lib is not None and data and nx > 0 and ny > 0:
        out = _out(len(data))
        if lib.moc5_med(_buf(data), out, len(data), nx, ny, 0) == 0:
            return bytes(out[:len(data)])
    return med_encode_py(data, nx, ny)


def med_decode(data: bytes, nx: int, ny: int) -> bytes:
    lib = _native()
    if lib is not None and data and nx > 0 and ny > 0:
        out = _out(len(data))
        if lib.moc5_med(_buf(data), out, len(data), nx, ny, 1) == 0:
            return bytes(out[:len(data)])
    return med_decode_py(data, nx, ny)


def adaptive_encode(data: bytes, nx: int, ny: int):
    lib = _native()
    if lib is not None and data and nx > 0 and ny > 0:
        n = len(data)
        nblocks = -(-n // BLOCK)
        choices, resid = _out(nblocks), _out(n)
        if lib.moc5_adaptive_enc(_buf(data), choices, resid, n, nx, ny) == 0:
            return bytes(choices[:nblocks]), bytes(resid[:n])
    return adaptive_encode_py(data, nx, ny)


def adaptive_decode(resid: bytes, choices: bytes, nx: int, ny: int) -> bytes:
    lib = _native()
    if lib is not None and resid and nx > 0 and ny > 0 and choices and \
            len(choices) * BLOCK >= len(resid) - BLOCK + 1 and set(choices) <= {0, 1, 2, ADAPT_RAW}:
        n = len(resid)
        out = _out(n)
        if lib.moc5_adaptive_dec(_buf(resid), _buf(choices), out, n, nx, ny, len(choices)) == 0:
            return bytes(out[:n])
    return adaptive_decode_py(resid, choices, nx, ny)



# --------------------------------------------------------------------------
# container
# --------------------------------------------------------------------------
def compress(
    data: bytes,
    mode: str = "delta",
    axis: int = 5,
    az: float = 0.0,
    el: float = 0.0,
    nx: int | None = None,
    ny: int | None = None,
    level: int = 9,
    fallback: bool = True,
) -> bytes:
    n = len(data)
    extra = b""
    if mode == "perm":
        d = direction(az, el)
        gx, gy, _ = grid_shape(n)
        order = scan_order(n, d, (gx, gy, 1))
        transformed = bytes(data[i] for i in order)
        head = HEADER.pack(MAGIC, 0, 0, d[0], d[1], d[2], n, gx, gy)
    elif mode == "delta":
        gx, gy, _ = shape_from(n, nx, ny) if nx else grid_shape(n)
        if axis == 5:
            extra, transformed = adaptive_encode(data, gx, gy)
        elif axis == 4:
            transformed = med_encode(data, gx, gy)
        else:
            transformed = delta_encode(data, axis, gx, gy)
        head = HEADER.pack(MAGIC, 1, axis, 0, 0, 0, n, gx, gy)
    else:
        raise ValueError(f"unknown mode {mode!r}")
    blob = head + extra + zlib.compress(transformed, level)
    if not fallback:
        return blob
    return pick_container(data, blob, level)[0]


def deflate_blob(data: bytes, level: int = 9) -> bytes:
    """Container mode 2: deflate on the raw bytes, no transform."""
    return HEADER.pack(MAGIC, 2, 0, 0, 0, 0, len(data), 0, 0) + zlib.compress(data, level)


def brotli_blob(data: bytes, quality: int = BROTLI_QUALITY) -> bytes | None:
    """Container mode 5: a bare Brotli payload, or None when brotli is absent."""
    payload = _brotli_payload(data)
    if payload is None:
        return None
    return (HEADER.pack(MAGIC, BROTLI_MODE, 0, 0, 0, 0, len(data), 0, 0)
            + payload)


PICK_SEARCH, PICK_DEFLATE, PICK_BROTLI = "search", "deflate", "brotli"
PICK_STORED = "stored"


STORED_TAG = 0xFF           # a MOC5 container starts with b"MOC5", never 0xFF


def stored_blob(data: bytes) -> bytes:
    """The raw bytes behind one tag byte: the floor for incompressible input."""
    return bytes([STORED_TAG]) + data

# --------------------------------------------------------------------------
# mode 7: a reversible filter, then Brotli or LZMA (Part 48)
# --------------------------------------------------------------------------
# The filter is the win: Brotli on raw bytes cannot see that a CSV column, a
# flat raster or a volume repeats along one axis, and every backend then reads
# mostly-zero residues.  Measured on the corpus, the best candidate per class:
#   tabular  columns + lzma   8 420 B  against Brotli 14 599 B
#   raster   delta + brotli 111 531 B  against Brotli 148 342 B
#   volume   delta + lzma     5 024 B  against Brotli  31 747 B
FILTER_MODE = 7
FILTER_NONE, FILTER_DELTA, FILTER_COLUMNS = 0, 1, 2
FILTER_NAMES = {FILTER_NONE: "raw", FILTER_DELTA: "delta",
                FILTER_COLUMNS: "columns"}
BACKEND_BROTLI, BACKEND_LZMA = 0, 1
BACKEND_NAMES = {BACKEND_BROTLI: "brotli", BACKEND_LZMA: "lzma"}
BROTLI_MODE_SCAN_MAX = 1 << 20    # above this, only MODE_GENERIC pays its way
FILTER_MAX = 4 << 20              # the filtered candidates stop here (seconds)


def delta1_encode(data: bytes) -> bytes:
    """Each byte against the one before it; the residues carry the structure."""
    out = bytearray(len(data))
    prev = 0
    for i, byte in enumerate(data):
        out[i] = (byte - prev) & 0xFF
        prev = byte
    return bytes(out)


def delta1_decode(data: bytes) -> bytes:
    out = bytearray(len(data))
    acc = 0
    for i, residue in enumerate(data):
        acc = (acc + residue) & 0xFF
        out[i] = acc
    return bytes(out)


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        out.append(byte | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        if pos >= len(buf):
            raise ValueError("truncated field length")
        byte = buf[pos]
        pos += 1
        n |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return n, pos
        shift += 7
        if shift > 35:
            raise ValueError("field length is not a varint")


def columns_encode(data: bytes) -> tuple[bytes, int, int]:
    """Rows of comma-separated fields grouped by column; lengths in varints.

    `data.split(b"\n")` keeps a trailing empty row, so joining the rebuilt rows
    with a newline reproduces the input byte for byte, whatever the line ending
    and however uneven the field counts are.
    """
    rows = [line.split(b",") for line in data.split(b"\n")]
    ncols = max((len(fields) for fields in rows), default=0)
    # Each row's own field count travels first: a short row must not come back
    # with the empty fields that padded it to ncols.
    out = bytearray()
    for fields in rows:
        out += _varint(len(fields))
    for col in range(ncols):
        for fields in rows:
            field = fields[col] if col < len(fields) else b""
            out += _varint(len(field))
            out += field
    return bytes(out), ncols, len(rows)


def columns_decode(stream: bytes, ncols: int, nrows: int) -> bytes:
    counts = []
    pos = 0
    for _row in range(nrows):
        count, pos = _read_varint(stream, pos)
        counts.append(count)
    cols = []
    for _col in range(ncols):
        fields = []
        for _row in range(nrows):
            size, pos = _read_varint(stream, pos)
            fields.append(stream[pos:pos + size])
            pos += size
        cols.append(fields)
    if pos != len(stream):
        raise ValueError(f"{len(stream) - pos} bytes left after the columns")
    rows = []
    for row in range(nrows):
        rows.append(b",".join(cols[col][row] for col in range(counts[row])))
    return b"\n".join(rows)


def _brotli_payload(data: bytes) -> bytes | None:
    """Brotli at quality 11 in whichever mode is smallest.

    The mode is a hint to the encoder only, so the decoder needs nothing to undo
    it: a stream says which mode made it.
    """
    if _brotli is None:
        return None
    modes = (0, 1, 2) if len(data) <= BROTLI_MODE_SCAN_MAX else (0,)
    best = None
    for mode in modes:
        try:
            payload = _brotli.compress(data, quality=BROTLI_QUALITY,
                                       lgwin=24, mode=mode)
        except TypeError:      # an older binding without `mode`
            payload = _brotli.compress(data, quality=BROTLI_QUALITY, lgwin=24)
            modes = (0,)
        if best is None or len(payload) < len(best):
            best = payload
    return best


def _backend_payload(data: bytes, backend: int, preset: int | None = None) -> bytes | None:
    if backend == BACKEND_BROTLI:
        return _brotli_payload(data)
    return lzma.compress(data, format=lzma.FORMAT_XZ,
                         preset=9 | lzma.PRESET_EXTREME if preset is None else preset)


def filtered_blob(data: bytes, filter_id: int,
                  backend: int = BACKEND_LZMA, preset: int | None = None) -> bytes | None:
    """Mode 7, or None when the filter does not apply or the backend is absent."""
    gx = gy = 0
    if filter_id == FILTER_DELTA:
        stream = delta1_encode(data)
    elif filter_id == FILTER_COLUMNS:
        if not _looks_columns(data):
            return None
        stream, gx, gy = columns_encode(data)
    else:
        stream = data
    payload = _backend_payload(stream, backend, preset)
    if payload is None:
        return None
    return (HEADER.pack(MAGIC, FILTER_MODE, filter_id, backend, 0, 0, len(data),
                        gx, gy) + payload)


def _looks_columns(data: bytes) -> bool:
    """Cheap test for a row-and-comma table: enough rows, steady field count."""
    if len(data) < 64 or b"\n" not in data or b"," not in data:
        return False
    lines = data.split(b"\n")
    if len(lines) < 16:
        return False
    counts = {line.count(b",") for line in lines[:512] if line}
    return len(counts) <= 2


def filtered_decode(blob: bytes) -> bytes:
    magic, _mode, filter_id, backend, _dz, _a, n, gx, gy = HEADER.unpack_from(blob, 0)
    payload = blob[HEADER.size:]
    if filter_id not in FILTER_NAMES:
        raise ValueError(f"unknown filter {filter_id}")
    if backend not in BACKEND_NAMES:
        raise ValueError(f"unknown backend {backend}")
    # The filtered stream is the input plus one length byte per field (and one
    # field count per row) for the columns filter, so it can pass n but not
    # twice it.  A forged body stops at that bound, as the deflate path does.
    limit = n if filter_id != FILTER_COLUMNS else 2 * n + 1024
    if backend == BACKEND_LZMA:
        stream = lzma_bounded(payload, limit)
    else:
        stream = brotli_bounded(payload, limit)
    if filter_id == FILTER_DELTA:
        out = delta1_decode(stream)
    elif filter_id == FILTER_COLUMNS:
        out = columns_decode(stream, gx, gy)
    elif filter_id == FILTER_NONE:
        out = stream
    else:
        raise ValueError(f"unknown filter {filter_id}")
    if len(out) != n:
        raise ValueError(f"decoded {len(out)} bytes, expected {n}")
    return out


def check_input_size(n: int) -> None:
    """Refuse a file too large for one container, and name the way out.

    The header holds the length in 32 bits, and the decoder refuses anything
    over `MAX_DECLARED`, so a 200 GB file cannot be one container however much
    memory the host has.  `moc5_stream.py` (and the page's block stream) keep
    one block in memory and carry a 64-bit total, so that is what to use.
    """
    if n > MAX_DECLARED:
        raise ValueError(
            f"{n} bytes is over the {MAX_DECLARED} byte limit of one container; "
            "use moc5_stream.py, which compresses the file in blocks")


FAST_LZMA_PRESET = 6      # ~8 MB/s where preset 9 + EXTREME runs ~2 MB/s


def pick_fast(data: bytes, search: bytes | None = None,
              level: int = 6) -> tuple[bytes, str]:
    """The cheap container choice: no Brotli quality 11, no extreme LZMA.

    Deflate, the stored form, LZMA at a fast preset (also behind the columns
    filter when the file looks like a table) and, if given, a search result.
    Tens of MB/s on a normal file, and every container it returns decodes with
    the same `decompress` as the slow path.
    """
    check_input_size(len(data))
    best, tag = deflate_blob(data, level), PICK_DEFLATE
    if search is not None and len(search) < len(best):
        best, tag = search, PICK_SEARCH
    if len(data) + 1 < len(best):
        best, tag = stored_blob(data), PICK_STORED
    if len(data) <= FILTER_MAX and len(best) > 1:
        ids = (FILTER_NONE, FILTER_COLUMNS) if _looks_columns(data) else (FILTER_NONE,)
        for filter_id in ids:
            blob = filtered_blob(data, filter_id, BACKEND_LZMA, FAST_LZMA_PRESET)
            if blob is not None and len(blob) < len(best):
                best, tag = blob, f"{FILTER_NAMES[filter_id]}+{BACKEND_NAMES[BACKEND_LZMA]}"
    return best, tag


def pick_container(data: bytes, search: bytes | None = None,
                  level: int = 9) -> tuple[bytes, str]:
    """The one container choice: every CLI path calls this (Part 43).

    Raises ValueError for a file a single container cannot describe; the
    caller then has the block stream to fall back on.

    The candidates are the search's own container, a plain deflate container
    and, when the brotli module is installed, Brotli at quality 11.  The
    smallest ships, so the container is never larger than deflate or Brotli
    alone.  Returns (blob, tag) with tag in ("search", "deflate", "brotli").
    """
    check_input_size(len(data))
    best, tag = deflate_blob(data, level), PICK_DEFLATE
    if search is not None and len(search) < len(best):
        best, tag = search, PICK_SEARCH
    br = brotli_blob(data)
    if br is not None and len(br) < len(best):
        best, tag = br, PICK_BROTLI
    if len(data) + 1 < len(best):
        best, tag = stored_blob(data), PICK_STORED
    # The filtered candidates go last because they are the slow ones, and they
    # only have to beat what the plain paths already found.
    if len(data) <= FILTER_MAX:
        for filter_id in (FILTER_NONE, FILTER_DELTA, FILTER_COLUMNS):
            for backend in (BACKEND_BROTLI, BACKEND_LZMA):
                blob = filtered_blob(data, filter_id, backend)
                if blob is not None and len(blob) < len(best):
                    best, tag = blob, f"{FILTER_NAMES[filter_id]}+{BACKEND_NAMES[backend]}"
    return best, tag


DECODE_CHUNK = 1024      # the brotli binding has no max-length argument


def brotli_bounded(payload: bytes, limit: int) -> bytes:
    """Brotli-decode `payload`, refusing to produce more than `limit` bytes.

    `brotli.decompress` takes no max-length argument, so the body goes in
    through a streaming decoder in small chunks and the output is checked after
    each one.  A forged bomb therefore stops within one chunk of the declared
    length instead of filling memory, which is what `inflate_bounded` gives the
    deflate path.
    """
    if _brotli is None:
        raise ValueError("brotli container: install the brotli module to decode it")
    dec = _brotli.Decompressor()
    out = bytearray()
    try:
        for i in range(0, len(payload), DECODE_CHUNK):
            out += dec.process(payload[i:i + DECODE_CHUNK])
            if len(out) > limit:
                raise ValueError(
                    f"brotli payload expands past the declared {limit} bytes")
    except _brotli.error as exc:
        raise ValueError(f"damaged brotli payload: {exc}") from exc
    if not dec.is_finished:
        raise ValueError("truncated brotli payload")
    return bytes(out)


def lzma_bounded(payload: bytes, limit: int) -> bytes:
    """LZMA-decode `payload`, refusing to produce more than `limit` bytes."""
    dec = lzma.LZMADecompressor()
    try:
        out = dec.decompress(payload, limit + 1)
    except lzma.LZMAError as exc:
        raise ValueError(f"damaged lzma payload: {exc}") from exc
    if len(out) > limit or not dec.eof:
        raise ValueError(f"lzma payload expands past the declared {limit} bytes")
    return out


def brotli_decode(payload: bytes, n: int) -> bytes:
    """The mode 5 payload, checked against the declared length."""
    out = brotli_bounded(payload, n)
    if len(out) != n:
        raise ValueError(f"decoded {len(out)} bytes, expected {n}")
    return out


MAX_DECLARED = 1 << 30      # largest length a container header may declare (1 GiB)


def inflate_bounded(payload: bytes, limit: int) -> bytes:
    """zlib-decode `payload`, refusing to produce more than `limit` bytes.

    A tiny deflate body can expand a thousandfold; the declared length in the
    header is the bound, so a forged body fails here instead of filling memory.
    """
    d = zlib.decompressobj()
    try:
        out = d.decompress(payload, limit + 1)
    except zlib.error as exc:
        raise ValueError(f"damaged deflate payload: {exc}") from exc
    if len(out) > limit or d.unconsumed_tail:
        raise ValueError(f"deflate payload expands past the declared {limit} bytes")
    return out


def decompress(blob: bytes) -> bytes:
    if blob[:1] == bytes([STORED_TAG]):
        return blob[1:]
    if len(blob) < HEADER.size:
        raise ValueError("truncated container")
    magic, mode, axis, dx, dy, dz, n, gx, gy = HEADER.unpack_from(blob, 0)
    if magic != MAGIC:
        raise ValueError("not a MOC5 container")
    if n > MAX_DECLARED:
        raise ValueError(f"container declares {n} bytes, over the {MAX_DECLARED} limit")
    if mode == BROTLI_MODE:
        return brotli_decode(blob[HEADER.size:], n)
    if mode == FILTER_MODE:
        return filtered_decode(blob)
    if mode in (3, 4, 6):              # the ROLZ and table containers live in moc5_rc
        from moc5_rc import decompress_lz
        return decompress_lz(blob)
    skip = -(-n // BLOCK) if (mode == 1 and axis == 5) else 0
    choices = blob[HEADER.size : HEADER.size + skip]
    payload = inflate_bounded(blob[HEADER.size + skip :], n)
    if n == 0:
        return b""
    if len(payload) != n:
        raise ValueError(f"payload length {len(payload)} != declared {n}")
    if not gx or not gy:
        gx, gy, _ = grid_shape(n)
    if mode == 0:
        order = scan_order(n, (dx, dy, dz), (gx, gy, -(-n // (gx * gy))))
        out = bytearray(n)
        for pos, i in enumerate(order):
            out[i] = payload[pos]
        return bytes(out)
    if mode == 2:
        return payload
    if mode == 1:
        if axis == 5:
            return adaptive_decode(payload, choices, gx, gy)
        if axis == 4:
            return med_decode(payload, gx, gy)
        return delta_decode(payload, axis, gx, gy)
    raise ValueError(f"unknown mode byte {mode}")


# --------------------------------------------------------------------------
# 360 search over directions AND geometry
# --------------------------------------------------------------------------
def candidate_directions(step: int = 30) -> list[tuple[float, float]]:
    out = []
    for el in range(-90, 91, step):
        azimuths = [0] if abs(el) == 90 else range(0, 360, step)
        for az in azimuths:
            out.append((float(az), float(el)))
    return out


def search(data: bytes, step: int = 30, level: int = 9, modes=("perm", "delta")):
    baseline = len(zlib.compress(data, level))
    trials = []
    n = len(data)
    unique_dirs = 0
    if "perm" in modes:
        seen = set()
        for az, el in candidate_directions(step):
            d = direction(az, el)
            if d in seen:
                continue
            seen.add(d)
            blob = compress(data, "perm", az=az, el=el, level=level, fallback=False)
            trials.append({"mode": "perm", "az": az, "el": el, "vec": d,
                           "size": len(blob), "blob": blob, "shape": ""})
        unique_dirs = len(seen)
    if "delta" in modes:
        for gx, gy in candidate_shapes(n):
            for axis in (0, 1, 2, 3, 4, 5):
                blob = compress(data, "delta", axis=axis, nx=gx, ny=gy,
                                level=level, fallback=False)
                trials.append({"mode": "delta", "axis": AXES[axis], "axis_id": axis,
                               "nx": gx, "ny": gy, "size": len(blob), "blob": blob,
                               "shape": f"{gx}x{gy}"})
    trials.sort(key=lambda t: t["size"])
    win = trials[0]
    if win["mode"] == "perm":
        delivered = compress(data, "perm", az=win["az"], el=win["el"], level=level)
    else:
        delivered = compress(data, "delta", axis=win["axis_id"], nx=win["nx"],
                             ny=win["ny"], level=level)
    best = dict(win, blob=delivered, size=len(delivered))
    return {
        "baseline": baseline,
        "best": best,
        "transform_best": win,
        "fallback_used": best["size"] < win["size"],
        "trials": trials,
        "unique_directions": unique_dirs,
        "gain": baseline - best["size"],
        "gain_pct": 100.0 * (baseline - best["size"]) / baseline if baseline else 0.0,
    }


# --------------------------------------------------------------------------
# corpus + benchmark
# --------------------------------------------------------------------------
def build_corpus(outdir: str) -> list[str]:
    os.makedirs(outdir, exist_ok=True)
    paths = []

    chunks, size = [], 0
    for root in (os.path.join(sys.base_prefix, "lib", "python" + sys.version[:3]),
                 os.path.join(sys.base_prefix, "lib")):
        if not os.path.isdir(root):
            continue
        for dirpath, _, files in os.walk(root):
            for name in sorted(files):
                if not name.endswith(".py"):
                    continue
                try:
                    with open(os.path.join(dirpath, name), "rb") as fh:
                        blob = fh.read()
                except OSError:
                    continue
                chunks.append(blob)
                size += len(blob)
                if size > 160_000:
                    break
            if size > 160_000:
                break
        if chunks:
            break
    text = b"\n".join(chunks)[:262144] or (b"moc volumetric scan engine. " * 10_000)[:262144]
    p = os.path.join(outdir, "text.bin")
    open(p, "wb").write(text)
    paths.append(p)

    rows = ["id,name,city,amount,ts"]
    for i in range(4000):
        rows.append(f"{i},user{i:05d},city{i % 37},{i * 3 % 997}.{i % 100:02d},1700{i:06d}")
    p = os.path.join(outdir, "table.csv")
    open(p, "wb").write("\n".join(rows).encode())
    paths.append(p)

    # photo-like 8-bit raster: smooth gradients + shapes + sensor noise
    w, h = 512, 512
    raster = bytearray(w * h)
    seed = 12345
    for y in range(h):
        for x in range(w):
            seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
            v = (x * 255 // w + y * 255 // h) // 2
            if (x - 200) ** 2 + (y - 300) ** 2 < 90 ** 2:
                v = 220
            if 320 < x < 460 and 80 < y < 220:
                v = 40
            raster[y * w + x] = max(0, min(255, v + ((seed >> 16) % 7) - 3))
    p = os.path.join(outdir, "raster.bin")
    open(p, "wb").write(bytes(raster))
    paths.append(p)

    # genuinely 3D scalar field: 64^3 smooth interference volume
    side = 64
    vol = bytearray(side ** 3)
    for z in range(side):
        for y in range(side):
            for x in range(side):
                v = (math.sin(x / 9.0) + math.cos(y / 11.0) + math.sin(z / 7.0) + 3) / 6 * 255
                vol[(z * side + y) * side + x] = int(max(0, min(255, v)))
    p = os.path.join(outdir, "volume3d.bin")
    open(p, "wb").write(bytes(vol))
    paths.append(p)

    # incompressible stand-in, drawn from a fixed seed so the corpus is identical
    # on every run (os.urandom here made noise.bin differ bench to bench, which
    # flipped the tie-broken axis/shape reported for it)
    p = os.path.join(outdir, "noise.bin")
    open(p, "wb").write(random.Random(NOISE_SEED).randbytes(200_000))
    paths.append(p)

    return paths


def bench(files: list[str], step: int = 30, level: int = 9) -> None:
    print(f"level={level}  sweep step={step}deg  (sizes include the 24 byte header)")
    print()
    head = (f"{'file':<14}{'bytes':>9}{'zlib':>8}{'sweep':>8}{'dir':>10}"
            f"{'predict':>9}{'axis':>7}{'shape':>10}{'shipped':>9}{'gain':>8}")
    print(head)
    print("-" * len(head))
    tot = {"raw": 0, "zlib": 0, "best": 0}
    for path in files:
        data = open(path, "rb").read()
        t0 = time.time()
        res = search(data, step=step, level=level)
        dt = time.time() - t0
        perm = [t for t in res["trials"] if t["mode"] == "perm"]
        delta = [t for t in res["trials"] if t["mode"] == "delta"]
        bp = min(perm, key=lambda t: t["size"]) if perm else None
        bd = min(delta, key=lambda t: t["size"]) if delta else None
        best = res["best"]
        ok = decompress(best["blob"]) == data
        tot["raw"] += len(data)
        tot["zlib"] += res["baseline"]
        tot["best"] += best["size"]
        dir_txt = f"{bp['az']:.0f}/{bp['el']:.0f}" if bp else ""
        axis_txt = bd["axis"] if bd else "-"
        shape_txt = bd["shape"] if bd else ""
        print(
            f"{os.path.basename(path):<14}{len(data):>9}{res['baseline']:>8}"
            f"{(bp['size'] if bp else 0):>8}{dir_txt:>10}"
            f"{(bd['size'] if bd else 0):>9}{axis_txt:>7}{shape_txt:>10}"
            f"{best['size']:>9}{res['gain']:>8}"
            f"  roundtrip={'ok' if ok else 'FAIL'}"
            f"{'+fallback' if res['fallback_used'] else ''} {dt:.1f}s"
        )
        better = sum(1 for t in perm if t["size"] < res["baseline"])
        worst = max(t["size"] for t in perm) if perm else 0
        print(
            f"{'':<14}sweeps beating original order: {better}/{len(perm)}"
            f"  worst sweep +{worst - res['baseline']}"
            f"  shapes tested: {len(set(t['shape'] for t in delta))}"
        )
        if not ok:
            raise SystemExit(f"ROUND TRIP FAILED for {path}")
    print("-" * len(head))
    print(f"{'TOTAL':<14}{tot['raw']:>9}{tot['zlib']:>8}{'':>8}{'':>10}"
          f"{'':>9}{'':>7}{'':>10}{tot['best']:>8}{tot['zlib'] - tot['best']:>8}")


def verify() -> None:
    samples = [b"", b"a", b"ab" * 997, bytes(range(256)) * 40, os.urandom(5000),
               b"The quick brown fox. " * 3000, bytes(3000)]
    for data in samples:
        for az, el in [(0, 0), (37, 21), (180, -90), (300, 45)]:
            if decompress(compress(data, "perm", az=az, el=el)) != data:
                raise SystemExit(f"perm round trip failed: n={len(data)} az={az} el={el}")
        for axis in range(6):
            for gx, gy in candidate_shapes(len(data)) or [(1, 1)]:
                if decompress(compress(data, "delta", axis=axis, nx=gx, ny=gy)) != data:
                    raise SystemExit(
                        f"delta round trip failed: n={len(data)} axis={axis} shape={gx}x{gy}")
    print("round trip OK: perm 4 directions, delta 6 axes x every candidate shape")
    for n in (1, 7, 63, 64, 65, 262143, 262144, 262145):
        nx, ny, nz = grid_shape(n)
        print(f"n={n:<8} cube={nx}x{ny}x{nz}  cells={nx * ny * nz}  waste={nx * ny * nz - n}")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="MOC 5.0 3D volumetric compression engine")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("verify")

    b = sub.add_parser("bench")
    b.add_argument("--step", type=int, default=30)
    b.add_argument("--level", type=int, default=9)
    b.add_argument("--corpus", default="corpus")
    b.add_argument("files", nargs="*")

    c = sub.add_parser("compress")
    c.add_argument("src")
    c.add_argument("dst")
    c.add_argument("--mode", default="delta", choices=["perm", "delta"])
    c.add_argument("--axis", type=int, default=5)
    c.add_argument("--az", type=float, default=0.0)
    c.add_argument("--el", type=float, default=0.0)
    c.add_argument("--nx", type=int, default=None)
    c.add_argument("--ny", type=int, default=None)
    c.add_argument("--level", type=int, default=9)

    d = sub.add_parser("decompress")
    d.add_argument("src")
    d.add_argument("dst")

    args = ap.parse_args(argv)
    if args.cmd == "verify":
        verify()
    elif args.cmd == "bench":
        bench(args.files or build_corpus(args.corpus), args.step, args.level)
    elif args.cmd == "compress":
        data = open(args.src, "rb").read()
        blob = compress(data, args.mode, args.axis, args.az, args.el,
                        args.nx, args.ny, args.level)
        open(args.dst, "wb").write(blob)
        tag = {BROTLI_MODE: "brotli", 2: "deflate"}.get(
            HEADER.unpack_from(blob, 0)[1], "volumetric")
        print(f"{len(data)} -> {len(blob)} bytes "
              f"({100 * (1 - len(blob) / max(1, len(data))):.1f}% smaller) [{tag}]")
    elif args.cmd == "decompress":
        blob = open(args.src, "rb").read()
        out = decompress(blob)
        open(args.dst, "wb").write(out)
        print(f"{len(blob)} -> {len(out)} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
