#!/usr/bin/env python3
"""
MOC 5.0 -- 3D volumetric predictors (lossless, round-trip verified).

A byte stream is laid out as a volume V(x, y, z) with an explicit shape
(nx, ny, nz) that is stored in the container, then each byte is predicted from
its causal neighbours and only the residual is coded.  The residual stream goes
to moc5_rc's range coder (mode 3), its ROLZ layer (mode 4), the table transform
(mode 6) or the 1-D delta (mode 8).

Predictors
  x / y / z   single-axis DPCM (z steps by nx * ny: the true 3-D neighbour)
  avg         mean of the three causal neighbours
  med         LOCO-I median predictor on the x/y plane
  adapt       every 1 KiB block picks its own axis (pattern fusion)

The module holds MOC's own transforms and nothing else.  It imports no outside
compressor and no byte it returns comes from one.

Container (24 bytes, little endian):
    magic "MOC5"  4 | mode 1 | axis 1 | dx,dy,dz int16 6 | n uint32 4
    nx uint32 4 | ny uint32 4        (nz = ceil(n / (nx*ny)))
"""

from __future__ import annotations

import math
import struct

MAGIC = b"MOC5"
HEADER = struct.Struct("<4sBBhhhIII")
AXES = {0: "x", 1: "y", 2: "z", 3: "avg", 4: "med", 5: "adapt"}
BLOCK = 1024
ADAPT_RAW = 3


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


