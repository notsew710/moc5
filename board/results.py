"""Parse results/*.txt into the shapes the board page draws.

The files are plain text tables written by `codec_compare.py` and `lzbench`.
Parsing them again (rather than keeping a second copy of the numbers) is what
keeps the page honest: whatever the last run wrote is what the page shows.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"

CLASSES = ("text", "tabular", "raster", "volumetric", "incompressible")

_BEST = re.compile(
    r"^\s+(\w+)\s+(\S+)\s+best\s+(\d+)\s+\((.+?)\)\s+MOC5\s+(\d+)\s+([+-][\d.]+)%")
_CODE = re.compile(r"^(\S.*?)\s+([\d.]+)\s+([\d.]+)\s*$")


def _lines(name: str) -> list[str]:
    path = RESULTS / name
    return path.read_text().splitlines()


def _stamp(name: str) -> str:
    return (RESULTS / name).stat().st_mtime_ns.__str__()


def parse_compare(text: str) -> dict:
    codecs: list[str] = []
    rows: dict[str, list[int]] = {}
    totals: dict[str, int] = {}
    speeds: list[dict] = []
    best: dict[str, dict] = {}
    totals_raw: list[int] = []
    in_speeds = False
    for line in text.splitlines():
        tok = line.split()
        if not tok:
            in_speeds = False
            continue
        if tok[0] == "class" and "MOC5" in tok:
            continue
        if (tok[0] in CLASSES and len(tok) == 10
                and all(v.isdigit() for v in tok[2:])):
            cls, fname = tok[0], tok[1]
            rows[cls] = [int(v) for v in tok[2:]]
            best.setdefault(cls, {})["file"] = fname
            continue
        if tok[0] == "TOTAL" and len(tok) == 9:
            totals_raw = [int(v) for v in tok[1:]]
            continue
        if tok[0] == "MOC5" and tok[1:4] == ["is", "larger", "by"]:
            continue
        if tok[0] == "codec" and "enc" in tok:
            in_speeds = True
            continue
        if in_speeds:
            m = _CODE.match(line)
            if m:
                speeds.append({"codec": m.group(1).strip(),
                               "enc": float(m.group(2)), "dec": float(m.group(3))})
            continue
        if "best" in tok and "(" in line:
            m = _BEST.match(line)
            if m:
                cls, fname, b, who, moc, pct = m.groups()
                best.setdefault(cls, {}).update(
                    {"file": fname, "best": int(b), "who": who.strip(),
                     "moc5": int(moc), "delta_pct": float(pct)})
    if rows:
        codecs = [c for c in ("zlib -9", "zstd -19", "bzip2 -9", "xz -9e",
                              "brotli -11", "lpaq1 -8", "paq8px -8", "MOC5")]
    if totals_raw and len(totals_raw) == len(codecs):
        totals = dict(zip(codecs, totals_raw))
    if not totals:
        totals = {c: sum(v[i] for v in rows.values()) for i, c in enumerate(codecs)}
    return {"codecs": codecs, "rows": rows, "totals": totals,
            "speeds": speeds, "best": best}


def parse_lz(text: str) -> dict:
    files, totals = [], {}
    for line in text.splitlines():
        tok = line.split()
        if len(tok) < 9 or tok[0] in ("file", "search:", "size", "total"):
            continue
        if tok[0] == "TOTAL":
            totals[tok[1]] = {"raw": int(tok[2]), "zlib": int(tok[3]),
                              "lzma": int(tok[4]), "deflate": int(tok[5]),
                              "moc5": int(tok[6]), "enc_s": float(tok[7]),
                              "dec_mbs": float(tok[8])}
            continue
        if not tok[0].endswith(".bin") and not tok[0].endswith(".csv"):
            continue
        try:
            files.append({
                "file": tok[0], "grid": tok[1], "raw": int(tok[2]),
                "zlib": int(tok[3]), "lzma": int(tok[4]),
                "deflate": int(tok[5]), "moc5": int(tok[6]),
                "enc_s": float(tok[7]), "dec_mbs": float(tok[8]),
                "combo": tok[9], "shifts": tok[10], "axis": tok[11],
                "shape": tok[12],
                "vs_deflate": tok[13], "vs_lzma": tok[14],
                "ok": "roundtrip=ok" in line,
            })
        except (IndexError, ValueError):
            continue
    return {"files": files, "totals": totals}


def load() -> dict:
    cmp_text = _lines("codec_compare.txt")
    out = parse_compare("\n".join(cmp_text))
    out["source"] = "results/codec_compare.txt"
    try:
        out["lz"] = parse_lz("\n".join(_lines("lz_results.txt")))
        out["lz_source"] = "results/lz_results.txt"
    except OSError:
        out["lz"] = {"files": [], "totals": {}}
    out["classes"] = [c for c in CLASSES if c in out["rows"]]
    return out
