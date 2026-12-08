"""Sizes and speeds of MOC5 against the rest of the field, on the five corpus files.

MOC5's sizes are its shipped default configuration, read from
`results/lz_results.txt` (so they always match the benchmark artifact); every
codec, MOC5 included, is timed here, and every output is decompressed and
compared.

    pip install --user --break-system-packages brotli zstandard

    # lpaq1 (2007) and paq8px v217, the two context mixers
    curl -sSLO https://mattmahoney.net/dc/lpaq1.zip     # unzip absent: use python zipfile
    g++ -O2 -w -o lpaq1 lpaq1.cpp                       # used as: ./lpaq1 8 in out
    curl -sSL https://github.com/hxim/paq8px/archive/refs/heads/master.tar.gz | tar xz
    # then build paq8px-master per the report's Part 27 "Rebuilding it" block

    python3 codec_compare.py [--repeats N] [--lpaq PATH] [--paq8px PATH] [--out PATH]

Each external codec defaults to the repo root, then `runs/cm/`. A codec that is
not available loses its column, with the command that installs it on stderr; the
rest of the table is unaffected. Speeds are the median of N whole passes over
the corpus (default 3), so one unlucky pass does not set every ratio. MOC5 is
timed in those same passes, so its throughput comes from the same window as the
codecs it is divided by; the one-off configuration search each file needs is
paid outside the timed passes (see `moc5_plans`). The host is calibrated at the
start of each codec's passes and once at the end of them, so a drifting window
can be told from a codec that changed speed. The table is printed and written
to `results/codec_compare.txt` unless `--out` says otherwise.
"""

import argparse
import bz2
import lzma
import os
import statistics
import subprocess
import sys
import tempfile
import time
import zlib

MISSING = set()             # pip names whose import failed: their codec drops out

try:
    import brotli
except ImportError:
    brotli = None
    MISSING.add("brotli")
try:
    import zstandard
except ImportError:
    zstandard = None
    MISSING.add("zstandard")

FILES = ("text.bin", "table.csv", "raster.bin", "volume3d.bin", "noise.bin")
CLASS = {"text.bin": "text", "table.csv": "tabular", "raster.bin": "raster",
         "volume3d.bin": "volumetric", "noise.bin": "incompressible"}
PIP = "pip install --user --break-system-packages"
LPAQ_SETUP = ("lpaq1 not found (--lpaq PATH); get it with:\n"
              "  curl -sSLO https://mattmahoney.net/dc/lpaq1.zip\n"
              "  python3 -c \"import zipfile; zipfile.ZipFile('lpaq1.zip').extractall('.')\"\n"
              "  g++ -O2 -w -o lpaq1 lpaq1.cpp")
PAQ_SETUP = ("paq8px not found (--paq8px PATH); get it with:\n"
             "  curl -sSL https://github.com/hxim/paq8px/archive/refs/heads/master.tar.gz | tar xz\n"
             "  build paq8px-master/src with g++ (see Part 27, 'Rebuilding it')")
BROTLI_VERSION = getattr(brotli, "__version__", "?")
ZSTD_VERSION = getattr(zstandard, "__version__", "?")

# Codecs that run in this process, in column order.
# name: (provenance note, pip package it needs or None for stdlib, encode, decode).
# A note is only printed for a codec that ran, so its placeholders are filled.
LIB_CODECS = {
    "zlib -9": ("zlib -9 python", None,
                lambda d: zlib.compress(d, 9), zlib.decompress),
    "zstd -19": (f"zstd {ZSTD_VERSION} level 19 threads 1", "zstandard",
                 lambda d: zstandard.ZstdCompressor(level=19, threads=1).compress(d),
                 lambda d: zstandard.ZstdDecompressor().decompress(d)),
    "bzip2 -9": ("bzip2 -9 python", None,
                 lambda d: bz2.compress(d, 9), bz2.decompress),
    "xz -9e": ("xz -9e (lzma PRESET_EXTREME)", None,
               lambda d: lzma.compress(d, preset=9 | lzma.PRESET_EXTREME),
               lzma.decompress),
    "brotli -11": (f"brotli {BROTLI_VERSION} quality 11 lgwin 24", "brotli",
                   lambda d: brotli.compress(d, quality=11, lgwin=24),
                   lambda b: brotli.decompress(b)),
}

