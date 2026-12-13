#!/usr/bin/env python3
"""
MOC 5.0 -- adaptive-context entropy coder for the residual stream.

The volumetric predictor turns a byte stream into residuals; deflate then codes
those residuals as generic bytes.  This module replaces deflate with a binary
range coder driven by two model layers.

Coder
    LZMA-style carryless binary range coder: 32-bit range, 11-bit
    probabilities, adaptive shift 5.  No tables are transmitted -- every counter
    starts at p = 1/2 and adapts, so model cost is zero for small blocks.

Layer 1 -- local activity (always on)
    residual byte -> signed s in [-128, 127], magnitude m = |s|

    ctx = min(15, |left residual| + |up residual|)

    symbol: zero flag -> unary length of m -> mantissa bits -> sign
            (256 adaptive counters)

Layer 3 -- ROLZ match tokens (moc5_rc.py, container mode 4)
    A hash of the previous N residuals indexes a set of K recent candidates (the
    "reduced offset" set).  At each position the encoder takes the longest match
    among them and emits one adaptive flag, then the match length (bit-length +
    mantissa) and the candidate index (log2 K bits).  Positions inside a match
    are skipped and literals still go through layer 1.  N and K are written into
    the header, so the decoder rebuilds the identical match table.

Literal model (mode 4, optional)
    Three byte contexts -- the previous byte exactly, plus two hashed contexts
    of length LIT_ORD_A and LIT_ORD_B -- each carry a probability for every node
    of the byte's binary tree.  They are averaged with weights equal to how
    often that exact (context, node) pair has been visited, which gives the
    backoff PPM gets from escape symbols without coding any escapes.  Selected
    per file against the residual magnitude model.

Parameter refinement (after the grid, always on)
    The grid fixes min_match at 3 or 6 and carries only two candidate counts, so
    the encoder then tries the min_match values (2, 4, 5, 7, 8) and the order
    neighbours (-1, +1) that the winning candidate did not have.  Each round is
    screened on the first 64 KiB of the residual, only the winner of that prefix
    is full-encoded, and it is kept only if the full stream is smaller.  Two
    rounds at most, and a containing grid starts from the smaller grid's refined
    container.  The header records the winner, so the decoder is unchanged.
    Part 31 of the report has the measurement.

Layer 2 -- order-N context prediction (default N = 8)
    A 20-bit hash of the previous N residuals indexes a table holding the byte
    that followed that context last time.  Only when the table already has an
    entry does the coder volunteer a guess: one adaptive flag says "guess
    right", and on a miss the difference from the guess is coded by layer 1.
    Long contexts keep quiet in noisy regions (no entry, no cost) and fire
    reliably on repetitive data, which is what supplies the long-range matching
    a local context model cannot.

Container (same 24-byte header as the deflate engine, mode 3):
    magic "MOC5" | mode 3 | predictor axis | order-4 flag | 0,0 | n | nx | ny
    [block axis choices if predictor axis == 5]
    range-coded residual stream

Usage
    python3 moc5_rc.py selfcheck
    python3 moc5_rc.py bench [--corpus corpus] [--top 2]
    python3 moc5_rc.py compress in.bin out.moc5r [--grid default|size] [--top N]
    python3 moc5_rc.py decompress out.moc5r back.bin
"""

from __future__ import annotations

import argparse
import lzma
import math
import os
import sys
import time
import zlib
from array import array

from moc5_volume import (
    AXES,
    BLOCK,
    BROTLI_MODE,
    BROTLI_QUALITY,
    HEADER,
    MAGIC,
    adaptive_decode,
    adaptive_encode,
    brotli_blob,
    brotli_decode,
    candidate_shapes,
    compress as deflate_pipeline,
    delta_decode,
    delta_encode,
    delta1_decode,
    delta1_encode,
    grid_shape,
    inflate_bounded,
    MAX_DECLARED,
    med_decode,
    med_encode,
    pick_container,
    PICK_BROTLI,
    PICK_SEARCH,
    PICK_STORED,
    STORED_TAG,
    shape_from,
    stored_blob,
)

NCTX = 16
TOP = 1 << 24
MASK32 = 0xFFFFFFFF

# Container mode 5 (a bare Brotli payload, Part 42) lives in moc5_volume.py with
# pick_container, the comparison chooser.  Since Part 71 it is benchmark-only:
# the production encoder is moc_only below, and nothing it ships can come from
# deflate, Brotli or LZMA.  Quality 11 is Brotli's smallest setting and its
# slowest: about 0.7 MB/s on this host.
AXIS_NONE = 255          # container value for "no prediction, code raw bytes"

# The range coder's geometry choices for one production block, cheap first:
# raw bytes and the median predictor.  Measured on the corpus (Part 71): raw
# wins on text, table and voxels, the median predictor on volume and raster, so
# both are tried and the smaller one ships.
PROD_RC_AXES = (AXIS_NONE, 4)

HASH_BITS = 20
HASH_SIZE = 1 << HASH_BITS
HASH_MUL = 0x9E3779B97F4A7C15
MASK64 = (1 << 64) - 1
ORDER_DEFAULT = 8        # context length in bytes for the prediction layer (0 = off)
ORDERS_TRIED = (0, 4, 8)  # the encoder tries these and records the winner in the header

# ROLZ layer
LZ_ORDER_DEFAULT = 4      # match-context length in bytes
LZ_ORDER_MAX = 8          # decompress_lz refuses anything longer
LZ_SLOTS = 4              # candidate matches kept per context (the "reduced offset" set)
LZ_SLOT_BITS = 2          # log2(LZ_SLOTS): index field width in the token
LZ_HASH_BITS = 18
LZ_HASH_SIZE = 1 << LZ_HASH_BITS
MIN_MATCH = 3
MAX_LEN = 65535
LAZY_MAX = 32          # above this a match is long enough not to look ahead
LAZY_FULL_MAX = 4 << 20  # under this both parse modes are encoded and compared
# (context length, index bits, literal model) combinations the encoder tries;
# the winner is recorded in the header.  Literal model 0 = residual magnitude
# model, 1 = order-N byte context model (see LiteralModel), 2 = mixed contexts
# + APM (see LiteralModel2).
#
# LZ_COMBOS is the default grid, and since Part 32 it does not carry literal
# model 2.  Mode 3 beat mode 2 at the same combo on every file it was ever
# measured on (text -4.4 %, table.csv -25.5 %, volume3d -3.9 %, raster -0.6 %),
# so those candidates cost pure search time: they were 6 of the 16 encodes the
# grid runs and never won.  Dropping them leaves every shipped size identical on
# the corpus and both holdouts (Part 32, results/opt_results.txt) and cuts the
# search by 49-70 %: text 45.4 -> 19.3 s, raster 154.2 -> 46.9 s.
#
# That is a demotion, not a deletion: LZ_COMBOS_FULL is the original eight with
# mode 2 in it, and `--grid full` runs it.  It is opt-in for the same reason
# `--grid size` is -- seven files are evidence, not proof, and the mode-2 prefix
# measured 1.6-8 % worse than mode 3 on text, table.csv and raster, so the
# candidate loses its own 64 KiB screen as well as the full comparison.  Anyone
# with a file that disagrees can measure it in one flag.
#
# `_refine` then searches min_match values and order neighbours that the grid
# does not carry, which is where most of the current CSV win comes from (report,
# Part 31): table.csv 20 654 -> 17 087 with the default grid, no extra slots.
#
# LZ_COMBOS_SIZE adds order 8.  Since Part 31 it buys 1 188 bytes on volume3d
# (10 513 -> 9 325, -11.3 %) and nothing else: the default grid plus refinement
# already reproduces its table.csv result, so it stays opt-in -- pass
# combos=LZ_COMBOS_SIZE, or run `lzbench --grid size`, and pay +39 % of candidate
# encoding for the one file (report, Parts 17-18, 30, 31).
#
# Mode 3 is what the shipped grid selects on text, table.csv and raster; mode 0
# still wins on volume3d there, because that file's residual is nearly all
# matches.  Both grids carry both models, and the winner is recorded per file.
LZ_COMBOS_FULL = ((3, 2, 0, 3), (8, 4, 0, 3), (3, 2, 1, 3), (3, 2, 1, 6),
                  (3, 2, 2, 3), (3, 2, 2, 6), (3, 2, 3, 3), (3, 2, 3, 6),
                  (3, 2, 4, 3), (3, 2, 4, 6))
LZ_COMBOS = tuple(c for c in LZ_COMBOS_FULL if c[2] != 2)
LZ_COMBOS_SIZE = LZ_COMBOS_FULL + ((8, 4, 2, 3), (8, 4, 2, 6), (8, 4, 3, 3),
                                   (8, 4, 3, 6), (8, 4, 4, 3), (8, 4, 4, 6))

# order-N literal model
LIT_BITS = 20
LIT_SIZE = 1 << LIT_BITS
LIT_MASK = LIT_SIZE - 1
LIT_MAXCOUNT = 24
LIT_ORD_A = 2             # bytes of history behind the first hashed model
LIT_ORD_B = 4             # ... and the second (longer) one
LIT_HMASK_A = (1 << (8 * LIT_ORD_A)) - 1
LIT_HMASK_B = (1 << (8 * LIT_ORD_B)) - 1
LIT_SHIFT = 64 - LIT_BITS  # take index bits from the TOP of the product:
# multiplication leaves low bits untouched, so a low-bit index makes every
# context length above ~3 bytes hash to the same slot.


# --------------------------------------------------------------------------
# binary range coder
# --------------------------------------------------------------------------
class RangeEncoder:
    """Carryless range encoder (LZMA SDK layout)."""

    __slots__ = ("low", "range", "cache", "cache_size", "out")

    def __init__(self):
        self.low = 0
        self.range = MASK32
        self.cache = 0
        self.cache_size = 1
        self.out = bytearray()

    def _shift_low(self):
        if self.low < 0xFF000000 or self.low > MASK32:
            carry = self.low >> 32
            temp = self.cache
            while True:
                self.out.append((temp + carry) & 0xFF)
                temp = 0xFF
                self.cache_size -= 1
                if self.cache_size == 0:
                    break
            self.cache = (self.low >> 24) & 0xFF
        self.cache_size += 1
        self.low = (self.low << 8) & MASK32

    def bit(self, probs, idx, bit):
        p = probs[idx]
        bound = (self.range >> 11) * p
        if bit:
            self.low += bound
            self.range -= bound
            probs[idx] = p - (p >> 5)
        else:
            self.range = bound
            probs[idx] = p + ((2048 - p) >> 5)
        while self.range < TOP:
            self.range = (self.range << 8) & MASK32
            self._shift_low()

    def bit_p(self, p, bit):
        """Code a bit against an externally supplied probability."""
        bound = (self.range >> 11) * p
        if bit:
            self.low += bound
            self.range -= bound
        else:
            self.range = bound
        while self.range < TOP:
            self.range = (self.range << 8) & MASK32
            self._shift_low()

    def finish(self) -> bytes:
        for _ in range(5):
            self._shift_low()
        return bytes(self.out)


class RangeDecoder:
    __slots__ = ("data", "pos", "range", "code")

    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0
        self.range = MASK32
        self.code = 0
        for _ in range(5):
            self.code = ((self.code << 8) | self._next()) & MASK32

    def _next(self) -> int:
        if self.pos < len(self.data):
            b = self.data[self.pos]
            self.pos += 1
            return b
        return 0

    def bit(self, probs, idx) -> int:
        p = probs[idx]
        bound = (self.range >> 11) * p
        if self.code < bound:
            self.range = bound
            probs[idx] = p + ((2048 - p) >> 5)
            bit = 0
        else:
            self.code -= bound
            self.range -= bound
            probs[idx] = p - (p >> 5)
            bit = 1
        while self.range < TOP:
            self.range = (self.range << 8) & MASK32
            self.code = ((self.code << 8) | self._next()) & MASK32
        return bit

    def bit_p(self, p) -> int:
        """Decode a bit against an externally supplied probability."""
        bound = (self.range >> 11) * p
        if self.code < bound:
            self.range = bound
            bit = 0
        else:
            self.code -= bound
            self.range -= bound
            bit = 1
        while self.range < TOP:
            self.range = (self.range << 8) & MASK32
            self.code = ((self.code << 8) | self._next()) & MASK32
        return bit


# --------------------------------------------------------------------------
# adaptive model
# --------------------------------------------------------------------------
class ResidualModel:
    __slots__ = ("zero", "length", "mant", "sign", "flag")

    def __init__(self):
        self.zero = [1024] * NCTX
        self.length = [1024] * (NCTX * 8)
        self.mant = [1024] * (NCTX * 7)
        self.sign = [1024] * NCTX
        self.flag = [1024] * (NCTX * 2)


def _mag(byte: int) -> int:
    return byte if byte < 128 else 256 - byte


