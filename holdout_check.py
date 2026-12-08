"""Independent check of the literal model's tuned constants.

The constants in `moc5_rc.py` (CTR_SHIFT, APM1_SHIFT, APM2_SHIFT, MIX_SHIFT) were
tuned on table.csv and text.bin, and both sweeps had narrow optima, so they are
checked here against two samples that are deliberately outside the benchmark
corpus:

  text2.bin  the *tail* of the same stdlib walk that produced text.bin, so the
             two samples share no source files;
  csv2.csv   a synthetic log table with a different shape from table.csv
             (fibre: six fields, mostly numeric, variable row length).

Nothing is written to corpus/ or results/, so the published benchmark keeps its
own five files.

    python3 holdout_check.py              # build if missing, then sweep
    python3 holdout_check.py --build-only # just (re)build the two samples
"""

import lzma
import os
import random
import sys
import zlib

import moc5_rc as R

HERE = os.path.dirname(os.path.abspath(__file__))
HOLDOUT = os.path.join(HERE, "holdout")
CSV_SEED = 20261206
TARGET = 161_752          # same size as text.bin, so the two are comparable


def stdlib_py() -> list[str]:
    files = []
    for root in (os.path.join(sys.base_prefix, "lib", "python" + sys.version[:3]),
                 os.path.join(sys.base_prefix, "lib")):
        if not os.path.isdir(root):
            continue
        for dirpath, _, names in os.walk(root):
            for name in sorted(names):
                if name.endswith(".py"):
                    files.append(os.path.join(dirpath, name))
        if files:
            break
    return files


def build_text2() -> bytes:
    """Reverse-sorted walk: the end of the list text.bin took its head from."""
    chunks, size = [], 0
    for path in sorted(stdlib_py(), reverse=True):
        try:
            with open(path, "rb") as fh:
                blob = fh.read()
        except OSError:
            continue
        chunks.append(blob)
        size += len(blob)
        if size > TARGET + 10_000:
            break
    return b"\n".join(chunks)[:TARGET]


def build_csv2() -> bytes:
    rnd = random.Random(CSV_SEED)
    services = [b"api-gw", b"auth", b"billing", b"search", b"cache", b"worker"]
    levels = [b"INFO", b"WARN", b"ERROR"]
    rows = [b"ts,level,service,latency_ms,bytes,status"]
    size = len(rows[0])
    i = 0
    while size < TARGET - 700:
        level = levels[rnd.randrange(3)]
        status = 200 if level != b"ERROR" else rnd.choice([500, 502, 503])
        row = b"%d,%s,%s,%d,%d,%d" % (
            1735700000 + i * 7 + rnd.randrange(7),
            level,
            services[rnd.randrange(6)],
            rnd.randrange(1, 600),
            rnd.randrange(200, 90000),
            status,
        )
        rows.append(row)
        size += len(row) + 1
        i += 1
    return b"\n".join(rows)


def build() -> list[tuple[str, str]]:
    os.makedirs(HOLDOUT, exist_ok=True)
    text2 = os.path.join(HOLDOUT, "text2.bin")
    csv2 = os.path.join(HOLDOUT, "csv2.csv")
    with open(text2, "wb") as fh:
        fh.write(build_text2())
    with open(csv2, "wb") as fh:
        fh.write(build_csv2())
    return [("text2.bin", text2), ("csv2.csv", csv2)]


SHIPPED = {"c": 1, "m": 17, "a1": 5, "a2": 4}
RANGES = (("CTR_SHIFT", "c", (0, 1, 2, 3)),
          ("MIX_SHIFT", "m", (15, 16, 17, 18, 19)),
          ("APM1_SHIFT", "a1", (4, 5, 6)),
          ("APM2_SHIFT", "a2", (3, 4, 5)))


def sweep(name: str, path: str) -> None:
    data = open(path, "rb").read()
    zl, lz = len(zlib.compress(data, 9)), len(lzma.compress(data))
    ranked = R.rank_predictors(data)
    axis, gx, gy = ranked[0][1], ranked[0][2], ranked[0][3]
    # pick the literal-model combo the way lzbench does: smallest of the lit=2 entries
    base, combo = min((len(R.compress_lz(data, axis, gx, gy, level=9, fallback=False,
                                         combos=(c,), shifts=(R.DEFAULT_SHIFTS,))), c)
                      for c in ((3, 2, 2, 3), (3, 2, 2, 6)))
    print(f"\n== {name} ({len(data)} B, zlib {zl}, lzma {lz})")
    print(f"   config: axis {R.AXES[axis]} {gx}x{gy}, "
          f"combo {combo[0]}/{combo[1]}/{combo[2]}/{combo[3]}")
    print(f"   shipped 1/5/4/17 -> {base} ({100.0 * (zl - base) / zl:+.2f}% vs zlib)")

    def size(**kw) -> int:
        sh = (kw.get("c", 1), kw.get("a1", 5), kw.get("a2", 4), kw.get("m", 17))
        return len(R.compress_lz(data, axis, gx, gy, level=9, fallback=False,
                                 combos=(combo,), shifts=(sh,)))

    for label, key, values in RANGES:
        res = {v: size(**{key: v}) for v in values}
        best = min(res, key=res.get)
        ok = res[SHIPPED[key]] <= res[best]
        note = "shipped optimal" if ok else f"BETTER {best} = {res[best]}"
        print("   %-11s" % label + "".join(f"  {v}:{res[v]}" for v in values)
              + f"   -> {note}", flush=True)


def main() -> None:
    paths = build()
    if "--build-only" in sys.argv:
        for name, path in paths:
            print(f"{name}: {os.path.getsize(path)} B")
        return
    for name, path in paths:
        sweep(name, path)


if __name__ == "__main__":
    main()
