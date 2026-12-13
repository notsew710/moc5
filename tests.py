#!/usr/bin/env python3
"""Regression tests for the MOC 5.0 engine.

    python3 tests.py          # verbose
    python3 tests.py -q       # quiet

These are round-trip and behaviour tests, not golden-value tests: sizes depend on
tuning constants that are expected to change, while "lossless" and "never expands
past the header" must always hold.
"""

from __future__ import annotations

import http.client
import json
import os
import random
import sys
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import moc5_rc as R          # noqa: E402
import moc5_stream as S      # noqa: E402
import moc5_volume as V      # noqa: E402


def synth_raster(w: int = 192, h: int = 192) -> bytes:
    """Photo-like 8-bit raster: gradients, flat shapes, mild sensor noise."""
    out = bytearray(w * h)
    seed = 12345
    for y in range(h):
        for x in range(w):
            seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
            v = (x * 255 // w + y * 255 // h) // 2
            if (x - w // 3) ** 2 + (y - h // 2) ** 2 < (h // 4) ** 2:
                v = 220
            if w * 0.6 < x < w * 0.85 and h * 0.15 < y < h * 0.45:
                v = 40
            out[y * w + x] = max(0, min(255, v + ((seed >> 16) % 7) - 3))
    return bytes(out)


TEXT = b"the volumetric scan engine sweeps the volume along a spherical direction. " * 200
SAMPLES = [b"", b"x", b"abc" * 500, bytes(range(256)) * 8, TEXT]


class GeometryTests(unittest.TestCase):
    def test_cube_covers_every_byte(self):
        for n in (1, 7, 64, 65, 1000, 65536, 100000):
            nx, ny, nz = V.grid_shape(n)
            with self.subTest(n=n):
                self.assertGreaterEqual(nx * ny * nz, n)
                self.assertEqual(nz, -(-n // (nx * ny)))

    def test_degenerate_lengths(self):
        for n in (0, 1, 5):
            gx, gy, gz = V.shape_from(n, 0, 0)
            with self.subTest(n=n):
                self.assertGreaterEqual(min(gx, gy, gz), 1)

    def test_header_is_24_bytes(self):
        self.assertEqual(V.HEADER.size, 24)


class PredictorTests(unittest.TestCase):
    def test_all_axes_and_shapes_roundtrip(self):
        for data in SAMPLES:
            shapes = V.candidate_shapes(len(data))[:4] or [(1, 1)]
            for axis in range(6):
                for gx, gy in shapes:
                    with self.subTest(n=len(data), axis=axis, shape=(gx, gy)):
                        blob = V.compress(data, "delta", axis=axis, nx=gx, ny=gy)
                        self.assertEqual(V.decompress(blob), data)

    def test_volumetric_sweep_roundtrips(self):
        for data in SAMPLES:
            for az, el in ((0, 0), (37, 21), (180, -90), (300, 45)):
                with self.subTest(n=len(data), az=az, el=el):
                    blob = V.compress(data, "perm", az=az, el=el)
                    self.assertEqual(V.decompress(blob), data)


class CoderTests(unittest.TestCase):
    def test_residual_stream_roundtrip(self):
        rng = random.Random(7)
        for n in (0, 1, 5, 64, 1000):
            data = bytes(rng.randrange(256) for _ in range(n))
            nx = max(1, n)
            for order in (0, 4, 8):
                with self.subTest(n=n, order=order):
                    stream = R.encode_residuals(data, nx, 1, order)
                    self.assertEqual(R.decode_residuals(stream, n, nx, 1, order), data)

    def test_rc_container_roundtrip(self):
        for data in (b"", b"q" * 300, TEXT, os.urandom(1000)):
            with self.subTest(n=len(data)):
                blob = R.compress_rc(data, R.AXIS_NONE, 1, 1, fallback=False)
                self.assertEqual(R.decompress_rc(blob), data)

    def test_size_grid_is_opt_in(self):
        """Order 8 and literal model 2 are size mode only: every default candidate
        is in the size grid, and `lz_best` must agree with `compress_lz` on both."""
        self.assertTrue(set(R.LZ_COMBOS) <= set(R.LZ_COMBOS_SIZE))
        self.assertNotIn((8, 4, 2, 6), R.LZ_COMBOS)
        self.assertFalse([c for c in R.LZ_COMBOS if c[2] == 2])
        self.assertIn((8, 4, 2, 6), R.LZ_COMBOS_SIZE)
        data = TEXT[:20000]
        for grid in (R.LZ_COMBOS, R.LZ_COMBOS_SIZE):
            (blob, combo, _sh, _where), = R.lz_best(data, R.AXIS_NONE,
                                                    grids=(grid,), refine=False)
            self.assertEqual(R.decompress_lz(blob), data)
            self.assertEqual(len(blob), len(R.compress_lz(
                data, R.AXIS_NONE, level=9, fallback=False, combos=grid)))
            self.assertIn(combo, grid)
        default, size = R.lz_best(data, R.AXIS_NONE,
                                  grids=(R.LZ_COMBOS, R.LZ_COMBOS_SIZE))
        self.assertLessEqual(len(size[0]), len(default[0]))

    def test_parallel_search_picks_the_same_candidate(self):
        """`jobs` moves encodes into other processes and nothing else: the grid
        must return the same container, byte for byte, as the sequential one."""
        data = TEXT[:8000]
        seq = R.lz_best(data, R.AXIS_NONE, grids=(R.LZ_COMBOS,), refine=False)[0]
        keep = R.PARALLEL_MIN
        try:
            R.PARALLEL_MIN = 1          # 8 KB would never reach a pool otherwise
            par = R.lz_best(data, R.AXIS_NONE, grids=(R.LZ_COMBOS,), refine=False,
                            jobs=2)[0]
        finally:
            R.PARALLEL_MIN = keep
        self.assertEqual(par[0], seq[0])
        self.assertEqual(par[1], seq[1])

    def test_parallel_probe_picks_the_same_verdict(self):
        """The prefix probe screens base and extras in a pool when `jobs` > 1;
        the verdict must be the serial one."""
        data = TEXT * 5                       # above PROBE_BYTES, so it probes
        self.assertGreaterEqual(len(data), R.PROBE_BYTES)
        gx, gy, _ = R.grid_shape(len(data))
        ctxs = R._contexts(data, gx, gy)
        base = R.LZ_COMBOS[0] + (R.LZ_SHIFTS[0],)
        extras = tuple(c for c in R.LZ_COMBOS_SIZE if c not in R.LZ_COMBOS)[:2]
        keep = R.PARALLEL_MIN
        try:
            R.PARALLEL_MIN = 1                # 74 KB would never reach a pool otherwise
            seq = R._probe_extra(data, gx, gy, base, extras, R.LZ_SHIFTS,
                                 axis=R.AXIS_NONE, ctxs=ctxs, jobs=1)
            par = R._probe_extra(data, gx, gy, base, extras, R.LZ_SHIFTS,
                                 axis=R.AXIS_NONE, ctxs=ctxs, jobs=2)
        finally:
            R.PARALLEL_MIN = keep
        self.assertEqual(par, seq)

    def test_fast_mode_skips_a_packed_file_and_the_default_does_not(self):
        """Fast mode is opt-in: it skips the search when deflate level 1 takes
        under FAST_GAIN of the file, while the default searches those bytes."""
        rng = random.Random(9001)
        body = bytearray(rng.randbytes(24_000))
        block = rng.randbytes(800)
        body[8_000:8_800] = block            # one repeat: deflate prices it in
        body[16_000:16_800] = block
        data = bytes(body)
        gain = 1 - len(zlib.compress(data, 1)) / len(data)
        self.assertGreater(gain, 0.0)
        self.assertLess(gain, R.FAST_GAIN)   # the case the gate exists for
        self.assertIsNone(R.lz_best_file(data, 1, fast=True)[0])
        exact = R.lz_best_file(data, 1, grids=(R.LZ_COMBOS,))[0]
        self.assertIsNotNone(exact)          # the default still searches
        self.assertEqual(R.decompress_lz(exact[0]), data)
        plain = (R.HEADER.pack(R.MAGIC, 2, 0, 0, 0, 0, len(data), 0, 0)
                 + zlib.compress(data, 9))
        self.assertEqual(R.decompress_lz(plain), data)
        self.assertLess(min(len(exact[0]), len(plain)), len(data))

    def test_parallel_refine_picks_the_same_candidate(self):
        """Refinement screens its candidates in a pool when `jobs` > 1; the entry
        it returns must be the sequential one, byte for byte."""
        data = TEXT * 5                       # above PROBE_BYTES, so it refines
        self.assertGreaterEqual(len(data), R.PROBE_BYTES)
        grid = (R.LZ_COMBOS[0],)
        keep = R.PARALLEL_MIN
        try:
            R.PARALLEL_MIN = 1                # 74 KB would never reach a pool otherwise
            seq = R.lz_best(data, R.AXIS_NONE, grids=(grid,))[0]
            par = R.lz_best(data, R.AXIS_NONE, grids=(grid,), jobs=2)[0]
        finally:
            R.PARALLEL_MIN = keep
        self.assertEqual(par[0], seq[0])
        self.assertEqual(par[1], seq[1])

    def test_full_grid_keeps_literal_model_2(self):
        """Part 32 demotes literal model 2 instead of deleting it: `LZ_COMBOS_FULL`
        still carries it, still round-trips, and must never ship larger than the
        default grid on the same input."""
        self.assertEqual(set(R.LZ_COMBOS_FULL), set(R.LZ_COMBOS_SIZE[:len(R.LZ_COMBOS_FULL)]))
        self.assertEqual([c for c in R.LZ_COMBOS_FULL if c[2] == 2],
                         [(3, 2, 2, 3), (3, 2, 2, 6)])
        data = TEXT[:20000]
        (blob, combo, _sh, _where), = R.lz_best(data, R.AXIS_NONE,
                                                grids=(R.LZ_COMBOS_FULL,), refine=False)
        self.assertEqual(R.decompress_lz(blob), data)
        self.assertIn(combo, R.LZ_COMBOS_FULL)
        self.assertEqual(len(blob), len(R.compress_lz(
            data, R.AXIS_NONE, level=9, fallback=False, combos=R.LZ_COMBOS_FULL)))
        (default,) = R.lz_best(data, R.AXIS_NONE, grids=(R.LZ_COMBOS,), refine=False)
        self.assertLessEqual(len(blob), len(default[0]))

    def test_refinement_never_grows_the_grid_winner(self):
        """`_refine` searches min_match values and order neighbours the grid does
        not carry.  It may only keep a smaller container, and the literal model
        stays the grid's (the shift block is shared with the winner)."""
        data = TEXT * 5                     # above PROBE_BYTES, so it runs
        self.assertGreaterEqual(len(data), R.PROBE_BYTES)
        (loose,) = R.lz_best(data, R.AXIS_NONE, grids=(R.LZ_COMBOS,), refine=False)
        (tight,) = R.lz_best(data, R.AXIS_NONE, grids=(R.LZ_COMBOS,))
        self.assertLessEqual(len(tight[0]), len(loose[0]))
        self.assertEqual(R.decompress_lz(tight[0]), data)
        od0, _sb0, lm0, mm0 = loose[1]
        od, _sb, lm, mm = tight[1]
        self.assertEqual(lm, lm0)
        self.assertLessEqual(abs(od - od0), R.REFINE_ROUNDS)
        self.assertTrue(mm in [g[3] for g in R.LZ_COMBOS] or mm in R.REFINE_MM)

    def test_refinement_is_skipped_on_short_input(self):
        """Below PROBE_BYTES there is no prefix to screen with, so the grid wins."""
        data = TEXT[:4000]
        spend = {}
        (loose,) = R.lz_best(data, R.AXIS_NONE, grids=(R.LZ_COMBOS,), refine=False)
        (tight,) = R.lz_best(data, R.AXIS_NONE, grids=(R.LZ_COMBOS,), spend=spend)
        self.assertEqual(loose[0], tight[0])
        self.assertEqual(tight[1], loose[1])
        self.assertFalse([k for k in spend if k == R.REFINE_KEY
                          or (isinstance(k, tuple) and k[:1] == (R.REFINE_KEY,))])

    def test_rolz_container_roundtrip(self):
        for data in (b"", b"q" * 300, TEXT, os.urandom(1000)):
            for combo in R.LZ_COMBOS_SIZE:
                with self.subTest(n=len(data), combo=combo):
                    blob = R.compress_lz(data, R.AXIS_NONE, 1, 1,
                                         fallback=False, combos=(combo,))
                    self.assertEqual(R.decompress_lz(blob), data)

    def test_literal_model_2_needs_its_shift_block(self):
        """A literal-model-2 blob without the shift block must fail, not decode
        garbage: the block is flagged in the spare bits of the header's `packed`
        field, so clearing the flag is exactly an old (pre-shift) container."""
        data = TEXT[:4000]
        blob = R.compress_lz(data, R.AXIS_NONE, 1, 1, fallback=False,
                             combos=((3, 2, 2, 3),))
        self.assertEqual(R.decompress_lz(blob), data)
        magic, mode, axis, od, sb, packed, n, gx, gy = R.HEADER.unpack_from(blob, 0)
        self.assertEqual(packed & 0x7F, 2 * 16 + 3)   # lit mode 2, min match 3
        self.assertTrue(packed & R.SHIFT_FLAG)
        stripped = R.HEADER.pack(magic, mode, axis, od, sb, packed & ~R.SHIFT_FLAG,
                                 n, gx, gy) + blob[R.HEADER.size:]
        with self.assertRaises(ValueError):
            R.decompress_lz(stripped)


class LiteralModelTests(unittest.TestCase):
    """The tables literal model 2 starts from are built once per process."""

    TABLES = ("m0", "m1", "m2", "m3", "w", "apm", "apm2")

    def test_two_literal_models_do_not_share_tables(self):
        """Each model must own its arrays, template or not.

        The APM starts from a table built once per process and copied, so a
        shared array would let the first model that adapts seed every model
        built afterwards: sizes would then depend on what had been compressed
        earlier in the same process, which is the one thing a codec cannot do.
        """
        a, b = R.LiteralModel2(), R.LiteralModel2()
        for name in self.TABLES:
            with self.subTest(table=name):
                # assertTrue, not assertIsNot: the latter prints both arrays,
                # half a million integers, when it fails.
                self.assertTrue(getattr(a, name) is not getattr(b, name),
                                f"{name} is shared between two models")
        start = {n: (getattr(b, n)[0], getattr(b, n)[-1]) for n in self.TABLES}
        for name in self.TABLES:                 # dirt every table of `a`
            getattr(a, name)[0] = 7
            getattr(a, name)[-1] = 7
        for name in self.TABLES:
            with self.subTest(table=name, after="sibling"):
                self.assertEqual((getattr(b, name)[0], getattr(b, name)[-1]),
                                 start[name])
        after = R.LiteralModel2()                # built from the cache, post-adaptation
        for name in self.TABLES:
            with self.subTest(table=name, after="new model"):
                self.assertEqual((getattr(after, name)[0], getattr(after, name)[-1]),
                                 start[name])

    def test_encoding_does_not_leak_model_state(self):
        """Same input, same container, whatever was encoded before it."""
        data = TEXT[:8000]
        kw = dict(level=9, fallback=False, combos=((3, 2, 2, 3),),
                  shifts=((1, 5, 4, 17),))
        first = R.compress_lz(data, R.AXIS_NONE, **kw)
        R.compress_lz(TEXT[4000:12000], R.AXIS_NONE, **kw)   # adapt every table
        again = R.compress_lz(data, R.AXIS_NONE, **kw)
        self.assertEqual(first, again)
        self.assertEqual(R.decompress_lz(again), data)


class LiteralModel3Tests(unittest.TestCase):
    """Literal model 3: nine contexts, two mixer layers, an LZP input."""

    TABLES = ("m0", "m1", "m2", "m3", "m4", "m5", "m6", "m7", "m8",
              "wa", "wb", "wc", "wf", "apm", "apm2")

    def test_two_literal_models_do_not_share_tables(self):
        a, b = R.LiteralModel3(), R.LiteralModel3()
        for name in self.TABLES:
            with self.subTest(table=name):
                self.assertTrue(getattr(a, name) is not getattr(b, name),
                                f"{name} is shared between two models")

    def test_roundtrip_stream(self):
        """One-dimensional geometry: no neighbour context, but the LZP input is
        live, and the header must carry lit mode 3 in the packed field."""
        data = TEXT * 2
        blob = R.compress_lz(data, R.AXIS_NONE, 1, 1, fallback=False,
                             combos=((3, 2, 3, 3),))
        self.assertEqual(R.decompress_lz(blob), data)
        packed = R.HEADER.unpack_from(blob, 0)[5]
        self.assertEqual(packed & 0x7F, 3 * 16 + 3)
        self.assertTrue(packed & R.SHIFT_FLAG)

    def test_c_and_python_produce_the_same_bytes(self):
        """The C core must be a port, not a variant.

        Sizes have to be reproducible, so a container made through moc5_lit.so
        has to be the same container the pure-Python model makes.  The 2D case is
        in here because the first C build got it wrong: cx2 above 2**31 arrived
        as a negative int, C treated half the 2D contexts as absent, and the
        stream moved by 13 bytes with every round-trip still passing.
        """
        if R._lit_c_lib() is None:
            self.skipTest("moc5_lit.c is not built on this host")
        nx, ny = 32, 48
        cases = ((TEXT[:3000], R.AXIS_NONE, 1, 1),
                 (bytes((i * 7 + (i // nx) * 13) & 0xFF for i in range(nx * ny)),
                  3, nx, ny))
        for data, axis, gx, gy in cases:
            for lit in (3, 4):                 # 4 = adaptive-rate counters
                with self.subTest(axis=axis, lit=lit):
                    c_blob = R.compress_lz(data, axis, gx, gy, fallback=False,
                                           combos=((3, 2, lit, 3),))
                    self.assertEqual(R.decompress_lz(c_blob), data)
                    saved = R._LITC, R._LITC_TRIED
                    R._LITC, R._LITC_TRIED = None, True    # force the Python path
                    try:
                        py_blob = R.compress_lz(data, axis, gx, gy, fallback=False,
                                                combos=((3, 2, lit, 3),))
                        self.assertEqual(R.decompress_lz(c_blob), data)
                    finally:
                        R._LITC, R._LITC_TRIED = saved
                    self.assertEqual(py_blob, c_blob)

    def test_c_matches_python_when_cx2_is_all_ones(self):
        """0xFFFFFFFF is a legal 2D context, not a reserved one.

        It is reachable: cx2 is four neighbour bytes times an odd constant, so
        the hash is a bijection on 32 bits and every value occurs.  While
        "no 2D geometry" was carried as 0xFFFFFFFF, C dropped the context where
        Python used it and the two streams disagreed on this one input class.
        """
        if R._lit_c_lib() is None:
            self.skipTest("moc5_lit.c is not built on this host")
        seq = ((0xFFFFFFFF, 0x5A, 0x41), (0xFFFFFFFF, 0x00, 0xFF),
               (0x7FFFFFFF, 0x10, 0x80), (0, 0x00, 0x00))
        lm = R.LiteralModel3()
        enc = R.RangeEncoder()
        cenc = R._CLitEncoder(R.DEFAULT_SHIFTS)
        hist = 0x41424344
        for _ in range(8):
            for cx2, mp, byte in seq:
                R._lit3_code(lm, enc, hist, R.DEFAULT_SHIFTS, mp, cx2, 0, True, byte)
                cenc.literal(hist, mp, cx2, 0, byte)
                hist = ((hist << 8) | byte) & R.MASK64
        self.assertEqual(cenc.finish(), enc.finish())

    def test_roundtrip_2d(self):
        """A 2D geometry, so the left/up/up-left/up-right context is exercised:
        those neighbours come from the residual array on the encoder side and
        the decoded array on the decoder side, and must agree byte for byte."""
        nx, ny = 32, 48
        data = bytes((i * 7 + (i // nx) * 13) & 0xFF for i in range(nx * ny))
        blob = R.compress_lz(data, 3, nx, ny, fallback=False,
                             combos=((3, 2, 3, 3),))
        self.assertEqual(R.decompress_lz(blob), data)


class BehaviourTests(unittest.TestCase):
    def test_never_expands_past_header_on_random_data(self):
        data = os.urandom(20000)
        limit = len(zlib.compress(data, 9)) + V.HEADER.size
        self.assertLessEqual(len(V.compress(data, "delta", axis=5,
                                           fallback=True)), limit)
        self.assertLessEqual(len(R.compress_rc(data, R.AXIS_NONE)), limit)
        self.assertLessEqual(len(R.compress_lz(data, R.AXIS_NONE)), limit)

    def test_photo_like_raster_beats_zlib(self):
        w = h = 192
        data = synth_raster(w, h)
        zlib_size = len(zlib.compress(data, 9))
        shipped = len(R.compress_lz(data, 3, w, h))
        self.assertLess(shipped, 0.9 * zlib_size,
                        f"engine {shipped} vs zlib {zlib_size}")

    def test_repetitive_text_is_not_expanded(self):
        limit = len(zlib.compress(TEXT, 9)) + V.HEADER.size
        self.assertLessEqual(len(R.compress_lz(TEXT, R.AXIS_NONE)), limit)

    def test_terminal_truncated_container_raises(self):
        blob = V.compress(TEXT, "delta", axis=4)
        with self.assertRaises(ValueError):
            V.decompress(blob[:10])

    def test_bad_magic_raises(self):
        with self.assertRaises(ValueError):
            V.decompress(b"NOTMOC5" + b"\0" * 32)


class GateTests(unittest.TestCase):
    def test_incompressible_input_skips_the_search(self):
        """If deflate -1 takes nothing out of the buffer, no candidate can beat
        the fallback, so not one encode is run: the patched `encode_lz` fails the
        test if the search starts."""
        data = random.Random(11).randbytes(40000)
        self.assertTrue(R.incompressible(data))
        with mock.patch.object(R, "encode_lz",
                               side_effect=AssertionError("the search ran")):
            self.assertEqual(R.lz_best_file(data), [None, None])
            blob = R.compress_lz(data, R.AXIS_NONE)
        magic, mode = R.HEADER.unpack_from(blob, 0)[:2]
        self.assertEqual((magic, mode), (R.MAGIC, 2))
        self.assertEqual(R.decompress_lz(blob), data)
        self.assertEqual(len(blob), len(zlib.compress(data, 9)) + R.HEADER.size)

    def test_compressible_input_is_not_skipped(self):
        self.assertFalse(R.incompressible(TEXT))
        self.assertFalse(R.incompressible(b"a" * 40000))
        self.assertEqual(R.decompress_lz(R.compress_lz(TEXT, R.AXIS_NONE)), TEXT)

    def test_single_grid_never_probes(self):
        """The prefix probe decides whether a second grid's extra candidates are
        worth running; with one grid there is nothing to decide, so it must not
        even be asked."""
        data = TEXT * 5
        self.assertGreaterEqual(len(data), R.PROBE_BYTES)
        spend = {}
        with mock.patch.object(R, "_probe_extra", return_value=False) as probe:
            (alone,) = R.lz_best_file(data, grids=(R.LZ_COMBOS,), spend=spend)
            probe.assert_not_called()
            self.assertNotIn(R.PROBE_KEY, spend)
            default, size = R.lz_best_file(data,
                                           grids=(R.LZ_COMBOS, R.LZ_COMBOS_SIZE))
            probe.assert_called_once()
        self.assertEqual(len(alone[0]), len(default[0]))
        self.assertEqual(size[0], default[0],
                         "a skipped size grid ships the default grid's container")


class BrotliTests(unittest.TestCase):
    """Mode 5: Brotli is one more candidate, so the container can never grow."""

    def test_brotli_container_round_trips(self):
        if V._brotli is None:
            self.skipTest("brotli module not installed")
        blob = V.brotli_blob(TEXT)
        self.assertEqual(V.HEADER.unpack_from(blob, 0)[1], V.BROTLI_MODE)
        self.assertEqual(R.decompress_lz(blob), TEXT)
        self.assertEqual(V.decompress(blob), TEXT)

    def test_container_keeps_the_smallest_candidate(self):
        if V._brotli is None:
            self.skipTest("brotli module not installed")
        import brotli
        data = TEXT * 2
        blob = R.compress_lz(data)
        self.assertEqual(R.decompress_lz(blob), data)
        self.assertLessEqual(
            len(blob),
            len(brotli.compress(data, quality=V.BROTLI_QUALITY)) + R.HEADER.size)


class ChooserTests(unittest.TestCase):
    """The comparison chooser, used by the bench only since Part 71."""

    def test_both_cli_paths_call_the_shared_chooser(self):
        data = TEXT[:2000]
        real = V.pick_container
        with mock.patch.object(V, "pick_container", wraps=real) as vol:
            blob = V.compress(data, "delta", fallback=True)
        self.assertTrue(vol.called)
        self.assertEqual(V.decompress(blob), data)
        with mock.patch.object(R, "pick_container", wraps=real) as rc:
            blob = R.compress_lz(data)
        self.assertTrue(rc.called)
        self.assertEqual(R.decompress_lz(blob), data)

    def test_chooser_ships_the_smallest_of_three_candidates(self):
        if V._brotli is None:
            self.skipTest("brotli module not installed")
        data = TEXT[:2000]
        plain = V.deflate_blob(data)
        br = V.brotli_blob(data)
        small = min((plain, "deflate"), (br, "brotli"), key=lambda kv: len(kv[0]))
        # The filtered candidates may win, but they can never make it bigger.
        blob = V.pick_container(data, None, 9)[0]
        self.assertLessEqual(len(blob), len(small[0]))
        self.assertEqual(V.decompress(blob), data)
        bigger = V.deflate_blob(data) + b"\0" * 8   # a search blob that lost
        blob = V.pick_container(data, bigger, 9)[0]
        self.assertLessEqual(len(blob), len(small[0]))
        self.assertEqual(V.decompress(blob), data)


class FilterTests(unittest.TestCase):
    """Mode 7: a filter then Brotli or LZMA, and the inverse that must match."""

    # Awkward tables on purpose: trailing newline, CRLF, an uneven row, an
    # empty line, and a field holding a comma would break a naive transpose.
    TABLES = (b"a,b\n1,2\n3,4\n", b"a,b\r\n1,2\r\n", b"a,b,c\n1,2\n\n3,4,5\n",
              b"", b"\n", b"no commas here\njust lines\n",
              b"x,y\n\xff\x00,\xfe\n".replace(b"\n", b"\n"))

    def test_delta_filter_round_trips_every_byte(self):
        data = bytes(range(256)) * 8
        self.assertEqual(V.delta1_decode(V.delta1_encode(data)), data)
        self.assertEqual(V.delta1_decode(V.delta1_encode(b"")), b"")

    def test_columns_transpose_is_exact(self):
        for data in self.TABLES:
            with self.subTest(data=data[:20]):
                stream, ncols, nrows = V.columns_encode(data)
                self.assertEqual(V.columns_decode(stream, ncols, nrows), data)

    def test_filtered_container_round_trips_both_backends(self):
        table = b"id,value\n" + b"".join(b"%d,%d\n" % (i, i // 3)
                                         for i in range(400))
        for data in (TEXT[:4000], table):
            for backend in (V.BACKEND_LZMA, V.BACKEND_BROTLI):
                if backend == V.BACKEND_BROTLI and V._brotli is None:
                    continue
                for filter_id in (V.FILTER_DELTA, V.FILTER_COLUMNS):
                    blob = V.filtered_blob(data, filter_id, backend)
                    if blob is None:
                        continue
                    with self.subTest(backend=backend, filter_id=filter_id):
                        self.assertEqual(V.HEADER.unpack_from(blob, 0)[1],
                                         V.FILTER_MODE)
                        self.assertEqual(R.decompress_lz(blob), data)

    def test_columns_only_apply_to_tables(self):
        self.assertIsNone(V.filtered_blob(TEXT[:4000], V.FILTER_COLUMNS))
        self.assertTrue(V._looks_columns(b"a,b\n1,2\n" * 40))
        self.assertFalse(V._looks_columns(b"{\"json\": 1}"))

    def test_a_table_gets_smaller_than_brotli_alone(self):
        if V._brotli is None:
            self.skipTest("brotli module not installed")
        import brotli
        table = b"id,name,amount\n" + b"".join(
            b"%d,user%05d,%.2f\n" % (i, i % 977, i / 100.0) for i in range(600))
        blob, tag = V.pick_container(table, None, 9)
        self.assertEqual(V.decompress(blob), table)
        bare = len(brotli.compress(table, quality=11, lgwin=24)) + V.HEADER.size
        self.assertLess(len(blob), bare)
        self.assertIn("+", tag)


def _write(path, data):
    with open(path, "wb") as fh:
        fh.write(data)


def _read(path):
    with open(path, "rb") as fh:
        return fh.read()


class StreamTests(unittest.TestCase):
    """The block stream: any size, constant memory, and loud failures."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name

    def path(self, name):
        return os.path.join(self.dir, name)

    def round_trip(self, data, **kw):
        src, mid, out = self.path("a.bin"), self.path("a.moc5s"), self.path("b.bin")
        _write(src, data)
        res = S.compress_stream(src, mid, **kw)
        S.decompress_stream(mid, out)
        self.assertEqual(_read(out), data)
        self.assertEqual(res["bytes"], len(data))
        return res, mid

    def test_stream_round_trips_around_block_boundaries(self):
        block = 4096
        for n in (0, 1, block - 1, block, block + 1, 3 * block + 7):
            with self.subTest(n=n):
                data = (TEXT * 4)[:n] if n else b""
                res, mid = self.round_trip(data, block=block)
                head = _read(mid)[:S.HDR.size]
                magic, bsz, flags = S.HDR.unpack(head)
                self.assertEqual((magic, bsz, flags), (S.MAGIC, block, 0))
                counted = sum(res["blocks"].values())
                self.assertEqual(counted, -(-n // block))

    def test_stream_stores_what_deflate_cannot_shrink(self):
        rng = random.Random(4242)
        res, _ = self.round_trip(rng.randbytes(9000), block=4096)
        self.assertGreater(res["blocks"][S.TAG_STORED], 0)

    def test_stream_moc5_never_loses_to_stored(self):
        data = TEXT * 2
        res, _ = self.round_trip(data, block=4096)
        self.assertLessEqual(res["packed"], len(data) + 4096)

    def test_stream_default_codec_is_moc_only(self):
        data = TEXT * 2
        res, mid = self.round_trip(data, block=4096)
        self.assertEqual((res["codec"], res["effort"]), ("moc5", "fast"))
        self.assertTrue(res.get("verified"))
        tags = {t for t in res["blocks"] if res["blocks"][t]}
        self.assertLessEqual(tags, {S.TAG_STORED, S.TAG_MOC5})
        self.assertEqual(_read(mid)[S.HDR.size], S.TAG_MOC5)

    def test_stream_rejects_a_damaged_or_short_file(self):
        data = TEXT * 3
        src, mid = self.path("a.bin"), self.path("a.moc5s")
        _write(src, data)
        S.compress_stream(src, mid, block=4096)
        good = _read(mid)
        out = self.path("b.bin")
        _write(mid, good[:-9])          # lost the end of the trailer
        with self.assertRaises(ValueError):
            S.decompress_stream(mid, out)
        bad = bytearray(good)
        bad[S.HDR.size + S.REC.size + 60] ^= 0xFF  # inside the coded body
        _write(mid, bytes(bad))
        with self.assertRaises(ValueError):
            S.decompress_stream(mid, out)


class UploadStreamApiTests(unittest.TestCase):
    """The lab page's large-file path over real HTTP (Part 44): 4 MiB upload
    slices, the block stream, and a download that streams the container back."""

    def setUp(self):
        import http.server
        import serve_bench
        self.api = serve_bench
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(setattr, serve_bench, "UPLOAD_DIR", serve_bench.UPLOAD_DIR)
        serve_bench.UPLOAD_DIR = Path(self.tmp.name)
        self.srv = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), serve_bench.Handler)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.port = self.srv.server_address[1]

    def request(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=180)
        try:
            conn.request(method, path, body=body)
            res = conn.getresponse()
            return res.status, res.headers, res.read()
        finally:
            conn.close()

    def test_chunked_upload_streams_back_a_working_container(self):
        data = (TEXT * 250)[:3 << 20]
        self.assertGreater(len(data), 2 << 20)
        sid = "ab" * 16
        half = len(data) // 2
        for piece, last in ((data[:half], False), (data[half:], True)):
            status, _h, body = self.request(
                "POST", f"/api/upload?sid={sid}&last={'1' if last else '0'}", piece)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["bytes"],
                             len(data) if last else half)
        status, _h, body = self.request(
            "POST", f"/api/stream?sid={sid}&name=big.bin")
        self.assertEqual(status, 200, body[:200])
        res = json.loads(body)
        self.assertTrue(res["ok"])
        self.assertEqual(res["bytes"], len(data))
        self.assertEqual(res["block"], self.api.STREAM_BLOCK)
        status, headers, blob = self.request("GET", res["download"])
        self.assertEqual(status, 200)
        self.assertEqual(int(headers["Content-Length"]), len(blob))
        self.assertEqual(len(blob), res["packed"])
        mid = os.path.join(self.tmp.name, "d.moc5s")
        out = os.path.join(self.tmp.name, "d.bin")
        _write(mid, blob)
        S.decompress_stream(mid, out)
        self.assertEqual(_read(out), data)
        # the link stays usable for a second download
        again = self.request("GET", res["download"])
        self.assertEqual(again[0], 200)
        self.assertEqual(again[2], blob)

    def test_a_sid_can_never_be_a_path(self):
        for bad in ("../etc", "A" * 32, "0" * 31, "0" * 33):
            with self.subTest(sid=bad):
                status, _h, _b = self.request(
                    "POST", f"/api/upload?sid={bad}&last=1", b"x")
                self.assertEqual(status, 400)
                status, _h, _b = self.request(
                    "POST", f"/api/stream?sid={bad}&name=a.bin")
                self.assertEqual(status, 400)

    def test_stream_needs_an_upload(self):
        status, _h, _b = self.request(
            "POST", f"/api/stream?sid={'cd' * 16}&name=a.bin")
        self.assertEqual(status, 404)


class TableAndStoredTests(unittest.TestCase):
    """The column transform and the one-byte stored form."""

    def table(self, rows=300):
        out = ["id,name,city,amount,ts"]
        for i in range(rows):
            out.append(f"{i},user{i:05d},city{i % 37},{i * 3 % 997}.{i % 100:02d},1700{i:06d}")
        return "\n".join(out).encode()

    def test_transform_round_trips_and_shrinks(self):
        import moc5_tab as T
        for data in (self.table(), self.table() + b"\n", self.table().replace(b"\n", b"\r\n")):
            enc = T.encode(data)
            self.assertIsNotNone(enc)
            self.assertEqual(T.decode(enc, len(data)), data)

    def test_transform_declines_what_it_cannot_reverse(self):
        import moc5_tab as T
        quoted = self.table().replace(b"user", b'"us,er')
        ragged = self.table() + b"\n1,2"
        for data in (quoted, ragged, TEXT[:5000], bytes(range(256)) * 8, b""):
            self.assertIsNone(T.encode(data))

    def test_transform_handles_awkward_fields(self):
        import moc5_tab as T
        rng = random.Random(5)
        for trial in range(40):
            rows = ["a,b,c"]
            for i in range(30):
                rows.append(",".join([
                    str(rng.choice([0, 7, 10, 2 ** 40, i])),
                    rng.choice(["", "x", "007", "7", "a1b22", "v1.2.3"]),
                    str(i).zfill(rng.choice([1, 4]))]))
            data = "\n".join(rows).encode() * 1
            enc = T.encode(data)
            if enc is not None:
                self.assertEqual(T.decode(enc, len(data)), data, rows[:4])

    def test_table_container_round_trips(self):
        data = self.table(400)
        blob, tag, _entry = R.ship_best(data, fast=True)
        self.assertEqual(tag, "table")
        self.assertEqual(R.decompress_lz(blob), data)
        self.assertEqual(V.decompress(blob), data)
        self.assertLess(len(blob), len(zlib.compress(data, 9)) // 20)

    def test_forged_table_container_is_refused(self):
        import moc5_tab as T
        enc = T.encode(self.table())
        for bad in (enc[:-5], enc + b"x", b"\x01\x00\xff\xff\xff\xff\x0f\x02"):
            with self.assertRaises(ValueError):
                T.decode(bad, 10_000_000)
        inner = R.ship_best(self.table(), fast=True)[0]
        nested = R.HEADER.pack(R.MAGIC, R.TABLE_MODE, 0, 0, 0, 0, 100, 0, 0) + inner
        with self.assertRaises(ValueError):
            R.decompress_lz(R.HEADER.pack(R.MAGIC, R.TABLE_MODE, 0, 0, 0, 0, 100, 0, 0)
                            + nested)

    def test_incompressible_data_costs_one_byte(self):
        rng = random.Random(9)
        data = bytes(rng.randrange(256) for _ in range(5000))
        blob, tag, _entry = R.ship_best(data, fast=True)
        self.assertEqual((tag, len(blob)), ("stored", len(data) + 1))
        self.assertEqual(R.decompress_lz(blob), data)
        self.assertEqual(V.decompress(blob), data)
        self.assertEqual(R.decompress_lz(R.ship_best(b"", fast=True)[0]), b"")


class PruningTests(unittest.TestCase):
    """Prefix screening drops losing candidates without changing short inputs."""

    def test_short_inputs_are_never_screened(self):
        resid = TEXT[:20000]
        self.assertIsNone(R._screen_keys(resid, R.AXIS_NONE, len(resid), 1, 1,
                                         R.LZ_COMBOS, R.LZ_SHIFTS, None))

    def test_screen_keeps_the_prefix_winner_and_drops_clear_losers(self):
        if R._lit_c_lib() is None:
            self.skipTest("moc5_lit.c is not built on this host")
        data = (TEXT * 40)[:R.PRUNE_MIN + 1000]
        keep = R._screen_keys(data, R.AXIS_NONE, len(data), 1, 1,
                              R.LZ_COMBOS, R.LZ_SHIFTS, None)
        everything = {(od, sb, lm, mm, sh) for od, sb, lm, mm in R.LZ_COMBOS
                      for sh in R._shifts_for(lm, R.LZ_SHIFTS)}
        self.assertTrue(keep and keep < everything)
        sizes = {k: len(R.encode_lz(data[:R.PROBE_BYTES], 1, 1, *k[:4], k[4]))
                 for k in everything}
        self.assertIn(min(sizes, key=sizes.get), keep)


class LargeInputTests(unittest.TestCase):
    """Sizes one container cannot hold: refuse them, and let the stream carry them."""

    def test_one_container_refuses_over_the_declared_limit(self):
        for n in (V.MAX_DECLARED + 1, 200 * 10**9):
            with self.subTest(n=n):
                with self.assertRaises(ValueError) as caught:
                    V.check_input_size(n)
                self.assertIn("moc5_stream", str(caught.exception))
        V.check_input_size(V.MAX_DECLARED)        # the limit itself is accepted

    def test_stream_trailer_carries_200_gb(self):
        total = 200 * 10**9
        packed = S.TRAILER.pack(S.TAG_END, 0, total, bytes(32))
        self.assertEqual(S.TRAILER.unpack(packed)[2], total)

    def test_stream_block_over_the_record_limit_is_refused(self):
        with self.assertRaises(ValueError):
            S.compress_stream(__file__, os.devnull, block=V.MAX_DECLARED + 1)

    def test_declared_total_reads_the_trailer(self):
        import tempfile
        data = bytes(range(256)) * 300
        with tempfile.TemporaryDirectory() as tmp:
            src, mid = os.path.join(tmp, "a"), os.path.join(tmp, "a.moc5s")
            _write(src, data)
            S.compress_stream(src, mid, block=4096)
            self.assertEqual(S.declared_total(mid), len(data))


class ProductionOnlyTests(unittest.TestCase):
    """Part 71: MOC5 is the only encoder that writes a shipped file.

    ZLIB, Brotli and LZMA stay in the comparison bench.  These tests fail if a
    production path can reach them, and they check the one rule that must hold
    for every input: decode(encode(F)) == F.
    """

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name

    def path(self, name):
        return os.path.join(self.dir, name)

    def kinds(self):
        """One input of each kind the plan names, small enough for a test."""
        return {
            "text": TEXT[:6000],
            "image": synth_raster(48, 48),
            "csv": (b"id,value\n" + b"".join(b"%d,%d\n" % (i, i // 3)
                                            for i in range(300))),
            "volume": bytes(64) * 40 + bytes(range(256)) * 8,
            "random": bytes(random.Random(11).randrange(256)
                            for _ in range(4000)),
            "empty": b"",
        }

    def test_every_kind_round_trips_through_the_stream(self):
        for name, data in self.kinds().items():
            with self.subTest(kind=name):
                src, mid, out = (self.path(n) for n in ("a", "a.moc5s", "b"))
                _write(src, data)
                res = S.compress_stream(src, mid, block=4096)
                S.decompress_stream(mid, out)
                self.assertEqual(_read(out), data)
                self.assertTrue(res.get("verified"))

    def test_a_large_file_is_moc_or_stored_block_by_block(self):
        src, mid = self.path("big"), self.path("big.moc5s")
        _write(src, TEXT * 4)
        res = S.compress_stream(src, mid, block=8192)
        self.assertEqual(res["bytes"], len(TEXT) * 4)
        for tag, count in res["blocks"].items():
            if count:
                self.assertIn(tag, (S.TAG_STORED, S.TAG_MOC5))
        self.assertEqual(res["blocks"][S.TAG_DEFLATE], 0)

    def test_the_stream_cannot_reach_the_comparison_chooser(self):
        src, mid = self.path("a"), self.path("a.moc5s")
        _write(src, TEXT[:4000])
        boom = AssertionError("comparison chooser used")
        with mock.patch.object(V, "pick_container", side_effect=boom), \
                mock.patch.object(R, "pick_container", side_effect=boom):
            S.compress_stream(src, mid, block=4096)
        S.decompress_stream(mid, self.path("out"))
        self.assertEqual(_read(self.path("out")), TEXT[:4000])

    def test_the_deflate_codec_is_only_for_the_bench(self):
        """It still works when named, and a reader still takes old files."""
        src, mid, out = self.path("a"), self.path("a.moc5s"), self.path("b")
        _write(src, TEXT[:4000])
        res = S.compress_stream(src, mid, block=4096, codec="deflate")
        self.assertGreater(res["blocks"][S.TAG_DEFLATE], 0)
        S.decompress_stream(mid, out)
        self.assertEqual(_read(out), TEXT[:4000])

    def test_an_old_deflate_stream_still_decodes(self):
        import hashlib
        data = TEXT[:3000]
        body = zlib.compress(data, 9)
        raw = (S.HDR.pack(S.MAGIC, 4096, 0)
               + S.REC.pack(S.TAG_DEFLATE, len(body)) + body
               + S.TRAILER.pack(S.TAG_END, 0, len(data),
                                hashlib.sha256(data).digest()))
        src, out = self.path("old.moc5s"), self.path("old.out")
        _write(src, raw)
        S.decompress_stream(src, out)
        self.assertEqual(_read(out), data)

    def test_the_search_effort_cuts_its_block_to_the_limit(self):
        src, mid = self.path("a"), self.path("a.moc5s")
        _write(src, TEXT[:3000])
        res = S.compress_stream(src, mid, block=1 << 20, effort="search",
                                moc5_limit=4096)
        self.assertEqual(res["block"], 4096)

    def test_the_bench_ships_moc_only_and_keeps_rivals_as_numbers(self):
        import serve_bench
        data = TEXT[:1500]
        boom = AssertionError("comparison chooser used")
        with mock.patch.object(V, "pick_container", side_effect=boom), \
                mock.patch.object(R, "pick_container", side_effect=boom):
            res = serve_bench.run(data, fast=True)
        self.assertEqual(R.decompress_lz(res["container"]), data)
        mode = V.HEADER.unpack_from(res["container"], 0)[1] \
            if res["container"][:1] != bytes([V.STORED_TAG]) else None
        self.assertNotIn(mode, (V.BROTLI_MODE, V.FILTER_MODE))
        self.assertGreater(res["zlib"], 0)
        self.assertIn("lzma", res)

    def test_the_compress_command_writes_moc_only(self):
        src, dst = self.path("a.bin"), self.path("a.moc5r")
        data = TEXT[:2000]
        _write(src, data)
        R.main(["compress", src, dst])
        blob = _read(dst)
        self.assertEqual(R.decompress_lz(blob), data)
        if blob[:4] == R.MAGIC:
            mode = V.HEADER.unpack_from(blob, 0)[1]
            self.assertNotIn(mode, (2, V.BROTLI_MODE, V.FILTER_MODE))

    def test_an_unknown_effort_is_refused(self):
        with self.assertRaises(ValueError):
            R.production(TEXT[:100], effort="fastest")

    def test_the_page_and_launcher_use_the_production_encoder(self):
        with open(os.path.join(HERE, "site", "public", "py", "engine.py"),
                  encoding="utf-8") as fi:
            self.assertIn("moc_only", fi.read())
        with open(os.path.join(HERE, "launch.py"), encoding="utf-8") as fi:
            self.assertIn("M.moc_only", fi.read())


class IsolationTests(unittest.TestCase):
    """Part 72: with the bench switched off, every shipped mode is MOC's.

    The audit (`runs/isolation_audit.py`) runs each path with the comparison
    choosers replaced by a stub that raises.  This keeps a fast version of it in
    the suite: a container that comes from deflate, Brotli or LZMA fails here.
    """

    OK_MODES = {3, 4, R.TABLE_MODE, R.DELTA_MODE}

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def path(self, name):
        return os.path.join(self.tmp.name, name)

    def assert_moc_only(self, blob):
        if blob[:1] == bytes([V.STORED_TAG]):
            return "stored"
        self.assertEqual(blob[:4], R.MAGIC)
        mode = V.HEADER.unpack_from(blob, 0)[1]
        self.assertIn(mode, self.OK_MODES)
        if mode in (R.TABLE_MODE, R.DELTA_MODE):
            inner = V.HEADER.unpack_from(blob, R.HEADER.size)[1]
            self.assertIn(inner, self.OK_MODES)
        return mode

    def test_every_production_entry_ships_moc_or_stored(self):
        raster = synth_raster(24, 24)
        table = b"id,value\n" + b"".join(b"%d,%d\n" % (i, i // 3)
                                          for i in range(200))
        rng = random.Random(72)
        random17 = bytes(rng.randrange(256) for _ in range(17 * 1024))
        for data in (TEXT, raster, table, random17, b""):
            with self.subTest(bytes=len(data)):
                for effort in ("search", "fast"):
                    with mock.patch.object(V, "pick_container",
                                           side_effect=RuntimeError("chooser")):
                        blob, _tag = R.production(data, effort)
                    self.assertEqual(V.decompress(blob), data)
                    self.assert_moc_only(blob)
                blob, _tag, _entry = R.moc_only(data)
                self.assertEqual(V.decompress(blob), data)
                self.assert_moc_only(blob)

    def test_the_stream_ships_moc_or_stored(self):
        src, mid = self.path("a"), self.path("a.moc5s")
        _write(src, TEXT)
        with mock.patch.object(V, "pick_container",
                               side_effect=RuntimeError("chooser")):
            res = S.compress_stream(src, mid, block=4096)
        self.assertEqual(res["blocks"][S.TAG_DEFLATE], 0)
        self.assertEqual(res["blocks"][S.TAG_STORED]
                         + res["blocks"][S.TAG_MOC5], -(-len(TEXT) // 4096))

    def test_the_bench_ships_moc_while_it_measures_the_rivals(self):
        import serve_bench
        boom = RuntimeError("chooser")
        with mock.patch.object(V, "pick_container", side_effect=boom), \
                mock.patch.object(R, "pick_container", side_effect=boom):
            res = serve_bench.run(TEXT[:1500], fast=True)
        self.assert_moc_only(res["container"])
        self.assertEqual(R.decompress_lz(res["container"]), TEXT[:1500])

    def test_stored_is_the_answer_when_moc_cannot_shrink(self):
        rng = random.Random(71)
        data = bytes(rng.randrange(256) for _ in range(17 * 1024))
        blob, tag = R.production(data, "search")
        self.assertEqual(tag, "stored")
        self.assertEqual(blob, bytes([V.STORED_TAG]) + data)


class HostileInputTests(unittest.TestCase):
    """Forged containers fail with ValueError, quickly, without huge allocations."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def header(self, mode, axis=0, order=4, slot_bits=2, packed=4, n=100, gx=10, gy=10):
        return R.HEADER.pack(R.MAGIC, mode, axis, order, slot_bits, packed, n, gx, gy)

    def test_oversized_declared_length_is_refused(self):
        for mode in (2, 3, 4):
            with self.subTest(mode=mode):
                with self.assertRaises(ValueError):
                    R.decompress_lz(self.header(mode, n=4_000_000_000) + b"\0" * 16)

    def test_bad_header_fields_are_refused(self):
        bad = [dict(mode=4, slot_bits=30), dict(mode=4, order=200),
               dict(mode=4, packed=16 * 5 + 3), dict(mode=4, packed=16 * 6 + 3), dict(mode=4, axis=77),
               dict(mode=4, gx=0), dict(mode=3, gy=0)]
        for kw in bad:
            with self.subTest(**kw):
                with self.assertRaises(ValueError):
                    R.decompress_lz(self.header(**kw) + b"\0" * 16)

    def test_deflate_bomb_is_bounded(self):
        import zlib
        bomb = zlib.compress(bytes(50_000_000), 9)          # ~50 KB -> 50 MB
        blob = self.header(2, n=1000) + bomb
        with self.assertRaises(ValueError):
            R.decompress_lz(blob)

    def test_brotli_bomb_is_bounded(self):
        if V._brotli is None:
            self.skipTest("brotli module not installed")
        import brotli
        bomb = brotli.compress(bytes(50_000_000), quality=11)   # ~50 KB -> 50 MB
        blob = self.header(5, n=1000, gx=0, gy=0) + bomb
        with self.assertRaises(ValueError):
            V.decompress(blob)

    def test_filtered_bomb_is_bounded(self):
        data = bytes(4_000_000)
        for backend in (V.BACKEND_LZMA, V.BACKEND_BROTLI):
            if backend == V.BACKEND_BROTLI and V._brotli is None:
                continue
            with self.subTest(backend=backend):
                blob = V.filtered_blob(data, V.FILTER_DELTA, backend)
                self.assertIsNotNone(blob)
                payload = blob[V.HEADER.size:]
                forged = self.header(7, n=1000) + payload     # declares 1 KB
                with self.assertRaises(ValueError):
                    V.decompress(forged)
                # The honest container still decodes.
                self.assertEqual(V.decompress(blob), data)

    def test_stream_bomb_block_is_bounded(self):
        import hashlib
        import struct
        import zlib
        body = zlib.compress(bytes(20_000_000), 9)
        raw = (S.HDR.pack(S.MAGIC, 4096, 0) + S.REC.pack(S.TAG_DEFLATE, len(body)) + body
               + S.TRAILER.pack(S.TAG_END, 0, 0, hashlib.sha256().digest()))
        src, out = (os.path.join(self.tmp.name, n) for n in ("bomb.moc5s", "out.bin"))
        _write(src, raw)
        with self.assertRaises(ValueError):
            S.decompress_stream(src, out)

    def test_failed_stream_decode_leaves_no_output(self):
        data = bytes(range(256)) * 64
        src, mid, out = (os.path.join(self.tmp.name, n) for n in ("a", "a.moc5s", "a.out"))
        _write(src, data)
        S.compress_stream(src, mid, block=4096)
        blob = bytearray(_read(mid))
        blob[-40] ^= 0xFF                                   # break the trailer hash
        _write(mid, bytes(blob))
        with self.assertRaises(ValueError):
            S.decompress_stream(mid, out)
        self.assertFalse(os.path.exists(out))
        self.assertFalse(os.path.exists(out + ".partial"))

    def test_good_container_still_round_trips(self):
        data = bytes(range(200)) * 50
        for blob in (R.compress_rc(data), R.HEADER.pack(R.MAGIC, 2, 0, 0, 0, 0, len(data), 0, 0)
                     + __import__("zlib").compress(data)):
            self.assertEqual(R.decompress_lz(blob), data)


class MocOnlyTests(unittest.TestCase):
    """Part 68: the engine ships MOC's own codec and nothing else."""

    def test_moc_only_never_ships_a_foreign_codec(self):
        raster = synth_raster(64, 64)
        for data in (TEXT, raster, b"", bytes(64)):
            blob, tag, _entry = R.moc_only(data, 1, (R.LZ_COMBOS,))
            self.assertIn(tag, ("search", "delta+search", "table", "stored"))
            self.assertEqual(V.decompress(blob), data)
            if tag == "stored":          # empty and incompressible input
                self.assertEqual(blob, bytes([V.STORED_TAG]) + data)
                continue
            mode = V.HEADER.unpack_from(blob, 0)[1]
            self.assertNotIn(mode, (2, V.BROTLI_MODE, V.FILTER_MODE))
            if mode in (R.TABLE_MODE, R.DELTA_MODE):
                inner = V.HEADER.unpack_from(blob, R.HEADER.size)[1]
                self.assertNotIn(inner, (2, V.BROTLI_MODE, V.FILTER_MODE))

    def test_delta_container_round_trips(self):
        data = bytes((i * 7) % 256 for i in range(3000))
        inner = R.compress_lz(V.delta1_encode(data), fallback=False)
        blob = R.HEADER.pack(R.MAGIC, R.DELTA_MODE, 0, 0, 0, 0, len(data), 0, 0) + inner
        self.assertEqual(V.decompress(blob), data)
        self.assertEqual(R.decompress_lz(blob), data)

    def test_a_nested_delta_container_is_refused(self):
        data = b"abc" * 20
        inner = R.HEADER.pack(R.MAGIC, R.DELTA_MODE, 0, 0, 0, 0, len(data), 0, 0)
        blob = R.HEADER.pack(R.MAGIC, R.DELTA_MODE, 0, 0, 0, 0, len(data), 0, 0) + inner
        with self.assertRaises(ValueError):
            R.decompress_lz(blob)

    def test_delta_hint_reads_a_ramp_and_refuses_noise(self):
        ramp = bytes((i * 3) % 251 for i in range(70000))
        self.assertTrue(R._delta_hint(ramp))
        noise = bytes(random.Random(7).randrange(256) for _ in range(65536))
        self.assertFalse(R._delta_hint(noise))

    def test_the_delta_candidate_starts_at_64_kib(self):
        self.assertEqual(R.DELTA_MIN, 1 << 16)


if __name__ == "__main__":
    unittest.main(verbosity=2 if "-q" not in sys.argv else 1)