def context_of(resid, i: int, nx: int, ny: int) -> int:
    """Local residual activity, from data both sides already know."""
    if i % nx:
        lm = _mag(resid[i - 1])
    else:
        lm = 0
    if (i // nx) % ny:
        um = _mag(resid[i - nx])
    else:
        um = 0
    s = lm + um
    return s if s < NCTX - 1 else NCTX - 1


def _encode_symbol(model, eb, ctx, byte):
    s = byte if byte < 128 else byte - 256
    m = -s if s < 0 else s
    if m == 0:
        eb(model.zero, ctx, 0)
        return
    eb(model.zero, ctx, 1)
    k = m.bit_length() - 1
    lbase = ctx * 8
    for j in range(8):
        if j < k:
            eb(model.length, lbase + j, 1)
        else:
            eb(model.length, lbase + j, 0)
            break
    mbase = ctx * 7
    for j in range(k - 1, -1, -1):
        eb(model.mant, mbase + (k - 1 - j), (m >> j) & 1)
    eb(model.sign, ctx, 1 if s < 0 else 0)


def _decode_symbol(model, db, ctx):
    if db(model.zero, ctx) == 0:
        return 0
    k = 0
    lbase = ctx * 8
    for j in range(8):
        if db(model.length, lbase + j):
            k += 1
        else:
            break
    m = 1
    mbase = ctx * 7
    for j in range(k):
        m = (m << 1) | db(model.mant, mbase + j)
    return (256 - m) if db(model.sign, ctx) else m


# --------------------------------------------------------------------------
# residual stream codec
# --------------------------------------------------------------------------
def encode_residuals(resid: bytes, nx: int, ny: int,
                     order: int = ORDER_DEFAULT) -> bytes:
    enc = RangeEncoder()
    model = ResidualModel()
    eb = enc.bit
    table = [0] * HASH_SIZE if order else None
    hmask = (1 << (8 * order)) - 1 if order else 0
    hist = 0
    for i in range(len(resid)):
        b = resid[i]
        ctx = context_of(resid, i, nx, ny)
        idx = -1
        pred = 0
        if order and i >= order:
            idx = (((hist & hmask) * HASH_MUL) & MASK64) >> (64 - HASH_BITS)
            pred = table[idx]
        if pred:
            pb = pred - 1
            hit = b == pb
            eb(model.flag, ctx * 2 + 1, 1 if hit else 0)
            if not hit:
                _encode_symbol(model, eb, ctx, (b - pb) & 255)
        else:
            _encode_symbol(model, eb, ctx, b)
        if order and i >= order:
            table[idx] = b + 1
        hist = ((hist << 8) | b) & MASK64
    return enc.finish()


def decode_residuals(stream: bytes, n: int, nx: int, ny: int,
                     order: int = ORDER_DEFAULT) -> bytes:
    dec = RangeDecoder(stream)
    model = ResidualModel()
    db = dec.bit
    table = [0] * HASH_SIZE if order else None
    hmask = (1 << (8 * order)) - 1 if order else 0
    out = bytearray(n)
    hist = 0
    for i in range(n):
        ctx = context_of(out, i, nx, ny)
        idx = -1
        pred = 0
        if order and i >= order:
            idx = (((hist & hmask) * HASH_MUL) & MASK64) >> (64 - HASH_BITS)
            pred = table[idx]
        if pred:
            pb = pred - 1
            if db(model.flag, ctx * 2 + 1):
                b = pb
            else:
                b = (pb + _decode_symbol(model, db, ctx)) & 255
        else:
            b = _decode_symbol(model, db, ctx)
        out[i] = b
        if order and i >= order:
            table[idx] = b + 1
        hist = ((hist << 8) | b) & MASK64
    return bytes(out)


# --------------------------------------------------------------------------
# predictor dispatch
# --------------------------------------------------------------------------
def residualise(data: bytes, axis: int, nx: int, ny: int):
    if axis == AXIS_NONE:
        return b"", data
    if axis == 5:
        return adaptive_encode(data, nx, ny)
    if axis == 4:
        return b"", med_encode(data, nx, ny)
    return b"", delta_encode(data, axis, nx, ny)


def restore(resid: bytes, axis: int, nx: int, ny: int, choices: bytes = b"") -> bytes:
    if axis == AXIS_NONE:
        return resid
    if axis == 5:
        return adaptive_decode(resid, choices, nx, ny)
    if axis == 4:
        return med_decode(resid, nx, ny)
    return delta_decode(resid, axis, nx, ny)


# --------------------------------------------------------------------------
# container
# --------------------------------------------------------------------------
def compress_rc(data: bytes, axis: int = 4, nx: int | None = None,
                ny: int | None = None, level: int = 9, fallback: bool = True,
                order: int = ORDER_DEFAULT,
                orders: tuple[int, ...] | None = None) -> bytes:
    n = len(data)
    if axis == AXIS_NONE:
        gx, gy, _ = grid_shape(n)
        choices, resid = b"", data
    else:
        gx, gy, _ = shape_from(n, nx, ny) if nx else grid_shape(n)
        choices, resid = residualise(data, axis, gx, gy)
    best = None
    for od in (tuple(orders) if orders else (order,)):
        head = HEADER.pack(MAGIC, 3, axis, od, 0, 0, n, gx, gy)
        blob = head + choices + encode_residuals(resid, gx, gy, od)
        if best is None or len(blob) < len(best):
            best = blob
    if not fallback:
        return best
    plain = HEADER.pack(MAGIC, 2, 0, 0, 0, 0, n, 0, 0) + zlib.compress(data, level)
    return best if len(best) <= len(plain) else plain


def decompress_rc(blob: bytes) -> bytes:
    if len(blob) < HEADER.size:
        raise ValueError("truncated container")
    magic, mode, axis, order, _dy, _dz, n, gx, gy = HEADER.unpack_from(blob, 0)
    if magic != MAGIC:
        raise ValueError("not a MOC5 container")
    if mode == 2:
        return zlib.decompress(blob[HEADER.size:])
    if mode != 3:
        raise ValueError(f"not a range-coded container (mode {mode})")
    if n == 0:
        return b""
    skip = -(-n // BLOCK) if axis == 5 else 0
    choices = blob[HEADER.size:HEADER.size + skip]
    resid = decode_residuals(blob[HEADER.size + skip:], n, gx, gy, order)
    out = restore(resid, axis, gx, gy, choices)
    if len(out) != n:
        raise ValueError(f"decoded {len(out)} bytes, expected {n}")
    return out


# --------------------------------------------------------------------------
# ROLZ layer: match tokens with explicit length and candidate index
# --------------------------------------------------------------------------
class MatchModel:
    """Adaptive counters for the match flag, the length and the slot index."""

    __slots__ = ("flag", "len_unary", "len_bits", "idx")

    def __init__(self):
        self.flag = [1024] * 8                        # (prev match) x (local activity)
        self.len_unary = [1024] * (2 * 17)            # (prev match) x bit-length position
        self.len_bits = [1024] * (2 * 17 * 16)        # + mantissa position
        self.idx = [1024] * 32                        # (prev match) x up to 4 index bits


class LiteralModel:
    """Order-1 / order-5 / order-8 byte contexts, mixed by observed counts.

    Each node of the byte's binary tree carries three probability estimates.
    They are averaged with weights equal to how often that exact (context, node)
    pair has been visited, so a novel high-order context has no say and the
    order-1 estimate carries the decision.  That is the same backoff that PPM
    obtains from escape coding, without coding escape symbols.
    """

    __slots__ = ("pa", "ca", "pb", "cb", "p1", "c1")

    def __init__(self):
        self.pa = array("H", [1024]) * LIT_SIZE
        self.ca = array("B", [0]) * LIT_SIZE
        self.pb = array("H", [1024]) * LIT_SIZE
        self.cb = array("B", [0]) * LIT_SIZE
        self.p1 = array("H", [1024]) * (1 << 16)
        self.c1 = array("B", [0]) * (1 << 16)


def _lit_encode(lm, enc, hist: int, byte: int) -> None:
    pa, ca, pb, cb, p1, c1 = lm.pa, lm.ca, lm.pb, lm.cb, lm.p1, lm.c1
    prev = hist & 0xFF
    ka = hist & LIT_HMASK_A
    kb = hist & LIT_HMASK_B
    node = 1
    eb = enc.bit_p
    for i in range(7, -1, -1):
        bit = (byte >> i) & 1
        ia = (((ka << 9) + node) * 0x9E3779B97F4A7C15 & MASK64) >> LIT_SHIFT
        ib = (((kb << 9) + node) * 0xC2B2AE3D27D4EB4F & MASK64) >> LIT_SHIFT
        j1 = (prev << 8) | node
        wa = ca[ia]
        wb = cb[ib]
        w1 = c1[j1]
        den = wa + wb + w1
        if den:
            p = (pa[ia] * wa + pb[ib] * wb + p1[j1] * w1) // den
            if p < 32:
                p = 32
            elif p > 2016:
                p = 2016
        else:
            p = 1024
        eb(p, bit)
        v = pa[ia]
        pa[ia] = v + ((2048 - v) >> 5) if not bit else v - (v >> 5)
        if wa < LIT_MAXCOUNT:
            ca[ia] = wa + 1
        v = pb[ib]
        pb[ib] = v + ((2048 - v) >> 5) if not bit else v - (v >> 5)
        if wb < LIT_MAXCOUNT:
            cb[ib] = wb + 1
        v = p1[j1]
        p1[j1] = v + ((2048 - v) >> 5) if not bit else v - (v >> 5)
        if w1 < LIT_MAXCOUNT:
            c1[j1] = w1 + 1
        node = (node << 1) | bit


def _lit_decode(lm, dec, hist: int) -> int:
    pa, ca, pb, cb, p1, c1 = lm.pa, lm.ca, lm.pb, lm.cb, lm.p1, lm.c1
    prev = hist & 0xFF
    ka = hist & LIT_HMASK_A
    kb = hist & LIT_HMASK_B
    node = 1
    byte = 0
    db = dec.bit_p
    for _ in range(8):
        ia = (((ka << 9) + node) * 0x9E3779B97F4A7C15 & MASK64) >> LIT_SHIFT
        ib = (((kb << 9) + node) * 0xC2B2AE3D27D4EB4F & MASK64) >> LIT_SHIFT
        j1 = (prev << 8) | node
        wa = ca[ia]
        wb = cb[ib]
        w1 = c1[j1]
        den = wa + wb + w1
        if den:
            p = (pa[ia] * wa + pb[ib] * wb + p1[j1] * w1) // den
            if p < 32:
                p = 32
            elif p > 2016:
                p = 2016
        else:
            p = 1024
        bit = db(p)
        v = pa[ia]
        pa[ia] = v + ((2048 - v) >> 5) if not bit else v - (v >> 5)
        if wa < LIT_MAXCOUNT:
            ca[ia] = wa + 1
        v = pb[ib]
        pb[ib] = v + ((2048 - v) >> 5) if not bit else v - (v >> 5)
        if wb < LIT_MAXCOUNT:
            cb[ib] = wb + 1
        v = p1[j1]
        p1[j1] = v + ((2048 - v) >> 5) if not bit else v - (v >> 5)
        if w1 < LIT_MAXCOUNT:
            c1[j1] = w1 + 1
        byte = (byte << 1) | bit
        node = (node << 1) | bit
    return byte


# --------------------------------------------------------------------------
# literal model 2: context mixing + APM
# --------------------------------------------------------------------------
MIX_MODELS = 4
MIX_SHIFT = 17            # weight learning rate: dw = (err * stretch) >> MIX_SHIFT
#                            retuned after the counters moved to shift 1, whose much
#                            more volatile inputs want slower weights (16 was the
#                            optimum against the old shift-5 counters)
MIX_CLAMP = 4096
APM_CTX = 4096            # (previous byte) x (high bits of the tree node)
APM_BINS = 33
APM2_CTX = 16384          # second APM stage: order-2 hash x (node >> 3)
#                            (65 536 buys 3-6 more bytes on the corpus for 4x the table)
APM2_BINS = 33
APM2_W = 4                # final blend /4: (pr2 * W + pr1 * (4 - W));
#                           4 = the order-2 stage replaces the order-1 output entirely
CTR_SHIFT = 1             # literal counter adaptation (swept; 5 was the residual model's value)
APM1_SHIFT = 5            # order-1 APM adaptation (swept; 6 was inherited)
APM2_SHIFT = 4            # order-2 APM adaptation (swept; 6 was inherited)
LIT_ADAPT = 4           # literal mode 4: model 3 with adaptive-rate counters
DEFAULT_SHIFTS = (CTR_SHIFT, APM1_SHIFT, APM2_SHIFT, MIX_SHIFT)

# Candidate (counter, apm1, apm2, mix) adaptation sets the encoder tries per
# file for literal model 2; the winner is recorded in the container.  This is
# the same search shape as LZ_COMBOS: try them, keep the smallest.
LZ_SHIFTS = ((1, 5, 4, 17), (2, 4, 4, 17), (1, 4, 5, 17))

# Two gates that stop the search early when its answer is already known.
# Part 24 has the measurements; both are size-neutral on the corpus.
INCOMPRESSIBLE_MIN = 1 << 14   # below this the deflate probe costs more than it saves
PROBE_BYTES = 1 << 16          # prefix used to predict the extra candidates
JOBS = max(1, int(os.environ.get("MOC5_JOBS", "1") or 1))   # parallel search workers
PARALLEL_MIN = 1 << 17         # break-even measured at ~100 KB: below it the hand-off costs more
PRUNE_MIN = 1 << 17            # below this the prefix is most of the file: screen nothing
PRUNE_SLACK = 0.03             # keep candidates within 3 % of the best on the prefix
SCREEN_COMBO = (3, 2, 4, 6)    # the reference candidate that ranks geometries
PAR_KEY = ("parallel",)        # spend bucket for the wall time of a parallel grid
PROBE_KEY = "probe"            # spend key for the probe itself (never a combo)

# Local refinement, after the grid has picked a winner.  The grid carries only
# min_match 3 and 6, and only order 3/8 with candidate counts 4/16; the files
# that care are not all served by those points.  Measured on the corpus with
# the shipped geometry, min_match 7 takes table.csv 20 654 -> 17 186 (-16.8 %)
# and text 40 728 -> 40 555, at one extra encode.  Each round tries the values
# the grid does not carry, screens them on the PROBE_BYTES prefix, and
# full-encodes only the variant that won the prefix; a round that wins nothing
# ends the search.  The container records whatever wins, so decode is unchanged.
REFINE_KEY = "refine"          # spend key prefix, per grid index
REFINE_MM = (2, 4, 5, 7, 8)    # min_match values the grid does not carry
REFINE_ORDERS = (-1, 1)        # order neighbours of the grid's winner
REFINE_ROUNDS = 2


def incompressible(data: bytes) -> bool:
    """True when deflate level 1 cannot take a single byte out of `data`.

    A 32 KiB-window LZ with Huffman coding finding no redundancy is a strong
    signal that the ROLZ search finds none either: it would have to beat
    deflate by the 24 header bytes it costs, on data where nothing compressed.

    Part 72 audited this call.  It is the one outside codec a production path
    still runs, and it is a ruler, not an encoder: it can only skip the search,
    never write a deflate byte.  A range-coder gate was measured and rejected:
    the first 64 KiB of corpus3d/cloud.ply is 102 % under the range coder but
    92.6 % under deflate -1, so the MOC-only gate would skip a search that
    saves the file.
    """
    return len(data) >= INCOMPRESSIBLE_MIN and len(zlib.compress(data, 1)) >= len(data)


# Fast mode (opt-in, Part 40).  A file that deflate barely shrinks is either
# already packed (PNG, JPEG, ZIP, MP4) or close to random.  The search still
# wins a little there, but it pays for it: on a 180 KB PNG it took 52.8 s to
# finish 1.2 % smaller than deflate -9.  This gate trades that 1.2 % for a
# search that costs a second, so it stays off unless the caller asks for it.
FAST_GAIN = 0.10


def not_worth_searching(data: bytes, gain: float = FAST_GAIN) -> bool:
    """True when deflate level 1 takes less than `gain` of `data`.

    One zlib pass at level 1, about 30 ms on a 4 MiB file, so it is cheap
    enough to run before every fast-mode search.  Only fast mode calls it: the
    default path still searches every file whose bytes deflate can touch.

    Same audit note as `incompressible` (Part 72): a ruler, not an encoder.
    """
    n = len(data)
    return n >= INCOMPRESSIBLE_MIN and len(zlib.compress(data, 1)) > n * (1.0 - gain)

# Literal-model shift set: 2 control bytes, four 4-bit fields, present only when
# lit_mode is 2 or 3.  The fixed header has no room (mode 4 uses all three shorts), so
# the flag that says "these bytes exist" lives in the spare bits of `packed`:
#     b0 = counter | apm1 << 4        b1 = apm2 | (mix - MIX_BIAS) << 4
# MIX_BIAS lets realistic mix shifts (15-22) fit in four bits.
SHIFT_FLAG = 0x80
MIX_BIAS = 8


def pack_shifts(sh: tuple[int, int, int, int]) -> bytes:
    ctr, a1, a2, mix = sh
    if not (0 <= ctr < 16 and 0 <= a1 < 16 and 0 <= a2 < 16
            and MIX_BIAS <= mix < MIX_BIAS + 16):
        raise ValueError(f"shift set out of range: {sh}")
    return bytes((ctr | (a1 << 4), a2 | ((mix - MIX_BIAS) << 4)))


def unpack_shifts(raw: bytes) -> tuple[int, int, int, int]:
    return raw[0] & 15, raw[0] >> 4, raw[1] & 15, (raw[1] >> 4) + MIX_BIAS


def _build_stretch() -> list[int]:
    out = [0] * 2049      # counters start at 2048, so index 2048 must be valid
    for p in range(2049):
        q = p if p > 0 else 1
        if q > 2047:
            q = 2047
        out[p] = int(round(math.log(q / (2048 - q)) * 256))
    return out


def _build_squash() -> list[int]:
    out = [0] * 4096
    for i in range(4096):
        v = int(round(2048.0 / (1.0 + math.exp(-(i - 2047) / 256.0))))
        out[i] = 1 if v < 1 else (2047 if v > 2047 else v)
    return out


STRETCH = _build_stretch()
SQUASH = _build_squash()


def _apm_table(contexts: int, bins: int) -> array:
    """Starting APM mapping: squash((bin - 16) * 128) for every context.

    No counter depends on the file, so this table is identical for every model
    and every input: it is built once per process (72 ms of Python for both
    stages on this host) and copied into each model, where the copy costs
    3.7 ms, so a model's tables come to 5.1 ms instead of 72 (Part 28).
    """
    out = array("H", [0]) * (contexts * bins)
    for c in range(contexts):
        base = c * bins
        for j in range(bins):
            idx = (j - 16) * 128 + 2047
            if idx < 0:
                idx = 0
            elif idx > 4095:
                idx = 4095
            out[base + j] = SQUASH[idx]
    return out


_APM_TEMPLATES: dict[tuple[int, int], array] = {}


def _apm_template(contexts: int, bins: int) -> array:
    """A fresh copy of the starting table; the cached one never leaves here.

    Returning the cache itself would be a trap: the first model that adapts
    would seed every model built afterwards in the same process, and the only
    symptom would be containers that depend on what was compressed before them.
    Measured, that is not a small effect: an 8 000-byte sample encodes to 121
    bytes from a cold process and to 86 after another file has run in it.
    """
    key = (contexts, bins)
    table = _APM_TEMPLATES.get(key)
    if table is None:
        table = _APM_TEMPLATES[key] = _apm_table(contexts, bins)
    return array("H", table)


class LiteralModel2:
    """Four byte-context models combined by logistic mixing, then refined by an
    APM (secondary symbol estimation) stage.

    The models are order-0, order-1 exact, and order-2 / order-4 hashed.  Where
    LiteralModel averages them with visit counts, this one mixes their stretched
    probabilities with per-node weights trained online, so a context that keeps
    being wrong loses its vote instead of merely staying quiet.  The APM then
    re-maps the mixed probability through a table indexed by the previous byte
    and the node, interpolating between two bins.
    """

    __slots__ = ("m0", "m1", "m2", "m3", "w", "apm", "apm2")

    def __init__(self):
        self.m0 = array("H", [2048]) * 256
        self.m1 = array("H", [2048]) * (1 << 16)
        self.m2 = array("H", [2048]) * LIT_SIZE
        self.m3 = array("H", [2048]) * LIT_SIZE
        self.w = array("i", [64]) * (256 * MIX_MODELS)
        self.apm = _apm_template(APM_CTX, APM_BINS)
        self.apm2 = _apm_template(APM2_CTX, APM2_BINS)


def _lit2_encode(lm, enc, hist: int, byte: int, sh,
                 STRETCH=STRETCH, SQUASH=SQUASH, LIT_MASK=LIT_MASK,
                 LIT_SHIFT=LIT_SHIFT, MASK64=MASK64, MIX_MODELS=MIX_MODELS,
                 MIX_CLAMP=MIX_CLAMP, APM_BINS=APM_BINS, APM2_BINS=APM2_BINS,
                 APM2_CTX=APM2_CTX) -> None:
    # The module constants this loop touches are default arguments on purpose:
    # LOAD_FAST instead of LOAD_GLOBAL. Measured: ~7 % off a text encode over
    # six interleaved pairs, nothing resolvable on raster or on decode, all of
    # it inside this host's A/A spread (Part 28).
    m0, m1, m2, m3, w = lm.m0, lm.m1, lm.m2, lm.m3, lm.w
    apm, apm2 = lm.apm, lm.apm2
    shc, sA1, sA2, shm = sh
    prev = hist & 0xFF
    h2 = (((hist & 0xFFFF) * 0x9E3779B97F4A7C15) & MASK64) >> LIT_SHIFT
    h4 = (((hist & 0xFFFFFFFF) * 0xC2B2AE3D27D4EB4F) & MASK64) >> LIT_SHIFT
    lim = APM_BINS - 2
    lim2 = APM2_BINS - 2
    node = 1
    eb = enc.bit_p
    for i in range(7, -1, -1):
        bit = (byte >> i) & 1
        i0 = node
        i1 = (prev << 8) | node
        i2 = (h2 ^ (node * 0x9E3779B9)) & LIT_MASK
        i3 = (h4 ^ (node * 0x85EBCA6B)) & LIT_MASK
        s0 = STRETCH[m0[i0]]
        s1 = STRETCH[m1[i1]]
        s2 = STRETCH[m2[i2]]
        s3 = STRETCH[m3[i3]]
        wb = node * MIX_MODELS
        dot = (w[wb] * s0 + w[wb + 1] * s1 + w[wb + 2] * s2 + w[wb + 3] * s3) >> 8
        if dot < -2047:
            dot = -2047
        elif dot > 2047:
            dot = 2047
        p = SQUASH[dot + 2047]
        abase = ((prev << 4) | (node >> 4)) * APM_BINS
        x = STRETCH[p] + 2047
        j0 = x >> 7
        if j0 > lim:
            j0 = lim
        frac = x & 127
        a0 = apm[abase + j0]
        a1 = apm[abase + j0 + 1]
        pr = (a0 * (128 - frac) + a1 * frac) >> 7
        bbase = ((h2 ^ ((node >> 3) * 0x9E3779B1)) & (APM2_CTX - 1)) * APM2_BINS
        x2 = STRETCH[pr] + 2047
        k0 = x2 >> 7
        if k0 > lim2:
            k0 = lim2
        frac2 = x2 & 127
        b0 = apm2[bbase + k0]
        b1 = apm2[bbase + k0 + 1]
        pr2 = (b0 * (128 - frac2) + b1 * frac2) >> 7
        pf = (pr2 * APM2_W + pr * (4 - APM2_W)) >> 2
        if pf < 1:
            pf = 1
        elif pf > 2047:
            pf = 2047
        eb(pf, bit)
        err = (((1 - bit) << 11) - p)   # p is P(bit == 0), as in bit_p
        wb0 = w[wb] + ((err * s0) >> shm)
        w[wb] = MIX_CLAMP if wb0 > MIX_CLAMP else (-MIX_CLAMP if wb0 < -MIX_CLAMP else wb0)
        wb0 = w[wb + 1] + ((err * s1) >> shm)
        w[wb + 1] = MIX_CLAMP if wb0 > MIX_CLAMP else (-MIX_CLAMP if wb0 < -MIX_CLAMP else wb0)
        wb0 = w[wb + 2] + ((err * s2) >> shm)
        w[wb + 2] = MIX_CLAMP if wb0 > MIX_CLAMP else (-MIX_CLAMP if wb0 < -MIX_CLAMP else wb0)
        wb0 = w[wb + 3] + ((err * s3) >> shm)
        w[wb + 3] = MIX_CLAMP if wb0 > MIX_CLAMP else (-MIX_CLAMP if wb0 < -MIX_CLAMP else wb0)
        tgt = (1 - bit) << 11
        n0 = a0 + ((tgt - a0) >> sA1)
        apm[abase + j0] = 1 if n0 < 1 else (2047 if n0 > 2047 else n0)
        n1 = a1 + ((tgt - a1) >> sA1)
        apm[abase + j0 + 1] = 1 if n1 < 1 else (2047 if n1 > 2047 else n1)
        n0 = b0 + ((tgt - b0) >> sA2)
        apm2[bbase + k0] = 1 if n0 < 1 else (2047 if n0 > 2047 else n0)
        n1 = b1 + ((tgt - b1) >> sA2)
        apm2[bbase + k0 + 1] = 1 if n1 < 1 else (2047 if n1 > 2047 else n1)
        v = m0[i0]
        m0[i0] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
        v = m1[i1]
        m1[i1] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
        v = m2[i2]
        m2[i2] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
        v = m3[i3]
        m3[i3] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
        node = (node << 1) | bit


def _lit2_decode(lm, dec, hist: int, sh,
                 STRETCH=STRETCH, SQUASH=SQUASH, LIT_MASK=LIT_MASK,
                 LIT_SHIFT=LIT_SHIFT, MASK64=MASK64, MIX_MODELS=MIX_MODELS,
                 MIX_CLAMP=MIX_CLAMP, APM_BINS=APM_BINS, APM2_BINS=APM2_BINS,
                 APM2_CTX=APM2_CTX) -> int:
    m0, m1, m2, m3, w = lm.m0, lm.m1, lm.m2, lm.m3, lm.w
    apm, apm2 = lm.apm, lm.apm2
    shc, sA1, sA2, shm = sh
    prev = hist & 0xFF
    h2 = (((hist & 0xFFFF) * 0x9E3779B97F4A7C15) & MASK64) >> LIT_SHIFT
    h4 = (((hist & 0xFFFFFFFF) * 0xC2B2AE3D27D4EB4F) & MASK64) >> LIT_SHIFT
    lim = APM_BINS - 2
    lim2 = APM2_BINS - 2
    node = 1
    byte = 0
    db = dec.bit_p
    for _ in range(8):
        i0 = node
        i1 = (prev << 8) | node
        i2 = (h2 ^ (node * 0x9E3779B9)) & LIT_MASK
        i3 = (h4 ^ (node * 0x85EBCA6B)) & LIT_MASK
        s0 = STRETCH[m0[i0]]
        s1 = STRETCH[m1[i1]]
        s2 = STRETCH[m2[i2]]
        s3 = STRETCH[m3[i3]]
        wb = node * MIX_MODELS
        dot = (w[wb] * s0 + w[wb + 1] * s1 + w[wb + 2] * s2 + w[wb + 3] * s3) >> 8
        if dot < -2047:
            dot = -2047
        elif dot > 2047:
            dot = 2047
        p = SQUASH[dot + 2047]
        abase = ((prev << 4) | (node >> 4)) * APM_BINS
        x = STRETCH[p] + 2047
        j0 = x >> 7
        if j0 > lim:
            j0 = lim
        frac = x & 127
        a0 = apm[abase + j0]
        a1 = apm[abase + j0 + 1]
        pr = (a0 * (128 - frac) + a1 * frac) >> 7
        bbase = ((h2 ^ ((node >> 3) * 0x9E3779B1)) & (APM2_CTX - 1)) * APM2_BINS
        x2 = STRETCH[pr] + 2047
        k0 = x2 >> 7
        if k0 > lim2:
            k0 = lim2
        frac2 = x2 & 127
        b0 = apm2[bbase + k0]
        b1 = apm2[bbase + k0 + 1]
        pr2 = (b0 * (128 - frac2) + b1 * frac2) >> 7
        pf = (pr2 * APM2_W + pr * (4 - APM2_W)) >> 2
        if pf < 1:
            pf = 1
        elif pf > 2047:
            pf = 2047
        bit = db(pf)
        err = (((1 - bit) << 11) - p)   # p is P(bit == 0), as in bit_p
        wb0 = w[wb] + ((err * s0) >> shm)
        w[wb] = MIX_CLAMP if wb0 > MIX_CLAMP else (-MIX_CLAMP if wb0 < -MIX_CLAMP else wb0)
        wb0 = w[wb + 1] + ((err * s1) >> shm)
        w[wb + 1] = MIX_CLAMP if wb0 > MIX_CLAMP else (-MIX_CLAMP if wb0 < -MIX_CLAMP else wb0)
        wb0 = w[wb + 2] + ((err * s2) >> shm)
        w[wb + 2] = MIX_CLAMP if wb0 > MIX_CLAMP else (-MIX_CLAMP if wb0 < -MIX_CLAMP else wb0)
        wb0 = w[wb + 3] + ((err * s3) >> shm)
        w[wb + 3] = MIX_CLAMP if wb0 > MIX_CLAMP else (-MIX_CLAMP if wb0 < -MIX_CLAMP else wb0)
        tgt = (1 - bit) << 11
        n0 = a0 + ((tgt - a0) >> sA1)
        apm[abase + j0] = 1 if n0 < 1 else (2047 if n0 > 2047 else n0)
        n1 = a1 + ((tgt - a1) >> sA1)
        apm[abase + j0 + 1] = 1 if n1 < 1 else (2047 if n1 > 2047 else n1)
        n0 = b0 + ((tgt - b0) >> sA2)
        apm2[bbase + k0] = 1 if n0 < 1 else (2047 if n0 > 2047 else n0)
        n1 = b1 + ((tgt - b1) >> sA2)
        apm2[bbase + k0 + 1] = 1 if n1 < 1 else (2047 if n1 > 2047 else n1)
        v = m0[i0]
        m0[i0] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
        v = m1[i1]
        m1[i1] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
        v = m2[i2]
        m2[i2] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
        v = m3[i3]
        m3[i3] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
        byte = (byte << 1) | bit
        node = (node << 1) | bit
    return byte


# --- literal model 3: nine contexts, two mixer layers (Part 29) -------------
CM3_INPUTS = 10
CM3_W0 = 25               # layer 1 starts as an average: 10 x 25 = 250
CM3_WF = 85               # layer 2 starts as an average: 3 x 85 = 255
CM3_NONE = 256            # "the LZP predictor has nothing" slot


class LiteralModel3:
    """Nine context models, a two-layer mixer, two APM stages.

    Contexts: order 0, 1, 2, 4 and 6; a sparse skip-gram (the bytes two and four
    back); a word context (the trailing run of letters, hashed with its length);
    a 2D neighbour context (left, up, up-left, up-right of the residual array,
    used only when the file has a 2D geometry); an LZP prediction - the byte that
    followed the most recent occurrence of the current order-N history - learned
    per (tree node, predicted byte); and a gradient predictor over the same
    neighbours (clamp(left + up - up-left)), learned per (node, prediction).

    Layer 1 is three mixers over the same nine inputs: one selected by the bit
    tree node, one by the previous byte, one by the top bits of the node (a
    coarse global one).  Layer 2 mixes their three outputs.  One layer of
    weights cannot let different models dominate in different contexts, and with
    nine inputs its weights are pulled nine ways at once; the second layer is
    what makes a wider context set usable (Part 29).
    """

    __slots__ = ("m0", "m1", "m2", "m3", "m4", "m5", "m6", "m7", "m8", "m9",
                 "wa", "wb", "wc", "wf", "apm", "apm2", "adapt")

    def __init__(self, adapt: bool = False):
        self.adapt = adapt
        c0 = ADAPT_INIT if adapt else 2048
        self.m0 = array("H", [c0]) * 256
        self.m1 = array("H", [c0]) * (1 << 16)
        self.m2 = array("H", [c0]) * LIT_SIZE
        self.m3 = array("H", [c0]) * LIT_SIZE
        self.m4 = array("H", [c0]) * LIT_SIZE
        self.m5 = array("H", [c0]) * LIT_SIZE
        self.m6 = array("H", [c0]) * LIT_SIZE
        self.m7 = array("H", [c0]) * LIT_SIZE
        self.m8 = array("H", [c0]) * (256 * 257)
        self.m9 = array("H", [c0]) * (256 * 257)
        self.wa = array("i", [CM3_W0]) * (256 * CM3_INPUTS)
        self.wb = array("i", [CM3_W0]) * (256 * CM3_INPUTS)
        self.wc = array("i", [CM3_W0]) * (8 * CM3_INPUTS)
        self.wf = array("i", [CM3_WF]) * (256 * 3)
        self.apm = _apm_template(APM_CTX, APM_BINS)
        self.apm2 = _apm_template(APM2_CTX, APM2_BINS)


# Adaptive-rate counters (literal mode 4).  A counter slot holds a 12-bit
# probability in its top bits and a 4-bit hit count in its low bits; the update
# rate is 1/(count + 1.5), so a context seen once learns fast and a settled one
# slows down to a floor set by the file's counter shift: limit = min(15, 3 + 2 * shc).
# moc5_lit.c does the same integer arithmetic, and tests.py checks the bytes agree.
ADAPT_INIT = 2048 << 4
ADAPT_RATE = tuple(131072 // (2 * n + 3) for n in range(16))


def _adapt(v: int, bit: int, shc: int) -> int:
    n = v & 15
    p = v >> 4
    lim = 3 + 2 * shc
    if lim > 15:
        lim = 15
    if bit:
        p -= (p * ADAPT_RATE[n]) >> 16
        if p < 1:
            p = 1
    else:
        p += ((4095 - p) * ADAPT_RATE[n]) >> 16
        if p > 4094:
            p = 4094
    return (p << 4) | (n + 1 if n < lim else lim)


def _cm3_hashes(hist: int):
    """Per-byte context indices: prev, order 2/4/6, sparse, word."""
    prev = hist & 0xFF
    h2 = (((hist & 0xFFFF) * 0x9E3779B97F4A7C15) & MASK64) >> LIT_SHIFT
    h4 = (((hist & 0xFFFFFFFF) * 0xC2B2AE3D27D4EB4F) & MASK64) >> LIT_SHIFT
    h6 = (((hist & 0xFFFFFFFFFFFF) * 0xD6E8FEB86659FD93) & MASK64) >> LIT_SHIFT
    sp = (((((hist >> 8) & 0xFF) << 8) | ((hist >> 24) & 0xFF)) * 0x9E3779B1) & LIT_MASK
    w = 0
    k = 0
    for shift in (0, 8, 16, 24, 32, 40):
        b = (hist >> shift) & 0xFF
        if 65 <= b <= 90:
            w = w * 37 + b + 32
            k += 1
        elif 97 <= b <= 122:
            w = w * 37 + b
            k += 1
        else:
            break
    wh = ((w * 0x85EBCA6B) ^ (k * 0x9E3779B1) ^ (prev * 0xC2B2AE35)) & LIT_MASK
    return prev, h2, h4, h6, sp, wh


def _lit3_code(lm, coder, hist: int, sh, mp: int, cx2: int, grad: int,
               enc: bool, byte: int = 0):
    """Code one literal byte through literal model 3; returns it when decoding.

    One body for both directions on purpose: this project has already shipped an
    encoder and a decoder that disagreed, and two hand-mirrored 100-line loops
    are how that happens.
    """
    m0, m1, m2, m3, m4, m5, m6 = lm.m0, lm.m1, lm.m2, lm.m3, lm.m4, lm.m5, lm.m6
    m7, m8, m9 = lm.m7, lm.m8, lm.m9
    wa, wb, wc, wf = lm.wa, lm.wb, lm.wc, lm.wf
    apm, apm2 = lm.apm, lm.apm2
    shc, sA1, sA2, shm = sh
    adapt = lm.adapt
    rs = 5 if adapt else 0
    prev, h2, h4, h6, sp, wh = _cm3_hashes(hist)
    lim = APM_BINS - 2
    lim2 = APM2_BINS - 2
    node = 1
    code = coder.bit_p
    out = 0
    for i in range(7, -1, -1):
        i0 = node
        i1 = (prev << 8) | node
        i2 = (h2 ^ (node * 0x9E3779B9)) & LIT_MASK
        i3 = (h4 ^ (node * 0x85EBCA6B)) & LIT_MASK
        i4 = (h6 ^ (node * 0xC2B2AE35)) & LIT_MASK
        i5 = (sp ^ (node * 0x27D4EB2F)) & LIT_MASK
        i6 = (wh ^ (node * 0x165667B1)) & LIT_MASK
        i7 = 0 if cx2 < 0 else ((cx2 ^ (node * 0x9E3779B1)) & LIT_MASK)
        i8 = node * 257 + mp
        i9 = node * 257 + grad
        s0 = STRETCH[m0[i0] >> rs]
        s1 = STRETCH[m1[i1] >> rs]
        s2 = STRETCH[m2[i2] >> rs]
        s3 = STRETCH[m3[i3] >> rs]
        s4 = STRETCH[m4[i4] >> rs]
        s5 = STRETCH[m5[i5] >> rs]
        s6 = STRETCH[m6[i6] >> rs]
        s7 = STRETCH[m7[i7] >> rs]
        s8 = STRETCH[m8[i8] >> rs]
        s9 = STRETCH[m9[i9] >> rs]
        a = node * CM3_INPUTS
        da = (wa[a] * s0 + wa[a + 1] * s1 + wa[a + 2] * s2 + wa[a + 3] * s3
              + wa[a + 4] * s4 + wa[a + 5] * s5 + wa[a + 6] * s6 + wa[a + 7] * s7
              + wa[a + 8] * s8 + wa[a + 9] * s9) >> 8
        if da < -2047:
            da = -2047
        elif da > 2047:
            da = 2047
        pa = SQUASH[da + 2047]
        b = prev * CM3_INPUTS
        dbb = (wb[b] * s0 + wb[b + 1] * s1 + wb[b + 2] * s2 + wb[b + 3] * s3
               + wb[b + 4] * s4 + wb[b + 5] * s5 + wb[b + 6] * s6 + wb[b + 7] * s7
               + wb[b + 8] * s8 + wb[b + 9] * s9) >> 8
        if dbb < -2047:
            dbb = -2047
        elif dbb > 2047:
            dbb = 2047
        pb = SQUASH[dbb + 2047]
        c = (node >> 5) * CM3_INPUTS
        dc = (wc[c] * s0 + wc[c + 1] * s1 + wc[c + 2] * s2 + wc[c + 3] * s3
              + wc[c + 4] * s4 + wc[c + 5] * s5 + wc[c + 6] * s6 + wc[c + 7] * s7
              + wc[c + 8] * s8 + wc[c + 9] * s9) >> 8
        if dc < -2047:
            dc = -2047
        elif dc > 2047:
            dc = 2047
        pc = SQUASH[dc + 2047]
        ta = STRETCH[pa]
        tb = STRETCH[pb]
        tc = STRETCH[pc]
        f = node * 3
        df = (wf[f] * ta + wf[f + 1] * tb + wf[f + 2] * tc) >> 8
        if df < -2047:
            df = -2047
        elif df > 2047:
            df = 2047
        p = SQUASH[df + 2047]
        abase = ((prev << 4) | (node >> 4)) * APM_BINS
        x = STRETCH[p] + 2047
        j0 = x >> 7
        if j0 > lim:
            j0 = lim
        frac = x & 127
        a0 = apm[abase + j0]
        a1 = apm[abase + j0 + 1]
        pr = (a0 * (128 - frac) + a1 * frac) >> 7
        bbase = ((h2 ^ ((node >> 3) * 0x9E3779B1)) & (APM2_CTX - 1)) * APM2_BINS
        x2 = STRETCH[pr] + 2047
        k0 = x2 >> 7
        if k0 > lim2:
            k0 = lim2
        frac2 = x2 & 127
        b0 = apm2[bbase + k0]
        b1 = apm2[bbase + k0 + 1]
        pr2 = (b0 * (128 - frac2) + b1 * frac2) >> 7
        pf = (pr2 * APM2_W + pr * (4 - APM2_W)) >> 2
        if pf < 1:
            pf = 1
        elif pf > 2047:
            pf = 2047
        if enc:
            bit = (byte >> i) & 1
            code(pf, bit)
        else:
            bit = code(pf)
        tgt = (1 - bit) << 11
        ef = tgt - p
        v = wf[f] + ((ef * ta) >> shm)
        wf[f] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wf[f + 1] + ((ef * tb) >> shm)
        wf[f + 1] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wf[f + 2] + ((ef * tc) >> shm)
        wf[f + 2] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        ea = tgt - pa
        v = wa[a] + ((ea * s0) >> shm)
        wa[a] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wa[a + 1] + ((ea * s1) >> shm)
        wa[a + 1] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wa[a + 2] + ((ea * s2) >> shm)
        wa[a + 2] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wa[a + 3] + ((ea * s3) >> shm)
        wa[a + 3] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wa[a + 4] + ((ea * s4) >> shm)
        wa[a + 4] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wa[a + 5] + ((ea * s5) >> shm)
        wa[a + 5] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wa[a + 6] + ((ea * s6) >> shm)
        wa[a + 6] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wa[a + 7] + ((ea * s7) >> shm)
        wa[a + 7] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wa[a + 8] + ((ea * s8) >> shm)
        wa[a + 8] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wa[a + 9] + ((ea * s9) >> shm)
        wa[a + 9] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        eb2 = tgt - pb
        v = wb[b] + ((eb2 * s0) >> shm)
        wb[b] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wb[b + 1] + ((eb2 * s1) >> shm)
        wb[b + 1] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wb[b + 2] + ((eb2 * s2) >> shm)
        wb[b + 2] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wb[b + 3] + ((eb2 * s3) >> shm)
        wb[b + 3] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wb[b + 4] + ((eb2 * s4) >> shm)
        wb[b + 4] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wb[b + 5] + ((eb2 * s5) >> shm)
        wb[b + 5] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wb[b + 6] + ((eb2 * s6) >> shm)
        wb[b + 6] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wb[b + 7] + ((eb2 * s7) >> shm)
        wb[b + 7] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wb[b + 8] + ((eb2 * s8) >> shm)
        wb[b + 8] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wb[b + 9] + ((eb2 * s9) >> shm)
        wb[b + 9] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        ec = tgt - pc
        v = wc[c] + ((ec * s0) >> shm)
        wc[c] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wc[c + 1] + ((ec * s1) >> shm)
        wc[c + 1] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wc[c + 2] + ((ec * s2) >> shm)
        wc[c + 2] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wc[c + 3] + ((ec * s3) >> shm)
        wc[c + 3] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wc[c + 4] + ((ec * s4) >> shm)
        wc[c + 4] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wc[c + 5] + ((ec * s5) >> shm)
        wc[c + 5] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wc[c + 6] + ((ec * s6) >> shm)
        wc[c + 6] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wc[c + 7] + ((ec * s7) >> shm)
        wc[c + 7] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wc[c + 8] + ((ec * s8) >> shm)
        wc[c + 8] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        v = wc[c + 9] + ((ec * s9) >> shm)
        wc[c + 9] = MIX_CLAMP if v > MIX_CLAMP else (-MIX_CLAMP if v < -MIX_CLAMP else v)
        n0 = a0 + ((tgt - a0) >> sA1)
        apm[abase + j0] = 1 if n0 < 1 else (2047 if n0 > 2047 else n0)
        n1 = a1 + ((tgt - a1) >> sA1)
        apm[abase + j0 + 1] = 1 if n1 < 1 else (2047 if n1 > 2047 else n1)
        n0 = b0 + ((tgt - b0) >> sA2)
        apm2[bbase + k0] = 1 if n0 < 1 else (2047 if n0 > 2047 else n0)
        n1 = b1 + ((tgt - b1) >> sA2)
        apm2[bbase + k0 + 1] = 1 if n1 < 1 else (2047 if n1 > 2047 else n1)
        if adapt:
            m0[i0] = _adapt(m0[i0], bit, shc)
            m1[i1] = _adapt(m1[i1], bit, shc)
            m2[i2] = _adapt(m2[i2], bit, shc)
            m3[i3] = _adapt(m3[i3], bit, shc)
            m4[i4] = _adapt(m4[i4], bit, shc)
            m5[i5] = _adapt(m5[i5], bit, shc)
            m6[i6] = _adapt(m6[i6], bit, shc)
            m7[i7] = _adapt(m7[i7], bit, shc)
            m8[i8] = _adapt(m8[i8], bit, shc)
            m9[i9] = _adapt(m9[i9], bit, shc)
        else:
            v = m0[i0]
            m0[i0] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
            v = m1[i1]
            m1[i1] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
            v = m2[i2]
            m2[i2] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
            v = m3[i3]
            m3[i3] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
            v = m4[i4]
            m4[i4] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
            v = m5[i5]
            m5[i5] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
            v = m6[i6]
            m6[i6] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
            v = m7[i7]
            m7[i7] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
            v = m8[i8]
            m8[i8] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
            v = m9[i9]
            m9[i9] = v + ((2048 - v) >> shc) if not bit else v - (v >> shc)
        out = (out << 1) | bit
        node = (node << 1) | bit
    return out


# --- C fast path: the literal core from moc5_lit.c ---------------------------
_LITC = None
_LITC_TRIED = False
_C_TABLES = None


def _lit_c_lib():
    """The compiled literal core, or None.

    Built on first use into build/moc5_lit.so; MOC5_NO_C=1 skips it, which is
    how the pure-Python path gets tested against it.  The two must produce the
    same bytes (tests.py checks that): a size that depends on whether a compiler
    was present is not reproducible.
    """
    global _LITC, _LITC_TRIED
    if _LITC_TRIED:
        return _LITC
    _LITC_TRIED = True
    import ctypes
    import os
    import subprocess
    if os.environ.get("MOC5_NO_C"):
        return None
    here = os.path.dirname(os.path.abspath(__file__))
    src = os.path.join(here, "moc5_lit.c")
    build = os.path.join(here, "build")
    so = os.path.join(build, "moc5_lit.so")
    if not os.path.exists(src):
        return None
    try:
        if not os.path.exists(so) or os.path.getmtime(so) < os.path.getmtime(src):
            os.makedirs(build, exist_ok=True)
            subprocess.run(["cc", "-O2", "-std=c99", "-shared", "-fPIC",
                            "-o", so, src], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        lib = ctypes.CDLL(so)
    except Exception:
        return None
    u16, i16 = ctypes.c_uint16, ctypes.c_int16
    lib.moc5_new.restype = ctypes.c_void_p
    lib.moc5_new.argtypes = [ctypes.c_int]
    lib.moc5_tables.argtypes = [ctypes.c_void_p, ctypes.POINTER(u16),
                                ctypes.POINTER(i16), ctypes.POINTER(u16),
                                ctypes.POINTER(u16)]
    lib.moc5_shifts.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int]
    lib.moc5_set_adapt.argtypes = [ctypes.c_void_p]
    lib.moc5_bit.restype = ctypes.c_int
    lib.moc5_bit.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    lib.moc5_lit3.restype = ctypes.c_int
    lib.moc5_lit3.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.c_int,
                              ctypes.c_uint32, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int]
    lib.moc5_finish.restype = ctypes.POINTER(ctypes.c_uint8)
    lib.moc5_finish.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t)]
    lib.moc5_decode_init.argtypes = [ctypes.c_void_p,
                                     ctypes.POINTER(ctypes.c_uint8),
                                     ctypes.c_size_t]
    lib.moc5_free.argtypes = [ctypes.c_void_p]
    # the whole ROLZ loop in C (Part 54); absent in a stale build, so guarded
    try:
        lib.moc5_lz_encode.restype = ctypes.c_int
        lib.moc5_lz_encode.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint8), ctypes.c_size_t,
            ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_uint8),
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_int]
    except AttributeError:
        pass
    # the whole ROLZ decode loop in C (Part 64); also guarded for stale builds
    try:
        lib.moc5_lz_decode.restype = ctypes.c_int
        lib.moc5_lz_decode.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint8), ctypes.c_size_t,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int]
    except AttributeError:
        pass
    _LITC = lib
    return lib


