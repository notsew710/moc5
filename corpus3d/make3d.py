#!/usr/bin/env python3
"""Deterministic 3D / spatial test set for corpus3d/ (no downloads, stdlib only).

    python3 runs/make3d.py

Writes, and rewrites byte for byte on every run:

    mesh.obj      ASCII OBJ, sphere with 6-decimal vertices and triangular faces
    cloud.ply     binary little-endian PLY, float32 xyz on a noisy sphere surface
    voxels.bin    uint8 64x64x64 voxel grid, a sphere with a sine pattern
    points.las    LAS-like header + 15-byte point records (int32 xyz, uint16
                  intensity, uint8 return), scaled coordinates
    slices.bin    uint16 volume, 48 slices of 96x96, a bright organ plus noise
"""

from __future__ import annotations

import math
import os
import random
import struct

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "corpus3d")
TAU = 2.0 * math.pi


def mesh(path: str, stacks: int = 40, slices: int = 80) -> None:
    lines = ["# sphere: %d stacks x %d slices, unit radius, 6 decimals\n" % (stacks, slices)]
    for i in range(1, stacks):
        theta = math.pi * i / stacks
        st, ct = math.sin(theta), math.cos(theta)
        for j in range(slices):
            phi = TAU * j / slices
            lines.append("v %.6f %.6f %.6f\n" % (st * math.cos(phi), ct, st * math.sin(phi)))
    for i in range(stacks - 2):
        a = i * slices
        b = (i + 1) * slices
        for j in range(slices):
            k = (j + 1) % slices
            lines.append("f %d %d %d\n" % (a + j + 1, b + j + 1, b + k + 1))
            lines.append("f %d %d %d\n" % (a + j + 1, b + k + 1, a + k + 1))
    open(path, "w", newline="\n").write("".join(lines))


def cloud(path: str, count: int = 21_000) -> None:
    rng = random.Random(11)
    head = ("ply\nformat binary_little_endian 1.0\n"
            "element vertex %d\nproperty float x\nproperty float y\nproperty float z\n"
            "end_header\n" % count)
    body = bytearray()
    for _ in range(count):
        theta = math.acos(1.0 - 2.0 * rng.random())
        phi = TAU * rng.random()
        r = 1.0 + rng.gauss(0.0, 0.004)
        body += struct.pack("<fff", r * math.sin(theta) * math.cos(phi),
                            r * math.cos(theta), r * math.sin(theta) * math.sin(phi))
    open(path, "wb").write(head.encode() + bytes(body))


def voxels(path: str, n: int = 64) -> None:
    out = bytearray(n * n * n)
    c = (n - 1) / 2.0
    for z in range(n):
        for y in range(n):
            for x in range(n):
                dx, dy, dz = x - c, y - c, z - c
                r = math.sqrt(dx * dx + dy * dy + dz * dz)
                inside = r < n * 0.42
                v = 0
                if inside:
                    v = int(128 + 96 * math.sin(r * 0.55) * math.cos(dz * 0.4))
                    v = max(1, min(255, v))
                out[(z * n + y) * n + x] = v
    open(path, "wb").write(bytes(out))


def points(path: str, count: int = 16_600) -> None:
    """LAS-like: 227-byte header, then records of 3 x int32, uint16, uint8."""
    rng = random.Random(23)
    head = bytearray(227)
    head[0:4] = b"LASF"
    head[24] = 1                         # version major
    head[25] = 2                         # version minor
    struct.pack_into("<H", head, 94, 15)          # bytes per point record
    struct.pack_into("<I", head, 96, count)       # legacy point count
    struct.pack_into("<HH", head, 98, 2, 0)       # x/y returns
    rec = bytearray()
    for _ in range(count):
        t = rng.uniform(0.0, math.pi)
        p = rng.uniform(0.0, TAU)
        x = 1000.0 * 40.0 * math.sin(t) * math.cos(p) + rng.gauss(0, 0.5)
        y = 1000.0 * 40.0 * math.cos(t) + rng.gauss(0, 0.5)
        z = 1000.0 * 12.0 * math.sin(t) * math.sin(p) + rng.gauss(0, 0.5)
        rec += struct.pack("<iiiHB", int(x), int(y), int(z),
                           int(2000 + 1500 * rng.random()), 1 + rng.randrange(3))
    open(path, "wb").write(bytes(head) + bytes(rec))


def slices(path: str, nz: int = 48, ny: int = 96, nx: int = 96) -> None:
    rng = random.Random(37)
    out = bytearray(nz * ny * nx * 2)
    cx, cy, cz = nx / 2.0, ny / 2.0, nz / 2.0
    for z in range(nz):
        for y in range(ny):
            for x in range(nx):
                r = math.sqrt((x - cx) ** 2 + (y - cy) ** 2 + (z - cz) ** 2)
                v = 1800 if r < 22 else 300 + int(80 * math.sin(x * 0.3) * math.cos(y * 0.2))
                v += rng.randrange(9)              # sensor noise
                struct.pack_into("<H", out, ((z * ny + y) * nx + x) * 2, v & 0xFFFF)
    open(path, "wb").write(bytes(out))


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    made = [("mesh.obj", lambda p: mesh(p)),
            ("cloud.ply", lambda p: cloud(p)),
            ("voxels.bin", lambda p: voxels(p)),
            ("points.las", lambda p: points(p)),
            ("slices.bin", lambda p: slices(p))]
    for name, fn in made:
        path = os.path.join(OUT, name)
        fn(path)
        print(f"{name:12s} {os.path.getsize(path):9d} bytes")
    print("total", sum(os.path.getsize(os.path.join(OUT, n)) for n, _ in made), "bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
