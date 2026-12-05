#!/usr/bin/env python3
"""Regression tests for the MOC 5.0 engine.

    python3 tests.py          # verbose
    python3 tests.py -q       # quiet

These are round-trip and behaviour tests, not golden-value tests: sizes depend on
tuning constants that are expected to change, while "lossless" and "never expands
past the header" must always hold.
"""

from __future__ import annotations

import os
import random
import sys
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import moc5_rc as R          # noqa: E402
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

    def test_rolz_container_roundtrip(self):
        for data in (b"", b"q" * 300, TEXT, os.urandom(1000)):
            for combo in R.LZ_COMBOS:
                with self.subTest(n=len(data), combo=combo):
                    blob = R.compress_lz(data, R.AXIS_NONE, 1, 1,
                                         fallback=False, combos=(combo,))
                    self.assertEqual(R.decompress_lz(blob), data)


class BehaviourTests(unittest.TestCase):
    def test_never_expands_past_header_on_random_data(self):
        data = os.urandom(20000)
        limit = len(zlib.compress(data, 9)) + V.HEADER.size
        self.assertLessEqual(len(V.compress(data, "delta", axis=5)), limit)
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


if __name__ == "__main__":
    unittest.main(verbosity=2 if "-q" not in sys.argv else 1)