def _c_tables(lib, h, shifts) -> None:
    """Copy the shared starting tables into a model and set its shifts."""
    global _C_TABLES
    import ctypes
    if _C_TABLES is None:
        u16, i16 = ctypes.c_uint16, ctypes.c_int16
        _C_TABLES = (
            (u16 * len(SQUASH))(*SQUASH),
            (i16 * len(STRETCH))(*STRETCH),
            (u16 * (APM_CTX * APM_BINS))(*_apm_template(APM_CTX, APM_BINS)),
            (u16 * (APM2_CTX * APM2_BINS))(*_apm_template(APM2_CTX, APM2_BINS)),
        )
    lib.moc5_tables(h, *_C_TABLES)
    lib.moc5_shifts(h, *shifts)


class _CLitEncoder:
    """A range coder whose literal model is the C one.

    `bit` keeps the contract of RangeEncoder.bit -- code against probs[idx], then
    adapt that counter -- so the ROLZ loop around it is unchanged; only the
    literal bytes go through C's eight-bit body.
    """

    __slots__ = ("h", "lib", "_bit", "_lit")

    def __init__(self, shifts, adapt=False):
        lib = _lit_c_lib()
        self.lib = lib
        self.h = lib.moc5_new(1)
        _c_tables(lib, self.h, shifts)
        if adapt:
            lib.moc5_set_adapt(self.h)
        # Bound once: every call is otherwise a CDLL attribute lookup on top
        # of the call itself, and a literal-heavy file makes millions of them.
        self._bit = lib.moc5_bit
        self._lit = lib.moc5_lit3

    def bit(self, probs, idx, bit):
        p = probs[idx]
        self._bit(self.h, p, bit)
        probs[idx] = p - (p >> 5) if bit else p + ((2048 - p) >> 5)

    def bit_p(self, p, bit):
        self._bit(self.h, p, bit)

    def literal(self, hist, mp, cx2, grad, byte):
        # "no 2D geometry" is its own flag: 0xFFFFFFFF is a legal cx2 hash
        self._lit(self.h, hist, mp, cx2 & 0xFFFFFFFF,
                  0 if cx2 < 0 else 1, grad, byte)

    def rolz(self, resid, nx, ny, ctxs, order, slot_bits, min_match, axis,
             lazy=True):
        """Run the whole ROLZ loop in C and return the finished stream."""
        import ctypes
        n = len(resid)
        buf = (ctypes.c_uint8 * n).from_buffer_copy(resid)
        cbuf = (ctypes.c_uint8 * n).from_buffer_copy(bytes(ctxs))
        rc = self.lib.moc5_lz_encode(self.h, buf, n, nx, ny, cbuf, order,
                                     slot_bits, min_match, axis, 1 if lazy else 0)
        if rc:
            self.close()
            raise ValueError(f"C ROLZ encoder failed ({rc})")
        return self.finish()

    def finish(self):
        import ctypes
        n = ctypes.c_size_t()
        ptr = self.lib.moc5_finish(self.h, ctypes.byref(n))
        data = ctypes.string_at(ptr, n.value)
        self.close()
        return data

    def close(self):
        """Free the model and coder; safe to call twice.

        `finish` is the normal exit, but an exception between construction and
        finish would otherwise leak the whole model (13 MB), and a decoded file
        that fails its checks is exactly that path.  __del__ covers it.
        """
        if self.h is not None:
            try:
                self.lib.moc5_free(self.h)
            except Exception:
                pass
            self.h = None

    __del__ = close