# Codecs that only speak files, appended after the ones above in this order.
# name: (provenance note, --flag suffix, default paths, pack argv, unpack argv,
#        setup help), the argv prefixes extending to `binary prefix in out`.
# paq8px's level 8 measured 2 184 MB resident here, so it fits a 4 GB host.
CLI_CODECS = {
    "lpaq1 -8": ("lpaq1 N=8", "lpaq", ("./lpaq1", "runs/cm/lpaq1"),
                 ("8",), ("d",), LPAQ_SETUP),
    "paq8px -8": ("paq8px 217 level 8", "paq8px", ("./paq8px", "runs/cm/paq8px"),
                  ("-8",), ("-d",), PAQ_SETUP),
}


def engine_sizes(path="results/lz_results.txt"):
    """Shipped size per corpus file, from the default-grid rows of the bench."""
    sizes = {}
    for line in open(path):
        q = line.split()
        if len(q) > 12 and q[1] == "default" and q[0] in FILES:
            sizes[q[0]] = int(q[6])
    missing = [f for f in FILES if f not in sizes]
    if missing:
        raise SystemExit(f"{path} has no default-grid row for {', '.join(missing)}")
    return sizes


def read_corpus():
    """{name: bytes} for the five corpus files, read once."""
    return {f: open(os.path.join("corpus", f), "rb").read() for f in FILES}


def moc5_plans(raw, sizes):
    """{file: (encode, decode)} for MOC5's shipped default grid, sizes checked.

    The configuration search runs once per file, here, outside the timed passes;
    each pass then re-encodes with the configuration that search picked, so the
    timed unit is `results/speed.txt`'s `engine enc` and the work the other
    codecs are timed on — they search nothing, and a search charged to MOC5 alone
    would make its MB/s incomparable. The blob each plan reproduces must be the
    size `results/lz_results.txt` ships, or the plan is not the shipped one and
    the run stops.
    """
    import moc5_rc as R

    def deflate(data):
        return (R.HEADER.pack(R.MAGIC, 2, 0, 0, 0, 0, len(data), 0, 0)
                + zlib.compress(data, 9))

    plans = {}
    for f, data in raw.items():
        entry = R.lz_best_file(data, grids=(R.LZ_COMBOS,))[0]
        if entry is None:            # incompressible: the search was skipped
            plans[f] = (deflate, R.decompress_lz)
            continue
        _m, mode, axis, od, sb, packed, _n, gx, gy = R.HEADER.unpack_from(entry[0], 0)
        if mode != 4:                # deflate fallback: nothing to re-encode
            plans[f] = (deflate, R.decompress_lz)
            continue
        lit = (packed & 0x7F) // 16
        mm = (packed & 0x7F) % 16
        sh = (R.unpack_shifts(entry[0][R.HEADER.size:R.HEADER.size + 2])
              if lit >= 2 else R.DEFAULT_SHIFTS)
        combos = ((od, sb, lit, mm),)

        def encode(data, axis=axis, gx=gx, gy=gy, combos=combos, sh=sh):
            return R.compress_lz(data, axis, gx, gy, level=9, fallback=True,
                                  combos=combos, shifts=(sh,))
        plans[f] = (encode, R.decompress_lz)
    return plans


def timed(fn):
    t0 = time.perf_counter()
    blob = fn()
    return blob, time.perf_counter() - t0


CAL_OPS = 4_000_000     # loop iterations per python sample
CAL_REPEAT = 3          # samples per calibration reading; the fastest is used


def calibration(raw):
    """(zlib -9 MB/s over the corpus, python Mops/s) right now.

    Two references, because the table holds two kinds of work, and neither
    reference is a codec whose speed it is supposed to explain: zlib is the
    scale the C codecs are read against and is timed exactly as they are, per
    file; the loop is python bytecode like MOC5's model, which does not
    necessarily slow down when zlib does. Both are measured in this process at
    the start and the end of every codec's passes, so a codec that reads 20 %
    slower while both references read 20 % slower has not changed — the drift
    table in Part 27 could not tell those apart.
    """
    def zpass():
        t0 = time.perf_counter()
        for f in FILES:
            zlib.compress(raw[f], 9)
        return time.perf_counter() - t0

    zsec = min(zpass() for _ in range(CAL_REPEAT))
    pbest = float("inf")
    for _ in range(CAL_REPEAT):
        h = 0
        t0 = time.perf_counter()
        for _i in range(CAL_OPS):
            h = (h * 1103515245 + 12345) & 0xFFFFFFFF
        pbest = min(pbest, time.perf_counter() - t0)
    return sum(len(raw[f]) for f in FILES) / zsec / 1e6, CAL_OPS / pbest / 1e6


