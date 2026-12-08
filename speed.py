"""Throughput of the shipped pipeline, next to zlib level 9 ("zip").

Two numbers per file, because they are different things:

  encode+search   the configuration search the benchmark actually performs
                  (best predictor geometry, then LZ_COMBOS x LZ_SHIFTS), i.e.
                  what a caller of `compress_lz(...)` with the default search pays
  encode+decode   per-file encode with the winning configuration, and decode

zlib level 9 is timed on the same bytes.  Throughput is MB/s using 10^6 bytes/s,
best of `--repeat` runs (small files, so the minimum is the least noisy stat).

    python3 speed.py [--repeat N]
"""

import sys
import zlib

import moc5_rc as R

CORPUS = ("text.bin", "table.csv", "raster.bin", "volume3d.bin", "noise.bin")


def mbps(nbytes, seconds):
    return nbytes / seconds / 1e6 if seconds > 0 else float("inf")


def shipped(data):
    """The default search plus the deflate fallback: what `compress_lz` would emit."""
    entry = R.lz_best_file(data, grids=(R.LZ_COMBOS,))[0]
    plain = (R.HEADER.pack(R.MAGIC, 2, 0, 0, 0, 0, len(data), 0, 0)
             + zlib.compress(data, 9))
    if entry is None:            # incompressible: the search was skipped altogether
        return plain
    blob = entry[0]
    return plain if len(plain) < len(blob) else blob


def main(argv):
    repeat = 3
    if "--repeat" in argv:
        repeat = int(argv[argv.index("--repeat") + 1])

    print(f"repeat={repeat}, MB/s = 10^6 bytes/s, best of {repeat} runs\n")
    head = (f"{'file':<14}{'bytes':>9}{'zlib9':>9}{'engine':>9}"
            f"{'zlib enc':>10}{'engine enc':>12}{'zlib dec':>10}{'engine dec':>12}"
            f"{'enc x':>7}{'dec x':>7}")
    print(head)
    print("-" * len(head))
    tot = dict(n=0, zenc=0.0, eenc=0.0, zdecm=0.0, edecm=0.0, zsize=0, esize=0)

    for name in CORPUS:
        data = open("corpus/" + name, "rb").read()
        n = len(data)

        t_search, blob = R.best_time(lambda: shipped(data), 1)
        t_zenc, _ = R.best_time(lambda: zlib.compress(data, 9), repeat)
        t_edec, _ = R.best_time(lambda: R.decompress_lz(blob), repeat)
        zblob = zlib.compress(data, 9)
        t_zdec, _ = R.best_time(lambda: zlib.decompress(zblob), repeat)

        # encode with the per-file choice already made (no search)
        magic, mode, axis, od, sb, packed, _n, gx, gy = R.HEADER.unpack_from(blob, 0)
        if mode == 4:
            lit = (packed & 0x7F) // 16
            mm = (packed & 0x7F) % 16
            sh = R.unpack_shifts(blob[R.HEADER.size:R.HEADER.size + 2]) if lit == 2 else R.DEFAULT_SHIFTS
            t_eenc, _ = R.best_time(lambda: R.compress_lz(
                data, axis, gx, gy, level=9, fallback=True,
                combos=((od, sb, lit, mm),), shifts=(sh,)), 1)
        else:
            t_eenc = t_search   # fell back to deflate: the search is the deflate call

        ze, ee = mbps(n, t_zenc), mbps(n, t_eenc)
        zd, ed = mbps(n, t_zdec), mbps(n, t_edec)
        print(f"{name:<14}{n:>9}{len(zblob):>9}{len(blob):>9}"
              f"{ze:>10.1f}{ee:>12.2f}{zd:>10.1f}{ed:>12.2f}"
              f"{ze / ee if ee else 0:>7.0f}{zd / ed if ed else 0:>7.0f}", flush=True)
        tot["n"] += n
        tot["zenc"] += t_zenc
        tot["eenc"] += t_eenc
        tot["zdecm"] += t_zdec
        tot["edecm"] += t_edec
        tot["zsize"] += len(zblob)
        tot["esize"] += len(blob)

    n = tot["n"]
    print("-" * len(head))
    ze, ee = mbps(n, tot["zenc"]), mbps(n, tot["eenc"])
    zd, ed = mbps(n, tot["zdecm"]), mbps(n, tot["edecm"])
    print(f"{'TOTAL':<14}{n:>9}{tot['zsize']:>9}{tot['esize']:>9}"
          f"{ze:>10.1f}{ee:>12.2f}{zd:>10.1f}{ed:>12.2f}"
          f"{ze / ee if ee else 0:>7.0f}{zd / ed if ed else 0:>7.0f}")
    print(f"\nslowdown vs zlib: encode {ze / ee:.1f}x (search path), decode {zd / ed:.1f}x")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