class _CLitDecoder:
    """The decoding half; same contract as RangeDecoder."""

    __slots__ = ("h", "lib", "data", "_buf", "_bit", "_lit")

    def __init__(self, stream, shifts, adapt=False):
        import ctypes
        lib = _lit_c_lib()
        self.lib = lib
        self.data = stream
        self.h = lib.moc5_new(0)
        _c_tables(lib, self.h, shifts)
        if adapt:
            lib.moc5_set_adapt(self.h)
        self._bit = lib.moc5_bit
        self._lit = lib.moc5_lit3
        self._buf = (ctypes.c_uint8 * len(stream)).from_buffer_copy(stream)
        lib.moc5_decode_init(self.h, self._buf, len(stream))

    def bit(self, probs, idx):
        p = probs[idx]
        bit = self._bit(self.h, p, 0)
        probs[idx] = p - (p >> 5) if bit else p + ((2048 - p) >> 5)
        return bit

    def bit_p(self, p):
        return self._bit(self.h, p, 0)

    def literal(self, hist, mp, cx2, grad):
        return self._lit(self.h, hist, mp, cx2 & 0xFFFFFFFF,
                         0 if cx2 < 0 else 1, grad, 0)

    def rolz_decode(self, n, nx, ny, order, slot_bits, min_match, axis):
        """Run the whole ROLZ loop in C and return the decoded residual."""
        import ctypes
        out = (ctypes.c_uint8 * n)()      # zeroed, like the bytearray the loop uses
        rc = self.lib.moc5_lz_decode(self.h, out, n, nx, ny, order, slot_bits,
                                     min_match, axis)
        if rc:
            self.close()
            raise ValueError(f"C ROLZ decoder failed ({rc})")
        data = ctypes.string_at(out, n)
        self.close()
        return data

    def close(self):
        if self.h is not None:
            try:
                self.lib.moc5_free(self.h)
            except Exception:
                pass
            self.h = None

    __del__ = close