def runner(name, encode, decode):
    """One codec as a function of the input: (size, encode s, decode s), verified."""
    def run(data):
        blob, enc_s = timed(lambda: encode(data))
        back, dec_s = timed(lambda: decode(blob))
        if back != data:
            raise SystemExit(f"{name} did not round-trip {len(data)} bytes")
        return len(blob), enc_s, dec_s
    return run


def shell_codec(binary, pack, unpack):
    """(encode, decode) pair for a codec that only speaks files.

    Each call writes the input to a temporary file and runs
    `binary prefix in out`; that spelling is shared by lpaq1 and paq8px.
    """
    def call(prefix, data):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = (os.path.join(tmp, n) for n in ("in", "out"))
            with open(src, "wb") as fh:
                fh.write(data)
            subprocess.run([binary, *prefix, src, dst], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with open(dst, "rb") as fh:
                return fh.read()
    return (lambda data: call(pack, data)), (lambda blob: call(unpack, blob))


def find_binary(explicit, defaults):
    """`explicit` if it is executable, else the first executable default."""
    for path in (explicit, *defaults):
        if path and os.access(path, os.X_OK):
            return path
    return None


def codec_runners(args):
    """(runners, notes) for every codec installed, in column order.

    A missing codec is dropped with the command that installs it, so a partial
    table still prints.
    """
    runners, notes = {}, []
    for name, (note, needs, encode, decode) in LIB_CODECS.items():
        if needs is None or needs not in MISSING:
            runners[name] = runner(name, encode, decode)
            notes.append(note)
        else:
            print(f"{name}: {PIP} {needs}  (column dropped)", file=sys.stderr)
    for name, (note, flag, paths, pack, unpack, setup) in CLI_CODECS.items():
        binary = find_binary(getattr(args, flag), paths)
        if binary:
            runners[name] = runner(name, *shell_codec(binary, pack, unpack))
            notes.append(f"{note} ({binary})")
        else:
            print(setup, file=sys.stderr)
    return runners, notes


def note_lines(notes, width=100):
    """'# a | b | c' provenance lines, wrapped to `width` columns."""
    lines, cur = [], ""
    for note in notes:
        if cur and len(cur) + len(note) + 3 > width:
            lines.append("# " + cur)
            cur = note
        else:
            cur = f"{cur} | {note}" if cur else note
    return lines + ["# " + cur]


def cells(values, width=11):
    """One table row's fixed-width cells."""
    return "".join(f"{v:>{width}}" for v in values)


def rate(mbps):
    """MB/s at four significant figures: any ratio in the table can be re-divided."""
    return f"{mbps:.4g}"


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for flag in (spec[1] for spec in CLI_CODECS.values()):
        ap.add_argument(f"--{flag}", help=f"path to the {flag} binary")
    ap.add_argument("--repeats", type=int, default=3, metavar="N",
                    help="passes over the corpus whose median is the speed (default 3)")
    ap.add_argument("--out", default="results/codec_compare.txt")
    args = ap.parse_args(argv)
    if args.repeats < 1:
        ap.error("--repeats must be at least 1")

    runners, notes = codec_runners(args)
    codecs = list(runners)                      # column order: as installed
    columns = codecs + ["MOC5"]

    raw = read_corpus()
    total = sum(len(data) for data in raw.values())
    sizes = {c: {} for c in codecs}
    sizes["MOC5"] = engine_sizes()
    passes = {c: [] for c in columns}       # (encode s, decode s) per pass
    cal = {c: [] for c in columns}          # host calibration before and after a codec
    # One codec at a time, and one whole pass over the corpus at a time: paq8px
    # holds 2.2 GB once it starts, which costs the codecs measured after it
    # 20-40 % of their throughput when interleaved. Sizes come from the first
    # pass and must not move afterwards, so a repeat checks the encoder too.
    for c in codecs:
        cal[c].append(calibration(raw))
        for n in range(args.repeats):
            enc_s = dec_s = 0.0
            for f, data in raw.items():
                size, e_s, d_s = runners[c](data)
                if n == 0:
                    sizes[c][f] = size
                elif size != sizes[c][f]:
                    raise SystemExit(f"{c}: {f} is {size} B on pass {n + 1}, "
                                     f"{sizes[c][f]} B on pass 1")
                enc_s += e_s
                dec_s += d_s
            passes[c].append((enc_s, dec_s))
        cal[c].append(calibration(raw))
    # MOC5 in its own passes, for the same reason: it is Python in this process,
    # and its per-file configuration search is paid once above, not inside them.
    # Its rate is over the four files it encodes: the random one is the deflate
    # fallback there, so timing it would flatter MOC5 by 24 % (see Part 24).
    plans = moc5_plans(raw, sizes["MOC5"])
    cal["MOC5"].append(calibration(raw))   # after the search: the passes' window
    for n in range(args.repeats):
        enc_s = dec_s = 0.0
        for f, data in raw.items():
            encode, decode = plans[f]
            blob, e_s = timed(lambda: encode(data))
            back, d_s = timed(lambda: decode(blob))
            if back != data:
                raise SystemExit(f"MOC5 did not round-trip {f} ({len(data)} bytes)")
            if len(blob) != sizes["MOC5"][f]:
                raise SystemExit(f"MOC5: {f} is {len(blob)} B, results/lz_results.txt "
                                 f"says {sizes['MOC5'][f]} B")
            if f != "noise.bin":
                enc_s += e_s
                dec_s += d_s
        passes["MOC5"].append((enc_s, dec_s))
    cal["MOC5"].append(calibration(raw))
    engine_bytes = sum(len(raw[f]) for f in FILES if f != "noise.bin")
    totals = {c: sum(sizes[c].values()) for c in columns}

    out = ["# codec comparison, MOC5 default grid vs the field",
           *note_lines(notes + ["MOC5 sizes from results/lz_results.txt, timed here",
                                "MOC5 MB/s over the 4 files it encodes, noise is deflate",
                                "speeds: median of %d pass%s, all timed in this run"
                                % (args.repeats, "es" if args.repeats > 1 else ""),
                                "host: zlib -9 MB/s and python Mops/s, "
                                "before/after every codec"]),
           "",
           f"{'class':<15}{'file':<15}" + cells(columns)]
    for f in FILES:
        out.append(f"{CLASS[f]:<15}{f:<15}" + cells(sizes[c][f] for c in columns))
    out.append("-" * (30 + 11 * len(columns)))
    out.append(f"{'TOTAL':<30}" + cells(totals[c] for c in columns))
    out.append(f"{'MOC5 is larger by':<30}"
               + "".join(f"{100 * (totals['MOC5'] / totals[c] - 1):>+10.1f}%"
                         for c in codecs)
               + cells(["-"]))
    out.append("")
    out.append(f"{'codec':<12}{'MB/s enc':>10}{'MB/s dec':>10}")
    for c in columns:
        enc_s = statistics.median(p[0] for p in passes[c])
        dec_s = statistics.median(p[1] for p in passes[c])
        # The per-pass readings on stderr: a median is only auditable if the
        # spread it collapses is visible, and a wide one means a busy host.
        denom = engine_bytes if c == "MOC5" else total
        print(f"{c}: " + ", ".join(f"{denom / e / 1e6:.4g}/{denom / d / 1e6:.4g}"
                                    for e, d in passes[c]) + " MB/s enc/dec per pass",
              file=sys.stderr)
        # What that window was worth: same lines as the table, plus the two
        # references, so a slow codec in a slow window is not a codec change.
        (z0, p0), (z1, p1) = cal[c]
        print(f"{c}: median {rate(denom / enc_s / 1e6)}/{rate(denom / dec_s / 1e6)} "
              f"MB/s, host zlib {rate(z0)}/{rate(z1)} MB/s, py {rate(p0)}/{rate(p1)} Mops/s",
              file=sys.stderr)
        out.append(f"{c:<12}{rate(denom / enc_s / 1e6):>10}"
                   f"{rate(denom / dec_s / 1e6):>10}")
    out.append("")
    out.append("# host calibration, before/after each codec's passes")
    out.append(f"  {'codec':<12}{'zlib -9 MB/s':>14}{'python Mops/s':>14}")
    for c in columns:
        (z0, p0), (z1, p1) = cal[c]
        out.append(f"  {c:<12}{rate(z0) + '/' + rate(z1):>14}"
                   f"{rate(p0) + '/' + rate(p1):>14}")
    out.append("")
    out.append("# per class: best size, winner, and MOC5 against it")
    for f in FILES:
        best = min(sizes[c][f] for c in columns)
        who = ", ".join(c for c in columns if sizes[c][f] == best)
        out.append(f"  {CLASS[f]:<15}{f:<15} best {best:>7}  ({who:<12})  "
                   f"MOC5 {sizes['MOC5'][f]:>7}  "
                   f"{100 * (sizes['MOC5'][f] / best - 1):+6.1f}%")

    text = "\n".join(out) + "\n"
    print(text, end="")
    if args.out:
        os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
        with open(args.out, "w") as fh:
            fh.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