# --------------------------------------------------------------------------
# single-axis DPCM
# --------------------------------------------------------------------------
def delta_encode(data: bytes, axis: int, nx: int, ny: int) -> bytes:
    """DPCM along one axis.  Same bytes as a per-index loop, less work per byte.

    Axes 0-2 subtract one neighbour, so the differences are one pass of `zip`
    over two slices (C-level iteration, no indexing and no `%`), and the
    positions that must stay raw are put back with a slice assignment, which is
    also C-level.  Axis 3 averages up to three neighbours, so it keeps a loop
    but carries x, y and z as counters instead of dividing by nx and nx * ny for
    every byte.  The values written are identical on every input: rank_predictors
    feeds these sizes into a sort, and a different byte anywhere would reorder
    the geometries and change what ships.
    """
    n = len(data)
    if axis == 0:
        out = bytearray(data)
        out[1:] = bytes((a - b) & 255 for a, b in zip(data[1:], data))
        out[0::nx] = data[0::nx]
        return bytes(out)
    if axis == 1:
        if nx >= n:
            return bytes(data)
        out = bytearray(data)
        out[nx:] = bytes((a - b) & 255 for a, b in zip(data[nx:], data))
        for row in range(0, -(-n // nx), ny):
            j = row * nx
            out[j:j + nx] = data[j:j + nx]
        return bytes(out)
    if axis == 2:
        step = nx * ny
        if step >= n:
            return bytes(data)
        out = bytearray(data)
        out[step:] = bytes((a - b) & 255 for a, b in zip(data[step:], data))
        return bytes(out)
    if axis == 3:
        xy = nx * ny
        out = bytearray(n)
        x = y = z = 0
        for i in range(n):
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
            x += 1
            if x == nx:
                x = 0
                y += 1
                if y == ny:
                    y = 0
                    z += 1
        return bytes(out)
    raise ValueError(f"unknown axis {axis}")


def delta_decode(data: bytes, axis: int, nx: int, ny: int) -> bytes:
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


def med_encode(data: bytes, nx: int, ny: int) -> bytes:
    """Median predictor with the predictor inlined and x, y carried as counters.

    `_med_predict` is still the definition; this writes the same value for the
    edges it can meet here (left, top, corner).  It exists because the ranking
    in `moc5_rc.rank_predictors` runs this over the whole file for every
    candidate shape, where a call and two divisions per byte is the cost.
    """
    n = len(data)
    out = bytearray(n)
    x = y = 0
    for i in range(n):
        v = data[i]
        if not x:
            p = data[i - nx] if y else 0
        elif not y:
            p = data[i - 1]
        else:
            a = data[i - 1]
            b = data[i - nx]
            c = data[i - nx - 1]
            hi = a if a > b else b
            lo = b if a > b else a
            if c >= hi:
                p = lo
            elif c <= lo:
                p = hi
            else:
                p = a + b - c
        out[i] = (v - p) & 255
        x += 1
        if x == nx:
            x = 0
            y += 1
            if y == ny:
                y = 0
    return bytes(out)


def med_decode(data: bytes, nx: int, ny: int) -> bytes:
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


def adaptive_encode(data: bytes, nx: int, ny: int):
    """Pick one axis per block, then write that block's residual.

    The four candidate axes used to be scored in four separate passes over each
    block and the winner wrote a fifth, so every byte was compared five times
    through `_block_pred` and two divisions.  Scoring now happens in one pass
    that carries all four costs, and the write is a second pass on the chosen
    axis only; x and y are counters, not `%` and `//` of i.  Same choices, same
    residual, same bytes: the axis is still the first of (0, 1, 2, raw) with the
    lowest cost, compared with `<` in that order.
    """
    n = len(data)
    nblocks = -(-n // BLOCK)
    choices = bytearray(nblocks)
    resid = bytearray(n)
    step = nx * ny
    x = y = 0
    for b in range(nblocks):
        start = b * BLOCK
        end = min(n, start + BLOCK)
        sx, sy = x, y              # where this block starts; x and y walk to its end
        c0 = c1 = c2 = craw = 0
        for i in range(start, end):
            v = data[i]
            d = (v - (data[i - 1] if x else 0)) & 255
            c0 += d if d < 128 else 256 - d
            d = (v - (data[i - nx] if y else 0)) & 255
            c1 += d if d < 128 else 256 - d
            d = (v - (data[i - step] if i >= step else 0)) & 255
            c2 += d if d < 128 else 256 - d
            craw += v if v < 128 else 256 - v
            x += 1
            if x == nx:
                x = 0
                y += 1
                if y == ny:
                    y = 0
        best_axis = 0
        best_cost = c0
        if c1 < best_cost:
            best_cost, best_axis = c1, 1
        if c2 < best_cost:
            best_cost, best_axis = c2, 2
        if craw < best_cost:
            best_cost, best_axis = craw, ADAPT_RAW
        choices[b] = best_axis
        if best_axis == ADAPT_RAW:     # x and y already point past the block
            resid[start:end] = data[start:end]
            continue
        xx, yy = sx, sy
        if best_axis == 0:
            for i in range(start, end):
                resid[i] = (data[i] - (data[i - 1] if xx else 0)) & 255
                xx += 1
                if xx == nx:
                    xx = 0
                    yy += 1
                    if yy == ny:
                        yy = 0
        elif best_axis == 1:
            for i in range(start, end):
                resid[i] = (data[i] - (data[i - nx] if yy else 0)) & 255
                xx += 1
                if xx == nx:
                    xx = 0
                    yy += 1
                    if yy == ny:
                        yy = 0
        else:
            for i in range(start, end):
                resid[i] = (data[i] - (data[i - step] if i >= step else 0)) & 255
                xx += 1
                if xx == nx:
                    xx = 0
                    yy += 1
                    if yy == ny:
                        yy = 0
        x, y = xx, yy
    return bytes(choices), bytes(resid)


def adaptive_decode(resid: bytes, choices: bytes, nx: int, ny: int) -> bytes:
    n = len(resid)
    out = bytearray(n)
    for b, axis in enumerate(choices):
        start = b * BLOCK
        end = min(n, start + BLOCK)
        for i in range(start, end):
            out[i] = (resid[i] + _block_pred(out, i, axis, nx, ny)) & 255
    return bytes(out)


PICK_SEARCH = "search"
PICK_STORED = "stored"


STORED_TAG = 0xFF           # a MOC5 container starts with b"MOC5", never 0xFF


def stored_blob(data: bytes) -> bytes:
    """The raw bytes behind one tag byte: the floor for incompressible input."""
    return bytes([STORED_TAG]) + data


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


MAX_DECLARED = 1 << 30      # largest length a container header may declare (1 GiB)


def decompress(blob: bytes) -> bytes:
    """Rebuild a MOC5 container, or refuse it.

    This build reads the four containers MOC writes -- the range coder (3), the
    ROLZ layer (4), the table transform (6) and the 1-D delta (8) -- plus the
    stored form.  Any other mode byte is refused by name, never guessed at.
    """
    if blob[:1] == bytes([STORED_TAG]):
        return blob[1:]
    if len(blob) < HEADER.size:
        raise ValueError("truncated container")
    magic, mode, _axis, _dx, _dy, _dz, n, _gx, _gy = HEADER.unpack_from(blob, 0)
    if magic != MAGIC:
        raise ValueError("not a MOC5 container")
    if n > MAX_DECLARED:
        raise ValueError(f"container declares {n} bytes, over the {MAX_DECLARED} limit")
    if mode not in (3, 4, 6, 8):
        raise ValueError(f"mode {mode} is not a container this build reads")
    from moc5_rc import decompress_lz
    return decompress_lz(blob)