def _match_len(buf, a: int, b: int, limit: int) -> int:
    n = 0
    while n < limit and buf[a + n] == buf[b + n]:
        n += 1
    return n


def _lz_hash(hist: int, hmask: int) -> int:
    return (((hist & hmask) * HASH_MUL) & MASK64) >> (64 - LZ_HASH_BITS)


def _find_match(resid, slots, i: int, nslots: int, h: int) -> tuple[int, int]:
    """Longest match among the candidate slots for hash `h` at position `i`."""
    base = h * nslots
    limit = len(resid) - i
    if limit > MAX_LEN:
        limit = MAX_LEN
    best = 0
    bestj = 0
    for j in range(nslots):
        v = slots[base + j]
        if v:
            c = v - 1
            if c < i:
                L = _match_len(resid, c, i, limit)
                if L > best:
                    best = L
                    bestj = j
    return best, bestj


def _encode_len(mm, eb, tag: int, length: int, min_match: int = MIN_MATCH) -> None:
    v = length - min_match
    nb = v.bit_length()
    ubase = tag * 17
    j = 0
    while j < nb:
        eb(mm.len_unary, ubase + j, 1)
        j += 1
    eb(mm.len_unary, ubase + nb, 0)
    bbase = (tag * 17 + nb) * 16
    for j in range(nb - 1, -1, -1):
        eb(mm.len_bits, bbase + (nb - 1 - j), (v >> j) & 1)


def _decode_len(mm, db, tag: int, min_match: int = MIN_MATCH) -> int:
    ubase = tag * 17
    nb = 0
    while nb < 17 and db(mm.len_unary, ubase + nb):
        nb += 1
    v = 0
    bbase = (tag * 17 + nb) * 16
    for j in range(nb):
        v = (v << 1) | db(mm.len_bits, bbase + j)
    return v + min_match


def _contexts(resid, nx: int, ny: int) -> bytearray:
    """`context_of` for every position, computed once per residual.

    The value depends only on the residual bytes the encoder already has, so
    every candidate of a grid recomputed exactly the same n values: 16 encodes
    of a 157 KB file made 2.5 M calls to do one file's worth of work.  This
    keeps `context_of` as the only definition of the context -- a second copy of
    the formula is a second place for encoder and decoder to disagree.
    """
    return bytearray(context_of(resid, i, nx, ny) for i in range(len(resid)))


def encode_lz(resid: bytes, nx: int, ny: int, order: int = LZ_ORDER_DEFAULT,
              slot_bits: int = LZ_SLOT_BITS, lit_mode: int = 0,
              min_match: int = MIN_MATCH,
              shifts=DEFAULT_SHIFTS, axis: int = AXIS_NONE,
              ctxs=None, lazy: bool = True) -> bytes:
    n = len(resid)
    if ctxs is None:                 # the search computes these once per file
        ctxs = _contexts(resid, nx, ny)
    nslots = 1 << slot_bits
    vbits = slot_bits - 1
    adapt = lit_mode == LIT_ADAPT           # mode 4 is mode 3 with adaptive-rate counters
    if adapt:
        lit_mode = 3
    clit = _lit_c_lib() if lit_mode == 3 else None
    if clit is not None and hasattr(clit, "moc5_lz_encode"):
        # The whole loop in C: same bytes, and no ctypes call per bit.
        return _CLitEncoder(shifts, adapt).rolz(
            resid, nx, ny, ctxs, order, slot_bits, min_match, axis, lazy)
    enc = _CLitEncoder(shifts, adapt) if clit else RangeEncoder()
    eb = enc.bit
    lit = ResidualModel()
    lm = ((None if clit else LiteralModel3(adapt)) if lit_mode == 3 else
          LiteralModel2() if lit_mode == 2 else (LiteralModel() if lit_mode else None))
    mm = MatchModel()
    slots = [0] * (LZ_HASH_SIZE * nslots)
    ptr = [0] * LZ_HASH_SIZE
    hmask = (1 << (8 * order)) - 1
    hshift = 64 - LZ_HASH_BITS
    M64 = MASK64
    hist = 0
    tag = 0
    i = 0
    while i < n:
        ctx = ctxs[i]
        matched = False
        best = 0
        bestj = 0
        h = -1
        if i >= order:
            h = (((hist & hmask) * HASH_MUL) & M64) >> hshift
            best, bestj = _find_match(resid, slots, i, nslots, h)
            matched = best >= min_match
            if lazy and matched and best < LAZY_MAX and i + 1 >= order:
                # lazy: a longer match one byte later is worth one literal
                h1 = (((((hist << 8) | resid[i]) & hmask) * HASH_MUL) & M64) >> hshift
                b1, _j1 = _find_match(resid, slots, i + 1, nslots, h1)
                if b1 > best:
                    matched = False
            eb(mm.flag, (tag << 2) | (ctx if ctx < 3 else 3), 1 if matched else 0)
        if matched:
            _encode_len(mm, eb, tag, best, min_match)
            for b in range(vbits, -1, -1):
                eb(mm.idx, tag * slot_bits + (vbits - b), (bestj >> b) & 1)
            end = i + best
            for p in range(i, end):
                if p >= order:
                    hh = (((hist & hmask) * HASH_MUL) & M64) >> hshift
                    s = ptr[hh]
                    slots[hh * nslots + s] = p + 1
                    ptr[hh] = (s + 1) % nslots
                hist = ((hist << 8) | resid[p]) & M64
            i = end
            tag = 1
        else:
            if lit_mode == 3:
                mp = CM3_NONE
                if i >= order:
                    q = ptr[h]
                    c = slots[h * nslots + ((q - 1) % nslots)] - 1
                    if 0 <= c < i:
                        mp = resid[c]
                cx2 = -1
                grad = CM3_NONE
                # i > nx, not i >= nx: at i == nx the up-left index is -1,
                # which is the last byte of resid to the encoder and a not-yet
                # decoded zero to the decoder.
                if axis != AXIS_NONE and nx > 1 and i > nx:
                    cx2 = ((resid[i - 1] << 24) | (resid[i - nx] << 16)
                           | (resid[i - nx - 1] << 8) | resid[i - nx + 1])
                    cx2 = (cx2 * 0x9E3779B1) & 0xFFFFFFFF
                    grad = resid[i - 1] + resid[i - nx] - resid[i - nx - 1]
                    grad = 0 if grad < 0 else (255 if grad > 255 else grad)
                if clit:
                    enc.literal(hist, mp, cx2, grad, resid[i])
                else:
                    _lit3_code(lm, enc, hist, shifts, mp, cx2, grad, True, resid[i])
            elif lit_mode == 2:
                _lit2_encode(lm, enc, hist, resid[i], shifts)
            elif lit_mode:
                _lit_encode(lm, enc, hist, resid[i])
            else:
                _encode_symbol(lit, eb, ctx, resid[i])
            if i >= order:
                s = ptr[h]
                slots[h * nslots + s] = i + 1
                ptr[h] = (s + 1) % nslots
            hist = ((hist << 8) | resid[i]) & M64
            i += 1
            tag = 0
    return enc.finish()


def decode_lz(stream: bytes, n: int, nx: int, ny: int,
              order: int = LZ_ORDER_DEFAULT,
              slot_bits: int = LZ_SLOT_BITS, lit_mode: int = 0,
              min_match: int = MIN_MATCH,
              shifts=DEFAULT_SHIFTS, axis: int = AXIS_NONE) -> bytes:
    nslots = 1 << slot_bits
    adapt = lit_mode == LIT_ADAPT
    if adapt:
        lit_mode = 3
    clit = _lit_c_lib() if lit_mode == 3 else None
    if clit is not None and n and hasattr(clit, "moc5_lz_decode"):
        # The whole loop in C: same bytes, and no ctypes call per literal.
        return _CLitDecoder(stream, shifts, adapt).rolz_decode(
            n, nx, ny, order, slot_bits, min_match, axis)
    dec = _CLitDecoder(stream, shifts, adapt) if clit else RangeDecoder(stream)
    db = dec.bit
    lit = ResidualModel()
    lm = ((None if clit else LiteralModel3(adapt)) if lit_mode == 3 else
          LiteralModel2() if lit_mode == 2 else (LiteralModel() if lit_mode else None))
    mm = MatchModel()
    slots = [0] * (LZ_HASH_SIZE * nslots)
    ptr = [0] * LZ_HASH_SIZE
    hmask = (1 << (8 * order)) - 1
    hshift = 64 - LZ_HASH_BITS
    M64 = MASK64
    out = bytearray(n)
    hist = 0
    tag = 0
    i = 0
    while i < n:
        ctx = context_of(out, i, nx, ny)
        h = -1
        base = -1
        matched = False
        if i >= order:
            h = (((hist & hmask) * HASH_MUL) & M64) >> hshift
            base = h * nslots
            matched = bool(db(mm.flag, (tag << 2) | (ctx if ctx < 3 else 3)))
        if matched:
            L = _decode_len(mm, db, tag, min_match)
            j = 0
            for b in range(slot_bits):
                j = (j << 1) | db(mm.idx, tag * slot_bits + b)
            c = slots[base + j] - 1
            if c < 0 or c >= i:
                raise ValueError("corrupt match reference")
            end = i + L
            if end > n:
                end = n
            for p in range(i, end):
                out[p] = out[c + (p - i)]
                if p >= order:
                    hh = (((hist & hmask) * HASH_MUL) & M64) >> hshift
                    s = ptr[hh]
                    slots[hh * nslots + s] = p + 1
                    ptr[hh] = (s + 1) % nslots
                hist = ((hist << 8) | out[p]) & M64
            i = end
            tag = 1
        else:
            if lit_mode == 3:
                mp = CM3_NONE
                if i >= order:
                    q = ptr[h]
                    c = slots[h * nslots + ((q - 1) % nslots)] - 1
                    if 0 <= c < i:
                        mp = out[c]
                cx2 = -1
                grad = CM3_NONE
                if axis != AXIS_NONE and nx > 1 and i > nx:
                    cx2 = ((out[i - 1] << 24) | (out[i - nx] << 16)
                           | (out[i - nx - 1] << 8) | out[i - nx + 1])
                    cx2 = (cx2 * 0x9E3779B1) & 0xFFFFFFFF
                    grad = out[i - 1] + out[i - nx] - out[i - nx - 1]
                    grad = 0 if grad < 0 else (255 if grad > 255 else grad)
                if clit:
                    out[i] = dec.literal(hist, mp, cx2, grad)
                else:
                    out[i] = _lit3_code(lm, dec, hist, shifts, mp, cx2, grad, False)
            elif lit_mode == 2:
                out[i] = _lit2_decode(lm, dec, hist, shifts)
            elif lit_mode:
                out[i] = _lit_decode(lm, dec, hist)
            else:
                out[i] = _decode_symbol(lit, db, ctx)
            if i >= order:
                s = ptr[h]
                slots[h * nslots + s] = i + 1
                ptr[h] = (s + 1) % nslots
            hist = ((hist << 8) | out[i]) & M64
            i += 1
            tag = 0
    if clit:
        dec.close()
    return bytes(out)


def _enc_task(task):
    """One candidate encode, for the worker processes of a parallel grid."""
    resid, gx, gy, od, sb, lm, mm, sh, axis, ctxs = task
    return encode_lz(resid, gx, gy, od, sb, lm, mm, sh, axis=axis, ctxs=ctxs,
                     lazy=False)


def _screen_task(task):
    """Length of one prefix screening encode, for a worker process.

    Used by both `_probe_extra` and `_refine`: each is a batch of independent
    encodes of the same PROBE_BYTES chunk, differing only in candidate.
    """
    chunk, gx, gy, combo, sh, axis, ctxs = task
    return len(encode_lz(chunk, gx, gy, *combo, sh, axis=axis, ctxs=ctxs,
                         lazy=False))


def _shifts_for(lit_mode: int, shift_tries) -> tuple:
    """The mixed literal models search the shift sets; older ones take the default."""
    return shift_tries if lit_mode >= 2 else (DEFAULT_SHIFTS,)


def _lz_search(resid: bytes, choices: bytes, axis: int, n: int, gx: int, gy: int,
               combos, shift_tries, cache: dict | None = None,
               spend: dict | None = None, ctxs=None, jobs: int | None = None,
               par_key=None):
    """Smallest (blob, combo, shift) over `combos`.

    `cache` memoises encodes by candidate, which is how the default and size
    grids are measured for the price of the larger one: every candidate they
    share is encoded once.

    `jobs` (default: the JOBS global, from MOC5_JOBS) > 1 hands the missing
    encodes to worker processes.  A grid is a batch of independent encodes that
    take one bytes object in and return one bytes object, which is the shape
    process parallelism suits; threads would buy nothing, since the pure-Python
    coder and the C literal core both hold the GIL.  Only the *encode* moves:
    the selection loop below still runs in the original order, so a parallel
    grid returns the same container byte for byte.  Below PARALLEL_MIN the
    process hand-off costs more than it saves, so short inputs stay sequential.
    Each call starts and shuts down one pool for its own grid: sharing one across
    a file was measured as a wash and reverted (report Part 34).
    """
    allowed = _screen_keys(resid, axis, n, gx, gy, combos, shift_tries, ctxs, spend)
    specs = []
    for od, sb, lm, mm_len in combos:
        for sh in _shifts_for(lm, shift_tries):
            key = (od, sb, lm, mm_len, sh)
            if allowed is not None and key not in allowed:
                continue
            if cache is None or key not in cache:
                specs.append((key, od, sb, lm, mm_len, sh))
    want = min(JOBS if jobs is None else jobs, len(specs))
    fresh: dict = {}
    if want > 1 and n >= PARALLEL_MIN and len(specs) > 1:
        from concurrent.futures import ProcessPoolExecutor
        t0 = time.perf_counter()
        tasks = [(resid, gx, gy, od, sb, lm, mm, sh, axis, ctxs)
                 for _k, od, sb, lm, mm, sh in specs]
        with ProcessPoolExecutor(max_workers=want) as pool:
            for spec, stream in zip(specs, pool.map(_enc_task, tasks)):
                fresh[spec[0]] = stream
        if spend is not None:
            bucket = PAR_KEY if par_key is None else par_key
            spend[bucket] = spend.get(bucket, 0.0) + time.perf_counter() - t0
    best = None
    for od, sb, lm, mm_len in combos:
        ctrl = SHIFT_FLAG if lm >= 2 else 0
        head = HEADER.pack(MAGIC, 4, axis, od, sb, ctrl + lm * 16 + mm_len, n, gx, gy)
        for sh in _shifts_for(lm, shift_tries):
            key = (od, sb, lm, mm_len, sh)
            if allowed is not None and key not in allowed:
                continue
            blob = cache.get(key) if cache is not None else None
            if blob is None:
                prefix = pack_shifts(sh) if lm >= 2 else b""
                stream = fresh.get(key)
                if stream is not None:
                    blob = head + choices + prefix + stream
                else:
                    t0 = time.perf_counter()
                    blob = head + choices + prefix + encode_lz(
                        resid, gx, gy, od, sb, lm, mm_len, sh, axis=axis,
                        ctxs=ctxs, lazy=False)
                    if spend is not None:
                        combo = (od, sb, lm, mm_len)
                        spend[combo] = spend.get(combo, 0.0) + time.perf_counter() - t0
                if cache is not None:
                    cache[key] = blob
            if best is None or len(blob) < len(best[0]):
                best = (blob, (od, sb, lm, mm_len), sh)
    return best


