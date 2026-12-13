#!/usr/bin/env python3
"""MOC5 board -- the leaderboard page plus a live codec test.

    python3 board/server.py [--port 3000] [--host 0.0.0.0]

Serves `board/index.html` and two JSON endpoints:

    GET  /api/board     the tables in results/*.txt, parsed
    GET  /api/samples   the corpus files, for the tester
    POST /api/try       body = the bytes to compress; `?name=` labels the row
                        (or `?sample=text.bin` to test a corpus file)

The test endpoint runs MOC5's default grid and whatever reference codecs are
installed, verifies every round trip, and returns the sizes and times.  It is
the same code path as `python3 moc5_rc.py compress`, so the numbers the page
shows are the numbers the CLI ships.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

import results as board_results  # noqa: E402

MAX_BYTES = 1 << 18          # 256 KiB: the search encodes dozens of candidates, a few KB/s
STATIC = {"": "index.html", "/": "index.html", "/app.js": "app.js",
          "/board.css": "board.css"}
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8"}


def _reference_codecs() -> list[str]:
    have = ["zlib -9", "lzma -9e", "bzip2 -9"]
    try:
        import brotli  # noqa: F401
        have.append("brotli -11")
    except ImportError:
        pass
    return have


def _moc5(data: bytes) -> dict:
    """MOC's own codec (Part 71): the production encoder, nothing else.

    The reference codecs are separate rows of this board, so the MOC5 column
    must not quietly be deflate or Brotli when those are smaller.
    """
    import moc5_rc as R

    t0 = time.perf_counter()
    blob, tag, entry = R.moc_only(data)
    secs = time.perf_counter() - t0
    chosen = None
    if tag == "search" and entry is not None:
        _, (od, sb, lit, mm), sh, (ax, gx, gy) = entry
        chosen = {"order": od, "slots": 1 << sb, "literal": lit, "min_match": mm,
                  "shifts": list(sh) if lit >= 2 else None,
                  "axis": "raw" if ax == R.AXIS_NONE else R.AXES[ax],
                  "shape": f"{gx}x{gy}"}
    engine = {"search": "rolz", "table": "table+rolz",
              "delta+search": "delta+rolz", "stored": "stored"}.get(tag, tag)
    ok = R.decompress_lz(blob) == data
    return {"bytes": len(blob), "seconds": secs, "engine": engine,
            "config": chosen, "ok": ok}


def _reference(name: str, data: bytes) -> dict:
    import bz2
    import lzma

    t0 = time.perf_counter()
    if name == "zlib -9":
        blob = zlib.compress(data, 9)
        back = zlib.decompress(blob)
    elif name == "lzma -9e":
        blob = lzma.compress(data, preset=9 | lzma.PRESET_EXTREME)
        back = lzma.decompress(blob)
    elif name == "bzip2 -9":
        blob = bz2.compress(data, 9)
        back = bz2.decompress(blob)
    else:
        import brotli
        blob = brotli.compress(data, quality=11, lgwin=24)
        back = brotli.decompress(blob)
    return {"bytes": len(blob), "seconds": time.perf_counter() - t0,
            "ok": back == data}


def run_test(data: bytes, name: str) -> dict:
    out = {"name": name, "raw": len(data), "results": []}
    names = _reference_codecs() + ["MOC5"]
    for codec in names:
        row = {"codec": codec}
        try:
            row.update(_moc5(data) if codec == "MOC5" else _reference(codec, data))
        except Exception as exc:                     # noqa: BLE001 - shown to the page
            row.update({"error": f"{type(exc).__name__}: {exc}"})
        row["ratio"] = 1.0 - row.get("bytes", len(data)) / max(1, len(data))
        out["results"].append(row)
    ok = [r for r in out["results"] if "bytes" in r]
    out["winner"] = min(ok, key=lambda r: r["bytes"])["codec"] if ok else None
    out["all_roundtrip"] = bool(ok) and all(r.get("ok") for r in ok)
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "MOC5Board/1.0"

    def log_message(self, fmt: str, *args) -> None:      # keep the console quiet
        if os.environ.get("BOARD_VERBOSE"):
            super().log_message(fmt, *args)

    def _length(self) -> int:
        """Content-Length as an int; -1 when missing-as-garbage (callers answer 400)."""
        try:
            return int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return -1

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj).encode(),
                   "application/json; charset=utf-8")

    def do_GET(self) -> None:                            # noqa: N802
        url = urlparse(self.path)
        if url.path == "/api/board":
            try:
                self._json(board_results.load())
            except Exception as exc:                     # noqa: BLE001
                self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)
            return
        if url.path == "/api/samples":
            out = []
            for p in sorted((ROOT / "corpus").glob("*")):
                if p.is_file():
                    out.append({"name": p.name, "bytes": p.stat().st_size})
            self._json({"samples": out})
            return
        name = STATIC.get(url.path)
        if name is None:
            self._json({"error": "not found"}, 404)
            return
        path = HERE / name
        ctype = TYPES.get(path.suffix, "application/octet-stream")
        self._send(200, path.read_bytes(), ctype)

    def do_POST(self) -> None:                           # noqa: N802
        url = urlparse(self.path)
        if url.path != "/api/try":
            self._json({"error": "not found"}, 404)
            return
        q = parse_qs(url.query)
        data, label = b"", q.get("name", ["file"])[0][:120]
        sample = q.get("sample", [""])[0]
        if sample:
            path = (ROOT / "corpus" / os.path.basename(sample)).resolve()
            if path.parent != (ROOT / "corpus").resolve() or not path.is_file():
                self._json({"error": "no such sample"}, 404)
                return
            data, label = path.read_bytes(), os.path.basename(sample)
        else:
            length = self._length()
            if length <= 0:
                self._json({"error": "empty body"}, 400)
                return
            if length > MAX_BYTES:
                self._json({"error": f"input is {length} bytes; the tester caps at "
                                     f"{MAX_BYTES} (a full search runs at a few KB/s)"}, 413)
                return
            data = self.rfile.read(length)
        if not data:
            self._json({"error": "empty input"}, 400)
            return
        try:
            self._json(run_test(data, label))
        except Exception as exc:                         # noqa: BLE001
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 3000)))
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args(argv)
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    httpd.daemon_threads = True
    print(f"MOC5 board on http://{args.host}:{args.port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
