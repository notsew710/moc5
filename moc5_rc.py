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
    python3 moc5_rc.py compress in.bin out.moc5r [--axis 4 --nx 512] [--no-order4]
    python3 moc5_rc.py decompress out.moc5r back.bin
"""

from __future__ import annotations

import argparse
import lzma
import os
import sys
import time
import zlib
from array import array

from moc5_volume import (
    AXES,
    BLOCK,
    HEADER,
    MAGIC,
    adaptive_decode,
    adaptive_encode,
    candidate_shapes,
    compress as deflate_pipeline,
    delta_decode,
    delta_encode,
    grid_shape,
    med_decode,
    med_encode,
    shape_from,
)

NCTX = 16
TOP = 1 << 24
MASK32 = 0xFFFFFFFF
AXIS_NONE = 255          # container value for "no prediction, code raw bytes"

HASH_BITS = 20
HASH_SIZE = 1 << HASH_BITS
HASH_MUL = 0x9E3779B97F4A7C15
MASK64 = (1 << 64) - 1
ORDER_DEFAULT = 8        # context length in bytes for the prediction layer (0 = off)
ORDERS_TRIED = (0, 4, 8)  # the encoder tries these and records the winner in the header

# ROLZ layer
LZ_ORDER_DEFAULT = 4      # match-context length in bytes
LZ_ORDERS_TRIED = (3, 6, 8)
LZ_SLOTS = 4              # candidate matches kept per context (the "reduced offset" set)
LZ_SLOT_BITS = 2          # log2(LZ_SLOTS): index field width in the token
LZ_HASH_BITS = 18
LZ_HASH_SIZE = 1 << LZ_HASH_BITS
MIN_MATCH = 3
MAX_LEN = 65535
# (context length, index bits, literal model) combinations the encoder tries;
# the winner is recorded in the header.  Literal model 0 = residual magnitude
# model, 1 = order-N byte context model (see LiteralModel).
LZ_COMBOS = ((3, 2, 0, 3), (8, 4, 0, 3), (3, 2, 1, 3), (3, 2, 1, 6))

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


def _match_len(buf, a: int, b: int, limit: int) -> int:
    n = 0
    while n < limit and buf[a + n] == buf[b + n]:
        n += 1
    return n


def _lz_hash(hist: int, hmask: int) -> int:
    return (((hist & hmask) * HASH_MUL) & MASK64) >> (64 - LZ_HASH_BITS)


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


def encode_lz(resid: bytes, nx: int, ny: int, order: int = LZ_ORDER_DEFAULT,
              slot_bits: int = LZ_SLOT_BITS, lit_mode: int = 0,
              min_match: int = MIN_MATCH) -> bytes:
    n = len(resid)
    nslots = 1 << slot_bits
    vbits = slot_bits - 1
    enc = RangeEncoder()
    eb = enc.bit
    lit = ResidualModel()
    lm = LiteralModel() if lit_mode else None
    mm = MatchModel()
    slots = [0] * (LZ_HASH_SIZE * nslots)
    ptr = [0] * LZ_HASH_SIZE
    hmask = (1 << (8 * order)) - 1
    hist = 0
    tag = 0
    i = 0
    while i < n:
        ctx = context_of(resid, i, nx, ny)
        matched = False
        best = 0
        bestj = 0
        h = -1
        if i >= order:
            h = _lz_hash(hist, hmask)
            base = h * nslots
            limit = n - i
            if limit > MAX_LEN:
                limit = MAX_LEN
            for j in range(nslots):
                v = slots[base + j]
                if v:
                    c = v - 1
                    if c < i:
                        L = _match_len(resid, c, i, limit)
                        if L > best:
                            best = L
                            bestj = j
            matched = best >= min_match
            eb(mm.flag, (tag << 2) | (ctx if ctx < 3 else 3), 1 if matched else 0)
        if matched:
            _encode_len(mm, eb, tag, best, min_match)
            for b in range(vbits, -1, -1):
                eb(mm.idx, tag * slot_bits + (vbits - b), (bestj >> b) & 1)
            end = i + best
            for p in range(i, end):
                if p >= order:
                    hh = _lz_hash(hist, hmask)
                    s = ptr[hh]
                    slots[hh * nslots + s] = p + 1
                    ptr[hh] = (s + 1) % nslots
                hist = ((hist << 8) | resid[p]) & MASK64
            i = end
            tag = 1
        else:
            if lit_mode:
                _lit_encode(lm, enc, hist, resid[i])
            else:
                _encode_symbol(lit, eb, ctx, resid[i])
            if i >= order:
                s = ptr[h]
                slots[h * nslots + s] = i + 1
                ptr[h] = (s + 1) % nslots
            hist = ((hist << 8) | resid[i]) & MASK64
            i += 1
            tag = 0
    return enc.finish()


def decode_lz(stream: bytes, n: int, nx: int, ny: int,
              order: int = LZ_ORDER_DEFAULT,
              slot_bits: int = LZ_SLOT_BITS, lit_mode: int = 0,
              min_match: int = MIN_MATCH) -> bytes:
    nslots = 1 << slot_bits
    dec = RangeDecoder(stream)
    db = dec.bit
    lit = ResidualModel()
    lm = LiteralModel() if lit_mode else None
    mm = MatchModel()
    slots = [0] * (LZ_HASH_SIZE * nslots)
    ptr = [0] * LZ_HASH_SIZE
    hmask = (1 << (8 * order)) - 1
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
            h = _lz_hash(hist, hmask)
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
                    hh = _lz_hash(hist, hmask)
                    s = ptr[hh]
                    slots[hh * nslots + s] = p + 1
                    ptr[hh] = (s + 1) % nslots
                hist = ((hist << 8) | out[p]) & MASK64
            i = end
            tag = 1
        else:
            if lit_mode:
                out[i] = _lit_decode(lm, dec, hist)
            else:
                out[i] = _decode_symbol(lit, db, ctx)
            if i >= order:
                s = ptr[h]
                slots[h * nslots + s] = i + 1
                ptr[h] = (s + 1) % nslots
            hist = ((hist << 8) | out[i]) & MASK64
            i += 1
            tag = 0
    return bytes(out)


def compress_lz(data: bytes, axis: int = 4, nx: int | None = None,
                ny: int | None = None, level: int = 9, fallback: bool = True,
                order: int = LZ_ORDER_DEFAULT,
                orders: tuple[int, ...] | None = None,
                combos: tuple[tuple[int, int], ...] | None = None) -> bytes:
    n = len(data)
    if axis == AXIS_NONE:
        gx, gy, _ = grid_shape(n)
        choices, resid = b"", data
    else:
        gx, gy, _ = shape_from(n, nx, ny) if nx else grid_shape(n)
        choices, resid = residualise(data, axis, gx, gy)
    tries = tuple(combos) if combos else (
        tuple((od, LZ_SLOT_BITS, 0, MIN_MATCH) for od in orders) if orders
        else ((order, LZ_SLOT_BITS, 0, MIN_MATCH),))
    best = None
    for od, sb, lm, mm_len in tries:
        head = HEADER.pack(MAGIC, 4, axis, od, sb, lm * 16 + mm_len, n, gx, gy)
        blob = head + choices + encode_lz(resid, gx, gy, od, sb, lm, mm_len)
        if best is None or len(blob) < len(best):
            best = blob
    if not fallback:
        return best
    plain = HEADER.pack(MAGIC, 2, 0, 0, 0, 0, n, 0, 0) + zlib.compress(data, level)
    return best if len(best) <= len(plain) else plain


def decompress_lz(blob: bytes) -> bytes:
    if len(blob) < HEADER.size:
        raise ValueError("truncated container")
    magic, mode, axis, order, slot_bits, packed, n, gx, gy = HEADER.unpack_from(blob, 0)
    lit_mode = packed // 16
    min_match = packed % 16
    if magic != MAGIC:
        raise ValueError("not a MOC5 container")
    if mode == 2:
        return zlib.decompress(blob[HEADER.size:])
    if n == 0:
        return b""
    skip = -(-n // BLOCK) if axis == 5 else 0
    choices = blob[HEADER.size:HEADER.size + skip]
    body = blob[HEADER.size + skip:]
    if mode == 3:
        resid = decode_residuals(body, n, gx, gy, order)
    elif mode == 4:
        resid = decode_lz(body, n, gx, gy, order, slot_bits, lit_mode, min_match)
    else:
        raise ValueError(f"unknown mode {mode}")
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


def lzbench(files, level: int = 9, top: int = 1) -> None:
    print(f"level={level}  predictor chosen by deflate proxy (top {top}) + raw bytes; "
          f"(N, candidates, literal model) chosen per file from {LZ_COMBOS}")
    print("literal model 0 = residual magnitude model, 1 = order-N byte context model")
    print("sizes are containers including the 24 byte header; the plain-deflate "
          "fallback applies to the ROLZ pipeline too\n")
    head = (f"{'file':<14}{'bytes':>9}{'zlib':>8}{'lzma':>8}{'pred+deflate':>13}"
            f"{'rolz':>9}{'N/K/L/M':>9}{'axis':>6}{'shape':>10}"
            f"{'vs defl':>9}{'vs lzma':>9}")
    print(head)
    print("-" * len(head))
    tot = {"raw": 0, "zlib": 0, "lzma": 0, "df": 0, "lz": 0}
    for path in files:
        data = open(path, "rb").read()
        n = len(data)
        zl = len(zlib.compress(data, level))
        lz = len(lzma.compress(data))
        ranked = rank_predictors(data)

        df_x = len(deflate_pipeline(data, "delta", axis=ranked[0][1], nx=ranked[0][2],
                                    ny=ranked[0][3], level=level, fallback=False))
        best_df = min(df_x, zl + HEADER.size)

        best = None
        for _s, axis, gx, gy in ranked[:top]:
            blob = compress_lz(data, axis, gx, gy, level=level, fallback=False,
                               combos=LZ_COMBOS)
            if best is None or len(blob) < best[0]:
                best = (len(blob), axis, (gx, gy), blob)
        raw_blob = compress_lz(data, AXIS_NONE, level=level, fallback=False,
                               combos=LZ_COMBOS)
        if len(raw_blob) < best[0]:
            best = (len(raw_blob), AXIS_NONE, grid_shape(n)[:2], raw_blob)

        _h = HEADER.unpack_from(best[3], 0)
        chosen_order = _h[3]
        chosen_slots = 1 << _h[4]
        chosen_lit = _h[5] // 16
        chosen_mm = _h[5] % 16
        shipped = min(best[0], zl + HEADER.size)
        ok = decompress_lz(best[3]) == data
        tot["raw"] += n
        tot["zlib"] += zl
        tot["lzma"] += lz
        tot["df"] += best_df
        tot["lz"] += shipped
        axis_txt = "raw" if best[1] == AXIS_NONE else AXES[best[1]]
        shape_txt = f"{best[2][0]}x{best[2][1]}"
        nk = f"{chosen_order}/{chosen_slots}/{chosen_lit}/{chosen_mm}"
        print(f"{os.path.basename(path):<14}{n:>9}{zl:>8}{lz:>8}{best_df:>13}"
              f"{shipped:>9}{nk:>9}{axis_txt:>6}{shape_txt:>10}"
              f"{100.0 * (1 - shipped / best_df):>8.1f}%"
              f"{100.0 * (1 - shipped / lz):>8.1f}%"
              f"  roundtrip={'ok' if ok else 'FAIL'}")
        if not ok:
            raise SystemExit(f"ROUND TRIP FAILED for {path}")
    print("-" * len(head))
    print(f"{'TOTAL':<14}{tot['raw']:>9}{tot['zlib']:>8}{tot['lzma']:>8}{tot['df']:>13}"
          f"{tot['lz']:>9}{'':>9}{'':>6}{'':>10}"
          f"{100.0 * (1 - tot['lz'] / tot['df']):>8.1f}%"
          f"{100.0 * (1 - tot['lz'] / tot['lzma']):>8.1f}%")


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
    lb.add_argument("files", nargs="*")

    c = sub.add_parser("compress")
    c.add_argument("src")
    c.add_argument("dst")
    c.add_argument("--axis", type=int, default=4)
    c.add_argument("--nx", type=int, default=None)
    c.add_argument("--ny", type=int, default=None)
    c.add_argument("--level", type=int, default=9)
    c.add_argument("--no-order4", action="store_true")
    d = sub.add_parser("decompress")
    d.add_argument("src")
    d.add_argument("dst")

    args = ap.parse_args(argv)
    if args.cmd == "selfcheck":
        selfcheck()
    elif args.cmd == "bench":
        files = args.files or build_corpus(args.corpus)
        t0 = time.time()
        bench(files, args.level, args.top)
        print(f"\ntotal bench time {time.time() - t0:.1f}s")
    elif args.cmd == "compress":
        data = open(args.src, "rb").read()
        blob = compress_rc(data, args.axis, args.nx, args.ny, args.level,
                           order=0 if args.no_order4 else ORDER_DEFAULT,
                           orders=None if args.no_order4 else ORDERS_TRIED)
        open(args.dst, "wb").write(blob)
        print(f"{len(data)} -> {len(blob)} bytes "
              f"({100 * (1 - len(blob) / max(1, len(data))):.1f}% smaller)")
    elif args.cmd == "lzbench":
        files = args.files or build_corpus(args.corpus)
        t0 = time.time()
        lzbench(files, args.level, args.top)
        print(f"\ntotal bench time {time.time() - t0:.1f}s")
    elif args.cmd == "decompress":
        blob = open(args.src, "rb").read()
        out = decompress_rc(blob)
        open(args.dst, "wb").write(out)
        print(f"{len(blob)} -> {len(out)} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