def _screen_keys(resid, axis, n, gx, gy, combos, shift_tries, ctxs, spend=None):
    """Candidates worth a full-size encode, or None when the file is too short to screen.

    Every (combo, shift) is encoded on the first PROBE_BYTES of the residual,
    which costs a quarter of a full encode on a 256 KiB file; only those within
    PRUNE_SLACK of the best prefix go on to the full encode.  Matches look
    backwards, so a prefix encodes exactly as it would inside the whole file and
    the ranking is the full search's ranking on its first 64 KiB.
    """
    if len(resid) < PRUNE_MIN:
        return None
    keys = [(od, sb, lm, mm, sh) for od, sb, lm, mm in combos
            for sh in _shifts_for(lm, shift_tries)]
    if len(keys) <= 3:
        return None
    t0 = time.perf_counter()
    chunk = resid[:PROBE_BYTES]
    pctx = None if ctxs is None else ctxs[:PROBE_BYTES]
    size = {k: len(encode_lz(chunk, gx, gy, k[0], k[1], k[2], k[3], k[4],
                             axis=axis, ctxs=pctx, lazy=False)) for k in keys}
    best = min(size.values())
    if spend is not None:
        spend[PROBE_KEY] = spend.get(PROBE_KEY, 0.0) + time.perf_counter() - t0
    return {k for k, v in size.items() if v <= best * (1.0 + PRUNE_SLACK)}


def _geometry_prefix_size(data: bytes, axis: int, nx, ny) -> int:
    """Size of the first PROBE_BYTES of `data` under one predictor geometry."""
    n = len(data)
    if axis == AXIS_NONE:
        gx, gy, _ = grid_shape(n)
        choices, chunk = b"", data[:PROBE_BYTES]
    else:
        gx, gy, _ = shape_from(n, nx, ny) if nx else grid_shape(n)
        choices, chunk = residualise(data[:PROBE_BYTES], axis, gx, gy)
    ctxs = _contexts(chunk, gx, gy)
    return len(choices) + len(encode_lz(chunk, gx, gy, *SCREEN_COMBO, LZ_SHIFTS[0],
                                        axis=axis, ctxs=ctxs, lazy=False))


def _probe_extra(resid: bytes, gx: int, gy: int, base, extras, shift_tries,
                 axis: int = AXIS_NONE, ctxs=None, jobs: int | None = None) -> bool:
    """Do the extra candidates win on the first PROBE_BYTES of the residual?

    Matches only look back, so the first PROBE_BYTES of a candidate's stream is
    exactly what encoding that prefix produces: this asks the question the full
    search would answer, for a fraction of the price.  A tie is a skip - the
    extras have to actually win the prefix to earn a full-file search.

    With `jobs` > 1 the encodes go to a pool of their own: one for the base
    candidate and one per (extra, shift) pair, every one of them on the same
    64 KiB prefix and independent of the rest.  Only the prefix's contexts are
    pickled, not the whole file's, and base and extras are still compared by the
    same single `<` in the same order, so the verdict is the serial one.
    """
    chunk = resid[:PROBE_BYTES]
    od, sb, lm, mm, sh = base
    pairs = [(c, s) for c in extras for s in _shifts_for(c[2], shift_tries)]
    want = min(JOBS if jobs is None else jobs, 8)
    if want > 1 and len(resid) >= PARALLEL_MIN and pairs:
        from concurrent.futures import ProcessPoolExecutor
        prefix_ctxs = None if ctxs is None else ctxs[:PROBE_BYTES]
        tasks = [(chunk, gx, gy, (od, sb, lm, mm), sh, axis, prefix_ctxs)]
        tasks += [(chunk, gx, gy, c, s, axis, prefix_ctxs) for c, s in pairs]
        with ProcessPoolExecutor(max_workers=min(want, len(tasks))) as pool:
            lengths = list(pool.map(_screen_task, tasks))
        best_base, best_extra = lengths[0], min(lengths[1:])
    else:
        best_base = _screen_task((chunk, gx, gy, (od, sb, lm, mm), sh, axis, ctxs))
        best_extra = min(_screen_task((chunk, gx, gy, c, s, axis, ctxs))
                         for c, s in pairs)
    return best_extra < best_base


def _refine(resid: bytes, choices: bytes, axis: int, n: int, gx: int, gy: int,
            entry, shift_tries, spend: dict | None = None, key=None, ctxs=None,
            jobs: int | None = None):
    """Improve a grid winner with min_match values and order neighbours it lacks.

    Only one variant per round is full-encoded: the round's candidates are
    screened on the same PROBE_BYTES prefix `_probe_extra` uses, and the winner
    of that prefix has to beat the current stream to be worth the full pass.
    A candidate that loses at full length is discarded, so this can never make
    the output larger; the header carries the winner, so the decoder needs no
    change at all.

    With `jobs` > 1 a round's screening encodes go to a pool of their own: they
    are independent, there are up to seven of them, and each one covers the same
    64 KiB prefix.  Only the prefix contexts are shipped to the workers, not the
    whole file's.  The winner's full encode stays in this process, and the
    candidates are still selected in the original order, so the result is the
    sequential one byte for byte.
    """
    blob, combo, sh, geom = entry
    charge = key if key is not None else (REFINE_KEY, 0)   # one bucket per grid
    od, sb, lm, mm = combo
    if n < PROBE_BYTES:
        return entry
    chunk = resid[:PROBE_BYTES]
    want = min(JOBS if jobs is None else jobs, 8)
    par = want > 1 and n >= PARALLEL_MIN
    best = entry
    for _round in range(REFINE_ROUNDS):
        od, sb2, lm2, mm = best[1]
        variants = [(od, sb2, lm2, m2) for m2 in REFINE_MM if m2 != mm]
        # order 9 is not a configuration: the history is 64 bits and
        # decompress_lz rejects the header.  Screening it was harmless only
        # until it won a prefix; then the stream could not be read back.
        variants += [(od + d, sb2, lm2, mm) for d in REFINE_ORDERS
                     if 1 <= od + d <= LZ_ORDER_MAX]
        combos = [(od, sb2, lm2, mm)] + variants
        t0 = time.perf_counter()
        if par:
            from concurrent.futures import ProcessPoolExecutor
            prefix_ctxs = None if ctxs is None else ctxs[:PROBE_BYTES]
            tasks = [(chunk, gx, gy, c, sh, axis, prefix_ctxs) for c in combos]
            with ProcessPoolExecutor(max_workers=min(want, len(tasks))) as pool:
                lengths = list(pool.map(_screen_task, tasks))
        else:
            lengths = [_screen_task((chunk, gx, gy, c, sh, axis, ctxs))
                       for c in combos]
        base, screen = lengths[0], None
        for c, length in zip(combos[1:], lengths[1:]):
            if length < base and (screen is None or length < screen[0]):
                screen = (length, c)
        improved = False
        if screen is not None:
            od2, sb3, lm3, mm3 = screen[1]
            ctrl = SHIFT_FLAG if lm3 >= 2 else 0
            head = HEADER.pack(MAGIC, 4, axis, od2, sb3, ctrl + lm3 * 16 + mm3,
                               n, gx, gy)
            prefix = pack_shifts(sh) if lm3 >= 2 else b""
            cand = head + choices + prefix + encode_lz(
                resid, gx, gy, od2, sb3, lm3, mm3, sh, axis=axis, ctxs=ctxs,
                lazy=False)
            if len(cand) < len(best[0]):
                best = (cand, screen[1], sh, geom)
                improved = True
        if spend is not None:
            spend[charge] = spend.get(charge, 0.0) + time.perf_counter() - t0
        if not improved:
            break
    return best


def _lazy_entry(resid: bytes, choices: bytes, axis: int, n: int, gx: int, gy: int,
                entry, ctxs=None):
    """Re-encode with lazy parsing when a 64 KiB prefix says it wins.

    Greedy parsing is still better on some files (the holdout CSV grows by
    229 B under lazy), so the choice is measured, not assumed.  The prefix
    costs one encode of at most PROBE_BYTES either way, and the full lazy
    stream is kept only when it is smaller than the greedy one, so a file can
    never ship larger because of this.
    """
    blob, combo, sh, geom = entry
    od, sb, lm, mm = combo
    if n > LAZY_FULL_MAX:
        # A second full pass on a large file is not free, so above the limit the
        # 64 KiB prefix decides whether to pay for it.
        cut = PROBE_BYTES if n > PROBE_BYTES else n
        chunk = resid[:cut]
        pctx = None if ctxs is None else ctxs[:cut]
        greedy = len(encode_lz(chunk, gx, gy, od, sb, lm, mm, sh, axis=axis,
                               ctxs=pctx, lazy=False))
        lazy = len(encode_lz(chunk, gx, gy, od, sb, lm, mm, sh, axis=axis,
                             ctxs=pctx, lazy=True))
        if lazy >= greedy:
            return entry
    ctrl = SHIFT_FLAG if lm >= 2 else 0
    head = HEADER.pack(MAGIC, 4, axis, od, sb, ctrl + lm * 16 + mm, n, gx, gy)
    prefix = pack_shifts(sh) if lm >= 2 else b""
    cand = head + choices + prefix + encode_lz(resid, gx, gy, od, sb, lm, mm, sh,
                                               axis=axis, ctxs=ctxs, lazy=True)
    return (cand, combo, sh, geom) if len(cand) < len(blob) else entry


def lz_best(data: bytes, axis: int = AXIS_NONE, nx: int | None = None,
            ny: int | None = None, grids=(LZ_COMBOS, LZ_COMBOS_SIZE),
            level: int = 9, shifts=None, spend: dict | None = None,
            gate: dict | None = None, refine: bool = True, jobs: int | None = None):
    """Best entry of each grid in `grids`, for one predictor geometry.

    Returns [(blob, combo, shift, (axis, gx, gy))] in the order of `grids`.
    A grid that only adds candidates to an earlier one is probed first (see
    `_probe_extra`): if its extras lose the PROBE_BYTES prefix it gets the
    earlier grid's entry, container and all.  `gate` carries that one verdict
    ({"keep": bool}) across a file's geometries, so the prefix is paid for once.

    With `refine`, each grid's winner is then improved by `_refine`, which
    searches min_match values and order neighbours the grid does not carry.
    Pass `refine=False` to measure the grid alone.
    """
    n = len(data)
    if axis == AXIS_NONE:
        gx, gy, _ = grid_shape(n)
        choices, resid = b"", data
    else:
        gx, gy, _ = shape_from(n, nx, ny) if nx else grid_shape(n)
        choices, resid = residualise(data, axis, gx, gy)
    shift_tries = tuple(shifts) if shifts else LZ_SHIFTS
    ctxs = _contexts(resid, gx, gy)      # once per file, not once per candidate
    cache: dict = {}
    geom = (axis, gx, gy)
    verdict = None if gate is None else gate.get("keep")
    out = [_lz_search(resid, choices, axis, n, gx, gy, grids[0], shift_tries, cache,
                      spend, ctxs, jobs, (PAR_KEY, 0)) + (geom,)]
    for gi, combos in enumerate(grids[1:], 1):
        extras = tuple(c for c in combos if c not in grids[0])
        if extras and verdict is None:      # decide before paying, not after
            if n < PROBE_BYTES:
                verdict = True              # too short to say anything about
            else:
                blob, combo, sh, _g = out[0]
                t0 = time.perf_counter()
                verdict = _probe_extra(resid, gx, gy, combo + (sh,), extras,
                                       shift_tries, axis=axis, ctxs=ctxs, jobs=jobs)
                if spend is not None:
                    spend[PROBE_KEY] = spend.get(PROBE_KEY, 0.0) + time.perf_counter() - t0
            if gate is not None:
                gate["keep"] = verdict
        out.append(out[0] if extras and not verdict else
                   _lz_search(resid, choices, axis, n, gx, gy, combos, shift_tries,
                              cache, spend, ctxs, jobs, (PAR_KEY, gi)) + (geom,))
    if not refine:
        return [_lazy_entry(resid, choices, axis, n, gx, gy, e, ctxs)
                for e in out]
    refined: list = []
    for i, entry in enumerate(out):
        nested = i > 0 and set(grids[i - 1]) <= set(grids[i])
        if i and entry[0] is out[0][0]:      # skipped grid: ships grid 0's container
            refined.append(refined[0])
            continue
        if nested and len(refined[i - 1][0]) <= len(entry[0]):
            # A containing grid refines from whichever candidate is already
            # smaller: on table.csv the default grid's refined 3/4/3/8 (17 087)
            # beats the size grid's own winner (18 721), and re-refining that
            # loser cost 89 s to find nothing.
            refined.append(refined[i - 1])
            continue
        refined.append(_refine(resid, choices, axis, n, gx, gy, entry,
                               shift_tries, spend, (REFINE_KEY, i), ctxs, jobs))
    return [_lazy_entry(resid, choices, axis, n, gx, gy, e, ctxs)
            for e in refined]


def compress_lz(data: bytes, axis: int = 4, nx: int | None = None,
                ny: int | None = None, level: int = 9, fallback: bool = True,
                order: int = LZ_ORDER_DEFAULT,
                orders: tuple[int, ...] | None = None,
                combos: tuple[tuple[int, int], ...] | None = None,
                shifts: tuple[tuple[int, int, int, int], ...] | None = None) -> bytes:
    n = len(data)
    plain = HEADER.pack(MAGIC, 2, 0, 0, 0, 0, n, 0, 0) + zlib.compress(data, level)
    if fallback and len(plain) >= n + HEADER.size:
        return plain                # deflate took nothing out: nothing else will
    if axis == AXIS_NONE:
        gx, gy, _ = grid_shape(n)
        choices, resid = b"", data
    else:
        gx, gy, _ = shape_from(n, nx, ny) if nx else grid_shape(n)
        choices, resid = residualise(data, axis, gx, gy)
    tries = tuple(combos) if combos else (
        tuple((od, LZ_SLOT_BITS, 0, MIN_MATCH) for od in orders) if orders
        else ((order, LZ_SLOT_BITS, 0, MIN_MATCH),))
    shift_tries = tuple(shifts) if shifts else LZ_SHIFTS
    blob, combo, sh = _lz_search(resid, choices, axis, n, gx, gy, tries,
                                 shift_tries)
    best = _lazy_entry(resid, choices, axis, n, gx, gy,
                       (blob, combo, sh, (axis, gx, gy)), None)[0]
    if not fallback:
        return best
    return pick_container(data, best, level)[0]


TABLE_MODE = 6       # a MOC5 container of a column-major transform of a CSV (moc5_tab)
DELTA_MODE = 8       # a MOC5 container of a 1-D delta of the data, MOC inside (Part 68)


