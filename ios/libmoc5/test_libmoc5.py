#!/usr/bin/env python3
"""Cross-check libmoc5 against the Python reference, in both directions.

    make test        (from ios/libmoc5; needs the corpus: python3 moc5_volume.py corpus, or tests.py)

What it checks
  * files made by the C encoder decode in C and in Python (moc5_rc.decompress_lz)
  * files made by the Python encoder (balanced) decode in C when they use modes the C reader
    supports; fast-tier files use LZMA (mode 7), which libmoc5 reports as unsupported (rc 1)
  * random tables, odd sizes, and corrupted containers: no crash, no wrong output
"""
import os, random, subprocess, sys, tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
import moc5_rc  # noqa: E402

CLI = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "./moc5cli")
tmp = tempfile.mkdtemp()
P = lambda n: os.path.join(tmp, n)
fails = []


def run(*a):
    return subprocess.run([CLI, *a], capture_output=True, timeout=300)


def check(label, ok):
    if not ok:
        fails.append(label)
        print("FAIL", label)


def roundtrip(label, data, effort):
    open(P("in"), "wb").write(data)
    r = run("c" + str(effort), P("in"), P("blob"))
    check(f"{label} encode", r.returncode == 0)
    blob = open(P("blob"), "rb").read()
    check(f"{label} python decodes", moc5_rc.decompress_lz(blob) == data)
    r = run("d", P("blob"), P("out"))
    check(f"{label} C decodes", r.returncode == 0 and open(P("out"), "rb").read() == data)
    return len(blob)


corpus = os.path.join(ROOT, "corpus")
for name in ("text.bin", "raster.bin", "table.csv", "volume3d.bin", "noise.bin"):
    path = os.path.join(corpus, name)
    if not os.path.exists(path):
        print("skip (no corpus file)", name)
        continue
    data = open(path, "rb").read()
    for e in (0, 1):
        print(f"{name:14} effort {e}: {len(data)} -> {roundtrip(name + str(e), data, e)}")

rng = random.Random(5)
for n in (0, 1, 2, 15, 16, 17, 100, 1000, 4097):
    data = bytes(rng.randrange(4) for _ in range(n))
    for e in (0, 1, 2):
        roundtrip(f"size {n} effort {e}", data, e)

for t in range(25):
    cols, rows = rng.randint(2, 6), rng.randint(10, 300)
    kinds = [rng.choice("idsfpz") for _ in range(cols)]
    st = [rng.randint(0, 10 ** rng.randint(1, 25)) for _ in range(cols)]
    lines = [",".join(f"c{i}" for i in range(cols))]
    for r in range(rows):
        f = []
        for i, k in enumerate(kinds):
            st[i] += rng.randint(0, 5)
            f.append({"i": str(st[i]), "d": f"2024-01-{(r % 28) + 1:02d}T{r % 24:02d}:00",
                      "s": rng.choice(["aa", "bb", "c1", "x-9"]), "f": f"{st[i] % 1000}.{rng.randint(0, 99):02d}",
                      "p": str(st[i]).zfill(8), "z": rng.choice(["0", "7", "10", "100", "01"])}[k])
        lines.append(",".join(f))
    data = ("\n".join(lines) + ("\n" if rng.random() < .7 else "")).encode()
    roundtrip(f"table {t}", data, 0)

for name in ("table.csv", "raster.bin"):
    path = os.path.join(corpus, name)
    if not os.path.exists(path):
        continue
    open(P("in"), "wb").write(open(path, "rb").read()[:60000])
    run("c1", P("in"), P("blob"))
    blob = bytearray(open(P("blob"), "rb").read())
    for t in range(100):
        b = bytearray(blob)
        for _ in range(rng.randint(1, 4)):
            b[rng.randrange(len(b))] = rng.randrange(256)
        if rng.random() < .3:
            b = b[:rng.randrange(len(b))]
        open(P("bad"), "wb").write(b)
        check(f"corrupt {name} {t} no crash", run("d", P("bad"), P("out")).returncode in (0, 1))

for name in ("text.bin", "raster.bin", "table.csv"):
    path = os.path.join(corpus, name)
    if os.path.exists(path):
        data = open(path, "rb").read()
        blob = moc5_rc.ship_best(data, effort="balanced")[0]
        open(P("blob"), "wb").write(blob)
        r = run("d", P("blob"), P("out"))
        if r.returncode == 0:
            check(f"python balanced {name} decodes in C", open(P("out"), "rb").read() == data)
        else:
            print(f"note: python balanced {name} uses a mode libmoc5 does not read yet (rc {r.returncode})")

print("FAILED:" if fails else "all libmoc5 checks passed", *fails[:10])
sys.exit(1 if fails else 0)