# Cheap first (Part 67): the page's phase one.  Deflate, Brotli, LZMA, the delta
# and column filters and the table transform all need no search, so they answer
# in about a second even on 32 KiB.  The page shows this container at once, then
# runs `ship_best` in the background and keeps whichever is smaller; every cheap
# candidate is also a candidate of `ship_best`, so the search result can only
# replace the cheap one when it is smaller.
DELTA_MIN = 1 << 16     # the delta candidate starts here: below it the pass costs more than it finds


def _delta_hint(data: bytes) -> bool:
    """Is a 1-D delta likely to read better than the raw bytes?

    A byte histogram says nothing about order, so this compares the entropy of
    the raw bytes and of their deltas on a 64 KiB sample.  Volume and raster
    data answer "yes" by a wide margin (the delta of a smooth row is small);
    text answers "no", because neighbouring letters are not near each other.
    A wrong "no" costs bytes on one file, never speed, and a wrong "yes" costs
    one candidate's encode.
    """
    sample = data[:1 << 16]
    raw = [0] * 256
    dif = [0] * 256
    prev = 0
    for byte in sample:
        raw[byte] += 1
        dif[(byte - prev) & 0xFF] += 1
        prev = byte
    n = len(sample)

    def entropy(counts):
        total = 0.0
        for c in counts:
            if c:
                p = c / n
                total -= p * math.log2(p)
        return total

    return entropy(dif) + 0.25 < entropy(raw)


def moc_only(data: bytes, top: int = 1, grids=None, level: int = 9,
             fast: bool = False, jobs: int | None = None, **kw):
    """The production encoder: the smallest container MOC makes by itself.

    This is the one function a shipped file comes from (Part 71): the page, the
    launcher and the block stream all call it or the range coder it sits on.
    It cannot call deflate, Brotli or LZMA, so no file is ever handed off to
    another compressor when MOC struggles.

    Candidates: the search over the bytes, the search over a narrow 1-D delta
    of them (only from 64 KiB up, and only when `_delta_hint` says the delta
    reads better), the search over a column-major table transform, and the
    stored form.  Every one is a MOC5 container that MOC's own codec fills, so
    the page has one method to show and one container to save (Part 68).
    Returns (blob, tag, entry), `entry` being the plain search's own entry.
    """
    import moc5_tab
    grids = grids if grids is not None else (LZ_COMBOS,)
    args = dict(level=level, fast=fast, **kw)
    if jobs is not None:
        args["jobs"] = jobs
    entry = lz_best_file(data, top, grids, **args)[0]
    best, tag = stored_blob(data), PICK_STORED
    if entry is not None and len(entry[0]) < len(best):
        best, tag = entry[0], PICK_SEARCH
    if (entry is not None and len(data) >= DELTA_MIN
            and _delta_hint(data)):
        delta = delta1_encode(data)
        inner = lz_best(delta, AXIS_NONE, grids=((entry[1],),), level=level,
                        jobs=jobs)[0]
        wrapped = HEADER.pack(MAGIC, DELTA_MODE, 0, 0, 0, 0, len(data), 0, 0) + inner[0]
        if len(wrapped) < len(best):
            best, tag = wrapped, "delta+search"
    t = moc5_tab.encode(data)
    if t is not None:
        inner_entry = lz_best_file(t, top, grids, **args)[0]
        if inner_entry is not None:
            wrapped = HEADER.pack(MAGIC, TABLE_MODE, 0, 0, 0, 0, len(data), 0,
                                  0) + inner_entry[0]
            if len(wrapped) < len(best):
                best, tag = wrapped, "table"
    return best, tag, entry


def production(data: bytes, effort: str = "search", top: int = 1, grids=None,
               level: int = 9, fast: bool = False,
               jobs: int | None = None) -> tuple[bytes, str]:
    """The one encoder a shipped file comes from (Part 71).

    `effort` "search" runs `moc_only`: the full search, the 1-D delta, the table
    transform, the stored form.  "fast" runs the range coder over
    `PROD_RC_AXES`, about a second per MiB, which is what a large file can pay.
    Both are MOC's own codec.  Nothing here can reach deflate, Brotli or LZMA,
    so a file MOC cannot shrink is stored, never handed to another compressor.
    Returns (blob, tag).
    """
    if effort not in ("fast", "search"):
        raise ValueError(f"unknown effort {effort!r}")
    if effort == "fast":
        best = None
        for axis in PROD_RC_AXES:
            blob = compress_rc(data, axis, fallback=False)
            if best is None or len(blob) < len(best):
                best = blob
        return best, "range coder"
    blob, tag, _entry = moc_only(data, top, grids, level=level, fast=fast,
                                jobs=jobs)
    return blob, tag


def cheap_best(data: bytes, level: int = 9) -> tuple[bytes, str]:
    """Comparison path: the best cheap container, competitors included.

    Benchmark only: `pick_container` may answer with deflate, Brotli or LZMA, so
    nothing a user keeps should come from here (Part 71).  Production is
    `moc_only`.


    Same candidates `pick_container` offers (deflate, Brotli, stored, the delta
    and column filters) plus the column-major table transform, which also runs
    without the search here.  The page shows this result first, then replaces it
    with the search's container when that one is smaller (Part 67).
    """
    import moc5_tab
    blob, tag = pick_container(data, None, level)
    t = moc5_tab.encode(data)
    if t is not None:
        inner, _ = pick_container(t, None, level)
        wrapped = HEADER.pack(MAGIC, TABLE_MODE, 0, 0, 0, 0, len(data), 0, 0) + inner
        if len(wrapped) < len(blob):
            blob, tag = wrapped, "table"
    return blob, tag


def ship_best(data: bytes, top: int = 1, grids=None, level: int = 9,
              fast: bool = False, jobs: int | None = None, **kw):
    """Comparison path: the smallest of MOC and the outside compressors.

    Benchmark only.  It can ship deflate, Brotli or LZMA through
    `pick_container`, which is exactly what a production file must not do, so it
    stays for the comparison boards and never for a user's download (Part 71).


    Candidates: the search over `data`, deflate, brotli (when installed), the
    stored form, and, for rectangular comma-separated text, the search over its
    column-major transform (moc5_tab).  Returns (blob, tag, entry) where `entry`
    is the search's own entry for `data` (None when it was skipped).

    Every candidate of `cheap_best` is one of these, so this container is never
    larger than the cheap one; the page runs `cheap_best` first for speed and
    replaces its answer only when this is smaller (Part 67).
    """
    import moc5_tab
    grids = grids if grids is not None else (LZ_COMBOS,)
    args = dict(level=level, fast=fast, **kw)
    if jobs is not None:
        args["jobs"] = jobs
    entry = lz_best_file(data, top, grids, **args)[0]
    blob, tag = pick_container(data, None if entry is None else entry[0], level)
    t = moc5_tab.encode(data)
    if t is not None:
        inner_entry = lz_best_file(t, top, grids, **args)[0]
        inner, _ = pick_container(t, None if inner_entry is None else inner_entry[0], level)
        wrapped = HEADER.pack(MAGIC, TABLE_MODE, 0, 0, 0, 0, len(data), 0, 0) + inner
        if len(wrapped) < len(blob):
            blob, tag = wrapped, "table"
    return blob, tag, entry


def decompress_lz(blob: bytes) -> bytes:
    if blob[:1] == bytes([STORED_TAG]):
        return blob[1:]
    if len(blob) < HEADER.size:
        raise ValueError("truncated container")
    magic, mode, axis, order, slot_bits, packed, n, gx, gy = HEADER.unpack_from(blob, 0)
    has_shifts = bool(packed & SHIFT_FLAG)
    packed &= ~SHIFT_FLAG
    lit_mode = packed // 16
    min_match = packed % 16
    if magic != MAGIC:
        raise ValueError("not a MOC5 container")
    if n > MAX_DECLARED:
        raise ValueError(f"container declares {n} bytes, over the {MAX_DECLARED} limit")
    if mode == DELTA_MODE:
        inner = blob[HEADER.size:]
        if inner[:4] == MAGIC and inner[4:5] == bytes([DELTA_MODE]):
            raise ValueError("nested delta containers are not allowed")
        out = delta1_decode(decompress_lz(inner))
        if len(out) != n:
            raise ValueError(f"decoded {len(out)} bytes, expected {n}")
        return out
    if mode == TABLE_MODE:
        import moc5_tab
        inner = blob[HEADER.size:]
        if inner[:4] == MAGIC and inner[4:5] == bytes([TABLE_MODE]):
            raise ValueError("nested table containers are not allowed")
        return moc5_tab.decode(decompress_lz(inner), n)
    if mode == 2:
        out = inflate_bounded(blob[HEADER.size:], n)
        if len(out) != n:
            raise ValueError(f"decoded {len(out)} bytes, expected {n}")
        return out
    if mode == BROTLI_MODE:
        return brotli_decode(blob[HEADER.size:], n)
    if n == 0:
        return b""
    if mode in (3, 4):
        # the header sizes the tables the decoder allocates, so check it first
        if axis not in (0, 1, 2, 3, 4, 5, AXIS_NONE):
            raise ValueError(f"bad axis {axis} in container header")
        if order > 8:
            raise ValueError(f"bad context order {order} in container header")
        if mode == 4 and (slot_bits > 8 or lit_mode > LIT_ADAPT):
            raise ValueError("bad match or literal parameters in container header")
        if gx < 1 or gy < 1:
            raise ValueError("bad geometry in container header")
    skip = -(-n // BLOCK) if axis == 5 else 0
    choices = blob[HEADER.size:HEADER.size + skip]
    body = blob[HEADER.size + skip:]
    if mode == 3:
        resid = decode_residuals(body, n, gx, gy, order)
    elif mode == 4:
        if lit_mode >= 2:
            if not has_shifts:
                raise ValueError(
                    "literal model 2 or 3 without a shift block: this blob "
                    "predates per-file shifts and cannot be decoded - recompress it")
            resid = decode_lz(body[2:], n, gx, gy, order, slot_bits, lit_mode,
                              min_match, unpack_shifts(body[:2]), axis=axis)
        else:
            resid = decode_lz(body, n, gx, gy, order, slot_bits, lit_mode, min_match,
                              axis=axis)
    else:                          # modes 0 and 1: a volumetric container
        from moc5_volume import decompress as decompress_volume
        return decompress_volume(blob)
    out = restore(resid, axis, gx, gy, choices)
    if len(out) != n:
        raise ValueError(f"decoded {len(out)} bytes, expected {n}")
    return out


# --------------------------------------------------------------------------
# checks
# --------------------------------------------------------------------------
def selfcheck() -> None:
    import random
    rng = random.Random(2026)
    for trial in range(60):
        n = rng.choice([0, 1, 2, 3, 5, 17, 255, 1024, 4096])
        nx = max(1, min(n, rng.choice([1, 2, 3, 7, 16, 64]))) if n else 1
        ny = max(1, -(-n // nx))
        kind = trial % 4
        if kind == 0:
            data = bytes(rng.randrange(256) for _ in range(n))
        elif kind == 1:
            data = bytes(min(255, int(rng.gauss(0, 3))) & 0xFF for _ in range(n))
        elif kind == 2:
            data = bytes(0 for _ in range(n))
        else:
            data = bytes(rng.choice([0, 0, 0, 1, 255, 128, 7]) for _ in range(n))
        for order in (0, 4, 8):
            stream = encode_residuals(data, nx, ny, order)
            if decode_residuals(stream, n, nx, ny, order) != data:
                raise SystemExit(f"coder round trip FAILED: n={n} nx={nx} "
                                 f"kind={kind} order={order}")
    print("coder round trip OK: 60 random residual streams x order 0/4/8")

    samples = [b"", b"z", b"abc" * 900, bytes(range(256)) * 12,
               os.urandom(3000), b"volumetric residual coding " * 400]
    axes = [0, 1, 2, 3, 4, 5, AXIS_NONE]
    for data in samples:
        shapes = candidate_shapes(len(data))[:4] or [(1, 1)]
        for axis in axes:
            for gx, gy in shapes:
                for order in (0, 8):
                    blob = compress_rc(data, axis, gx, gy, fallback=False,
                                       order=order)
                    if decompress_rc(blob) != data:
                        raise SystemExit(
                            f"container round trip FAILED: n={len(data)} axis={axis} "
                            f"shape={gx}x{gy} order={order}")
    print(f"container round trip OK: {len(samples)} samples x {len(axes)} axes "
          f"x 4 shapes x order 0/8")

    # ROLZ layer: same residual streams, plus literal repetitive inputs
    lz_samples = list(samples) + [b"abcabcabc" * 2000, (b"x" * 5000),
                                  bytes(range(64)) * 300]
    for data in lz_samples:
        for order, slot_bits, lit_mode, min_match in LZ_COMBOS:
            for axis in (0, 3, 4, 5, AXIS_NONE):
                for gx, gy in (candidate_shapes(len(data))[:2] or [(1, 1)]):
                    blob = compress_lz(data, axis, gx, gy, fallback=False,
                                       combos=((order, slot_bits, lit_mode, min_match),))
                    if decompress_lz(blob) != data:
                        raise SystemExit(
                            f"ROLZ round trip FAILED: n={len(data)} axis={axis} "
                            f"shape={gx}x{gy} order={order} slots={1 << slot_bits} "
                            f"lit={lit_mode} min_match={min_match}")
    print(f"ROLZ round trip OK: {len(lz_samples)} samples x {len(LZ_COMBOS)} "
          f"(context, candidate-set) combos x 5 axes x 2 shapes")


# --------------------------------------------------------------------------
# benchmark
# --------------------------------------------------------------------------
def rank_predictors(data: bytes):
    """Cheap proxy ranking: score configurations with the deflate pipeline."""
    scored = []
    for gx, gy in candidate_shapes(len(data)):
        for axis in range(6):
            size = len(deflate_pipeline(data, "delta", axis=axis, nx=gx, ny=gy,
                                        fallback=False))
            scored.append((size, axis, gx, gy))
    scored.sort()
    return scored


def bench(files, level: int = 9, top: int = 1) -> None:
    print(f"level={level}  predictor chosen by deflate proxy (top {top}) + raw bytes; "
          f"rc context length chosen per file from {ORDERS_TRIED}")
    print("sizes are containers including the 24 byte header; the plain-deflate "
          "fallback is applied to both pipelines\n")
    head = (f"{'file':<14}{'bytes':>9}{'zlib':>8}{'lzma':>8}{'pred+deflate':>13}"
            f"{'rc N=0':>8}{'rc auto':>9}{'N':>3}{'axis':>6}{'shape':>10}"
            f"{'vs defl':>9}{'vs zlib':>9}")
    print(head)
    print("-" * len(head))
    tot = {"raw": 0, "zlib": 0, "lzma": 0, "df": 0, "loc": 0, "rc": 0}
    for path in files:
        data = open(path, "rb").read()
        n = len(data)
        zl = len(zlib.compress(data, level))
        lz = len(lzma.compress(data))
        ranked = rank_predictors(data)

        df_x = len(deflate_pipeline(data, "delta", axis=ranked[0][1], nx=ranked[0][2],
                                    ny=ranked[0][3], level=level, fallback=False))
        best_df = min(df_x, zl + HEADER.size)

        best_rc = None
        for _s, axis, gx, gy in ranked[:top]:
            blob = compress_rc(data, axis, gx, gy, level=level, fallback=False,
                               orders=ORDERS_TRIED)
            if best_rc is None or len(blob) < best_rc[0]:
                best_rc = (len(blob), axis, (gx, gy), blob)
        raw_blob = compress_rc(data, AXIS_NONE, level=level, fallback=False,
                               orders=ORDERS_TRIED)
        if len(raw_blob) < best_rc[0]:
            best_rc = (len(raw_blob), AXIS_NONE, grid_shape(n)[:2], raw_blob)

        chosen_order = HEADER.unpack_from(best_rc[3], 0)[3]
        local = compress_rc(data, best_rc[1], best_rc[2][0], best_rc[2][1],
                            level=level, fallback=False, order=0)
        shipped = min(best_rc[0], zl + HEADER.size)
        shipped_local = min(len(local), zl + HEADER.size)
        ok = decompress_rc(best_rc[3]) == data
        tot["raw"] += n
        tot["zlib"] += zl
        tot["lzma"] += lz
        tot["df"] += best_df
        tot["loc"] += shipped_local
        tot["rc"] += shipped
        axis_txt = "raw" if best_rc[1] == AXIS_NONE else AXES[best_rc[1]]
        shape_txt = f"{best_rc[2][0]}x{best_rc[2][1]}"
        print(f"{os.path.basename(path):<14}{n:>9}{zl:>8}{lz:>8}{best_df:>13}"
              f"{shipped_local:>8}{shipped:>9}{chosen_order:>3}{axis_txt:>6}{shape_txt:>10}"
              f"{100.0 * (1 - shipped / best_df):>8.1f}%"
              f"{100.0 * (1 - shipped / zl):>8.1f}%"
              f"  roundtrip={'ok' if ok else 'FAIL'}")
        if not ok:
            raise SystemExit(f"ROUND TRIP FAILED for {path}")
    print("-" * len(head))
    print(f"{'TOTAL':<14}{tot['raw']:>9}{tot['zlib']:>8}{tot['lzma']:>8}{tot['df']:>13}"
          f"{tot['loc']:>8}{tot['rc']:>9}{'':>3}{'':>6}{'':>10}"
          f"{100.0 * (1 - tot['rc'] / tot['df']):>8.1f}%"
          f"{100.0 * (1 - tot['rc'] / tot['zlib']):>8.1f}%")
    print(f"\nreference: lzma (xz container) total {tot['lzma']} bytes; "
          f"rc+predict total {tot['rc']} bytes "
          f"({100.0 * (1 - tot['rc'] / tot['lzma']):+.1f}% vs lzma)")


GRID_MODES = (("default", LZ_COMBOS), ("size", LZ_COMBOS_SIZE),
              ("full", LZ_COMBOS_FULL))
GRIDS = {"default": (LZ_COMBOS,), "size": (LZ_COMBOS_SIZE,),
         "full": (LZ_COMBOS_FULL,)}


def best_time(fn, repeat: int = 3):
    """(seconds, result) of the fastest of `repeat` calls of `fn`."""
    secs, out = float("inf"), None
    for _ in range(repeat):
        t0 = time.perf_counter()
        out = fn()
        secs = min(secs, time.perf_counter() - t0)
    return secs, out


def lz_best_file(data: bytes, top: int = 1, grids=(LZ_COMBOS, LZ_COMBOS_SIZE),
                 level: int = 9, spend: dict | None = None,
                 ranked: list | None = None, jobs: int | None = None,
                 fast: bool = False):
    """Best entry of each grid in `grids`, over the top-ranked geometry and raw bytes.

    Returns `None` for every grid when `incompressible(data)`: no candidate is
    tried, and the caller ships the deflate fallback it would have chosen anyway.
    `fast` adds the second gate, `not_worth_searching(data)`: already-packed
    files skip the search too, at the cost of the last 1-2 % the search would
    have found on them (Part 40).
    `ranked` hands in an existing `rank_predictors` result, so a caller that has
    already ranked the file does not pay for the proxy sweep a second time.
    With `jobs` > 1 each grid hands its own encodes to a pool of workers.
    """
    if incompressible(data) or (fast and not_worth_searching(data)):
        return [None] * len(grids)
    if ranked is None:
        ranked = rank_predictors(data)
    geoms = [(axis, gx, gy) for _s, axis, gx, gy in ranked[:top]]
    geoms.append((AXIS_NONE, None, None))
    if len(data) >= PRUNE_MIN and len(geoms) > 1:
        # A geometry that loses the first 64 KiB by more than PRUNE_SLACK does not
        # win the file: drop it before it costs a whole grid of full encodes.
        t0 = time.perf_counter()
        sizes = [_geometry_prefix_size(data, a, x, y) for a, x, y in geoms]
        keep = min(sizes) * (1.0 + PRUNE_SLACK)
        geoms = [g for g, z in zip(geoms, sizes) if z <= keep]
        if spend is not None:
            spend[PROBE_KEY] = spend.get(PROBE_KEY, 0.0) + time.perf_counter() - t0
    best = [None] * len(grids)
    gate: dict = {}             # filled with "keep" by the first geometry probed
    for axis, gx, gy in geoms:
        for i, entry in enumerate(lz_best(data, axis, gx, gy, grids, level=level,
                                          spend=spend, gate=gate, jobs=jobs)):
            if best[i] is None or len(entry[0]) < len(best[i][0]):
                best[i] = entry
    return best


def lzbench(files, level: int = 9, top: int = 1, grid: str = "both") -> None:
    modes = ([m for m in GRID_MODES if m[0] in ("default", "size")]
             if grid == "both" else [m for m in GRID_MODES if m[0] == grid])
    grids = [c for _name, c in modes]
    print(f"level={level}  predictor geometry (top {top} ranked + raw bytes) and "
          f"(N, candidates, literal model) are chosen per file")
    print(f"grid default = {len(LZ_COMBOS)} candidates (LZ_COMBOS), what compression "
          f"ships; size = {len(LZ_COMBOS_SIZE)} (LZ_COMBOS_SIZE); "
          f"full = {len(LZ_COMBOS_FULL)} (LZ_COMBOS_FULL, the pre-Part-32 default)")
    print("literal model 0 = residual magnitude, 1 = order-N byte context model, "
          "2 = mixed contexts + APM, 3 = nine contexts + two mixer layers + LZP; "
          "shifts (counter, apm1, apm2, mix) are stored per file")
    print("sizes include the 24 byte header; a pipeline that would lose falls back to deflate")
    print("a '-' configuration, or 0 sd of search, means the input was incompressible "
          "by deflate -1: the search was skipped")
    print("enc s is the time spent encoding this grid's candidates; ranking and the deflate "
          "proxy are per file, not per grid")
    if JOBS > 1:
        print(f"search runs on {JOBS} worker processes (--jobs); enc s is wall time, "
              f"and the container is unchanged")
    print("dec MB/s is the fastest of three decodes of the container that actually ships\n")
    head = (f"{'file':<14}{'grid':>8}{'bytes':>9}{'zlib':>8}{'lzma':>8}{'pred+deflate':>13}"
            f"{'rolz':>9}{'enc s':>7}{'dec MB/s':>9}{'N/K/L/M':>9}{'shifts':>12}{'axis':>6}"
            f"{'shape':>10}{'vs defl':>9}{'vs lzma':>9}")
    print(head)
    print("-" * len(head))
    tot = {name: {"raw": 0, "zlib": 0, "lzma": 0, "df": 0, "lz": 0, "dec_sec": 0.0,
                  "enc_sec": 0.0}
           for name, _c in modes}
    rows = []
    for path in files:
        data = open(path, "rb").read()
        n = len(data)
        zblob = zlib.compress(data, level)
        zl, lz = len(zblob), len(lzma.compress(data))
        ranked = rank_predictors(data)
        best_df = min(len(deflate_pipeline(data, "delta", axis=ranked[0][1],
                                          nx=ranked[0][2], ny=ranked[0][3],
                                          level=level, fallback=False)),
                      zl + HEADER.size)

        plain = None            # only built when a mode loses to deflate
        previous, previous_secs, previous_ok = None, 0.0, True
        seen = {}
        spend: dict = {}
        for gi, ((name, combos), entry) in enumerate(zip(
                modes, lz_best_file(data, top, grids, level=level, spend=spend,
                                    ranked=ranked))):
            if entry is None:               # incompressible: no candidate was tried
                od = sb = lit = mm = 0
                sh, ax, gx, gy = (), AXIS_NONE, 0, 0
                blob = None
            else:
                blob, (od, sb, lit, mm), sh, (ax, gx, gy) = entry
            if blob is None or len(blob) > zl + HEADER.size:
                if plain is None:
                    plain = HEADER.pack(MAGIC, 2, 0, 0, 0, 0, n, 0, 0) + zblob
                shipped, container = zl + HEADER.size, plain
            else:
                shipped, container = len(blob), blob
            if container != previous:       # the two grids usually ship the same bytes
                previous_secs, out = best_time(lambda: decompress_lz(container))
                previous, previous_ok = container, out == data
            dec = n / previous_secs / 1e6
            enc = sum(dt for combo, dt in spend.items()
                      if isinstance(combo, tuple) and len(combo) == 4 and combo in combos)
            enc += spend.get((REFINE_KEY, gi), 0.0)
            enc += spend.get((PAR_KEY, gi), 0.0)
            if any(c not in LZ_COMBOS for c in combos):     # probe serves the extra grid
                enc += spend.get(PROBE_KEY, 0.0)

            seen[name] = (shipped, previous_secs)
            t = tot[name]
            t["enc_sec"] += enc
            t["raw"] += n
            t["zlib"] += zl
            t["lzma"] += lz
            t["df"] += best_df
            t["lz"] += shipped
            t["dec_sec"] += previous_secs
            print(f"{os.path.basename(path):<14}{name:>8}{n:>9}{zl:>8}{lz:>8}{best_df:>13}"
                  f"{shipped:>9}{enc:>7.1f}{dec:>9.2f}"
                  f"{(f'{od}/{1 << sb}/{lit}/{mm}' if od else '-'):>9}"
                  f"{('/'.join(str(v) for v in sh) if lit >= 2 else '-'):>12}"
                  f"{('- ' if not od else ('raw' if ax == AXIS_NONE else AXES[ax])):>6}"
                  f"{(f'{gx}x{gy}' if gx else '-'):>10}"
                  f"{100.0 * (1 - shipped / best_df):>8.1f}%"
                  f"{100.0 * (1 - shipped / lz):>8.1f}%"
                  f"  roundtrip={'ok' if previous_ok else 'FAIL'}", flush=True)
            if not previous_ok:
                raise SystemExit(f"ROUND TRIP FAILED for {path} [{name}]")
        rows.append((os.path.basename(path), n, seen))
    print("-" * len(head))
    for name, _c in modes:
        t = tot[name]
        print(f"{'TOTAL':<14}{name:>8}{t['raw']:>9}{t['zlib']:>8}{t['lzma']:>8}{t['df']:>13}"
              f"{t['lz']:>9}{t['enc_sec']:>7.0f}{t['raw'] / t['dec_sec'] / 1e6:>9.2f}"
              f"{'':>9}{'':>12}{'':>6}{'':>10}"
              f"{100.0 * (1 - t['lz'] / t['df']):>8.1f}%"
              f"{100.0 * (1 - t['lz'] / t['lzma']):>8.1f}%")
    if len(modes) != 2:
        return
    dname, sname = (nm for nm, _c in modes)
    a, b = tot[dname], tot[sname]
    print(f"\nsearch: {a['enc_sec']:.0f} s of candidate encoding for the default grid, "
          f"{b['enc_sec']:.0f} s for the size grid "
          f"({100.0 * (b['enc_sec'] / a['enc_sec'] - 1):+.0f} % for its extra candidates)")
    moved = [(f, n, r) for f, n, r in rows if r[dname][0] != r[sname][0]]
    if not moved:
        print("\nsize mode changes nothing on these files: both grids pick the same "
              "containers, so there is no size/decode trade to report")
        return
    t0 = sum(r[dname][1] for _f, _n, r in moved)
    t1 = sum(r[sname][1] for _f, _n, r in moved)
    print(f"\nsize mode saves {a['lz'] - b['lz']} bytes "
          f"({100.0 * (a['lz'] - b['lz']) / a['lz']:.1f} %); on the {len(moved)} file(s) "
          f"it changes, decode time goes up {100.0 * (t1 / t0 - 1):+.0f} % (corpus-wide "
          f"only {100.0 * (b['dec_sec'] / a['dec_sec'] - 1):+.0f} %, the other files are "
          f"identical)")
    for fname, n, r in moved:
        (s0, q0), (s1, q1) = (r[nm] for nm, _c in modes)
        print(f"  {fname:<14}{s0:>9} -> {s1:<9}({s1 - s0:+d} B, "
              f"{100.0 * (s1 - s0) / s0:+.1f} %)   decode {n / q0 / 1e6:.2f} -> "
              f"{n / q1 / 1e6:.2f} MB/s ({q1 / q0:.2f}x slower)")


def main(argv: list[str]) -> int:
    from moc5_volume import build_corpus

    ap = argparse.ArgumentParser(description="MOC 5.0 adaptive-context residual coder")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("selfcheck")

    b = sub.add_parser("bench")
    b.add_argument("--corpus", default="corpus")
    b.add_argument("--level", type=int, default=9)
    b.add_argument("--top", type=int, default=1)
    b.add_argument("files", nargs="*")

    lb = sub.add_parser("lzbench")
    lb.add_argument("--corpus", default="corpus")
    lb.add_argument("--level", type=int, default=9)
    lb.add_argument("--top", type=int, default=1)
    lb.add_argument("--grid", choices=("both", "default", "size", "full"),
                    default="both",
                    help="candidate grid: the default 6, the size-mode 12, the "
                         "pre-Part-32 8 (literal model 2 included), or both")
    lb.add_argument("--jobs", type=int, default=None,
                    help="worker processes for the candidate search (default MOC5_JOBS, or 1)")
    lb.add_argument("files", nargs="*")

    c = sub.add_parser("compress")
    c.add_argument("src")
    c.add_argument("dst")
    c.add_argument("--grid", choices=("default", "size", "full"), default="default",
                   help="candidate grid: the default 6 (what ships), the 12 of size "
                        "mode, or the full 8 with literal model 2")
    c.add_argument("--top", type=int, default=1,
                   help="ranked predictor geometries to try, plus the raw bytes")
    c.add_argument("--level", type=int, default=9,
                   help="deflate level of the fallback container")
    c.add_argument("--jobs", type=int, default=None,
                   help="worker processes for the candidate search (default MOC5_JOBS, or 1)")
    c.add_argument("--fast", action="store_true",
                   help="skip the search when deflate level 1 takes less than "
                        "%d %% of the file (packed formats); the container is then "
                        "the deflate fallback, at most 1-2 %% larger (Part 40)"
                        % int(FAST_GAIN * 100))
    d = sub.add_parser("decompress")
    d.add_argument("src")
    d.add_argument("dst")

    args = ap.parse_args(argv)
    if getattr(args, "jobs", None):
        globals()["JOBS"] = max(1, args.jobs)
    if args.cmd == "selfcheck":
        selfcheck()
    elif args.cmd == "bench":
        files = args.files or build_corpus(args.corpus)
        t0 = time.time()
        bench(files, args.level, args.top)
        print(f"\ntotal bench time {time.time() - t0:.1f}s")
    elif args.cmd == "compress":
        with open(args.src, "rb") as fi:
            data = fi.read()
        grids = GRIDS[args.grid]
        # The production encoder: MOC's own codec or the stored form, never
        # deflate, Brotli or LZMA (Part 71).  `ship_best` stays for the bench.
        blob, tag, entry = moc_only(data, args.top, grids, level=args.level,
                                    fast=getattr(args, "fast", False))
        if tag == "table":
            chosen = "column transform (moc5_tab) + search"
        elif tag == "delta+search":
            chosen = "1-D delta + search"
        elif tag == PICK_STORED:
            chosen = "stored"
        elif tag != PICK_SEARCH:
            chosen = tag
        else:
            (od, sb, lit, mm), sh, (ax, gx, gy) = entry[1:4]
            chosen = (f"rolz order {od} slots {1 << sb} literal {lit} min {mm} "
                      f"{'-' if not od else ('raw' if ax == AXIS_NONE else AXES[ax])} "
                      f"{gx or '-'}x{gy or '-'}"
                      + (f" shifts {'/'.join(str(v) for v in sh)}" if lit >= 2 else ""))
        with open(args.dst, "wb") as fo:
            fo.write(blob)
        print(f"{len(data)} -> {len(blob)} bytes "
              f"({100 * (1 - len(blob) / max(1, len(data))):.1f}% smaller) [{chosen}]")
    elif args.cmd == "lzbench":
        files = args.files or build_corpus(args.corpus)
        t0 = time.time()
        lzbench(files, args.level, args.top, args.grid)
        print(f"\ntotal bench time {time.time() - t0:.1f}s")
    elif args.cmd == "decompress":
        with open(args.src, "rb") as fi:
            blob = fi.read()
        out = decompress_lz(blob)
        with open(args.dst, "wb") as fo:
            fo.write(out)
        print(f"{len(blob)} -> {len(out)} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
