#!/usr/bin/env python3
"""Upload a file and see MOC 5.0 compress and decompress it, on this host.

    python3 serve_bench.py --port 8000

Nothing here is part of the codec.  The page POSTs the raw bytes, this process
runs the same pipeline `compress` runs (ranked geometry + raw bytes, one grid),
decodes the container it would ship, and answers with the measurements: packed
and unpacked size, encode and decode seconds, MB/s, the winning configuration,
and whether the round trip matched.

`/` serves `lab/index.html` (the 3D lab page) when it is present, `/simple` the
single-page benchmark built into this file, and `/api/engine` reports what the
engine is, so a page can say whether it is connected.  `/api/run` answers JSON;
`?raw=1` answers the container bytes with the measurements in `X-MOC-*`
headers, so a page that wants the compressed file does not pay for the search
twice.

Search time grows with the file: about 30 s per 150 KB on the default grid on a
laptop-class core, so `/api/run` keeps a 4 MiB cap.  A truncated upload is
refused rather than timed, because "byte-identical" on half a file is a lie.

Bigger files take a second path, the one the lab page uses above 4 MiB:

    POST /api/upload?sid=<32 hex>&last=0|1  body: one slice, append to <sid>.part
    POST /api/stream?sid=<32 hex>&name=...  compress that upload, reply JSON
    GET  /api/download?sid=<32 hex>&name=...  stream the container to the client

The stream endpoint runs `moc5_stream.compress_stream` (1 MiB blocks, deflate
per block), decodes the result to check the trailer hash, and answers with the
measurements and a download link.  The download sends the file in 256 KiB
writes, so neither the server nor the browser holds the whole file in memory.
Finished containers and abandoned uploads are deleted after an hour.
"""
from __future__ import annotations

import argparse
import json
import platform
import re
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

import moc5_rc as M
import moc5_stream as S
import moc5_volume as V

MAX_BYTES = 4 << 20            # ~13 minutes of search at the top end: a demo cap
READ_TIMEOUT = 120             # a client that stalls mid-body must not hold a thread
STREAM_BLOCK = 1 << 20         # the block stream keeps one block in RAM (Part 44)
CHUNK_MAX = 8 << 20            # one upload request; the lab page sends 4 MiB slices
STREAM_MAX = 2 << 30           # this host has about 7 GB of scratch disk
UPLOAD_DIR = Path(__file__).resolve().parent / "runs" / "uploads"
UPLOAD_KEEP = 3600             # seconds an abandoned upload may stay on disk
SID_RE = re.compile(r"[0-9a-f]{32}")
LAB = Path(__file__).resolve().parent / "lab" / "index.html"
ROOT = Path(__file__).resolve().parent
SAMPLE_DIRS = ("corpus", "holdout")     # only these two, never a path from a client
SAMPLE_LIMIT = 60_000         # prefix served by default: seconds, not minutes, to compress


def sid_of(q: dict) -> str | None:
    """The upload id, or None.  A fixed hex shape means no path can be built
    from it, so a client cannot aim the upload or download at another file."""
    sid = q.get("sid", [""])[0]
    return sid if SID_RE.fullmatch(sid) else None


def safe_name(name: str, default: str = "file.moc5s") -> str:
    """A download name that is safe in a header and on a disk."""
    clean = re.sub(r"[^A-Za-z0-9._-]", "_", name)[:80].strip("._")
    return clean or default


def clean_uploads(now: float | None = None, keep: float = UPLOAD_KEEP) -> int:
    """Delete abandoned uploads and finished containers.  Returns the count."""
    if not UPLOAD_DIR.is_dir():
        return 0
    now = time.time() if now is None else now
    gone = 0
    for p in UPLOAD_DIR.iterdir():
        try:
            if p.is_file() and now - p.stat().st_mtime > keep:
                p.unlink()
                gone += 1
        except OSError:
            pass                              # a client may be writing it now
    return gone


def search_seconds(spend: dict) -> float:
    """Everything the search spent: candidate encodes, refinement, probe, pool."""
    total = sum(dt for key, dt in spend.items()
                if isinstance(key, tuple)
                and (len(key) == 4 or key[0] in (M.REFINE_KEY, M.PAR_KEY)))
    return total + spend.get(M.PROBE_KEY, 0.0)


def competitor_sizes(data: bytes) -> dict:
    """What the outside compressors make of `data`: comparison numbers only.

    Nothing here can enter a shipped container.  The production path is
    `moc5_rc.moc_only`, and this function never touches it (Part 71).
    """
    out = {"zlib": len(zlib.compress(data, 9))}
    br = V.brotli_blob(data)
    out["brotli"] = len(br) if br is not None else None
    try:
        import lzma
        out["lzma"] = len(lzma.compress(data, preset=9 | lzma.PRESET_EXTREME))
    except (ImportError, MemoryError):
        out["lzma"] = None
    return out


def run(data: bytes, grid: str = "default", top: int = 1, jobs: int = 1,
        fast: bool = False) -> dict:
    n = len(data)
    rivals = competitor_sizes(data)
    spend: dict = {}
    t0 = time.perf_counter()
    # The shipped container is MOC's own codec or the stored form.  Every
    # outside number below is measured for comparison and goes nowhere near it.
    blob, tag, entry = M.moc_only(data, top, M.GRIDS[grid], level=9,
                                  fast=fast, jobs=max(1, min(jobs, 8)),
                                  spend=spend)
    enc = time.perf_counter() - t0
    skipped = entry is None
    if tag in (M.PICK_SEARCH, "delta+search", "table"):
        # `entry` always describes the plain search over the raw bytes, so the
        # combo is right for all three tags; the geometry belongs to "search".
        _b, (od, sb, lit, mm), shifts, (ax, gx, gy) = entry
        chosen = f"ROLZ order {od}, {1 << sb} slots, literal model {lit}, min match {mm}"
        if tag != M.PICK_SEARCH:
            chosen = ("1-D delta, then " if tag == "delta+search" else "table, then ") + chosen
            ax = None
        axis = "-" if ax is None else ("raw" if ax == M.AXIS_NONE else M.AXES[ax])
        shape = f"{gx}x{gy}" if ax is not None and gx else "-"
    else:
        chosen = tag
        axis = shape = shifts = None
    t1 = time.perf_counter()
    out = M.decompress_lz(blob)
    dec = time.perf_counter() - t1
    return {
        "bytes": n,
        "packed": len(blob),
        "ratio": 100.0 * (1 - len(blob) / n) if n else 0.0,
        "enc_s": enc,
        "enc_mbs": n / enc / 1e6 if enc > 0 else 0.0,
        "dec_s": dec,
        "dec_mbs": n / dec / 1e6 if dec > 0 else 0.0,
        "search_s": search_seconds(spend),
        "config": chosen,
        "axis": axis,
        "shape": shape,
        "shifts": "/".join(str(v) for v in shifts) if shifts else None,
        "grid": grid,
        "jobs": max(1, min(jobs, 8)),
        "fast": fast,
        "skipped": skipped,
        "ok": out == data,
        "tag": tag,
        "zlib": rivals["zlib"] + M.HEADER.size,
        "brotli": (None if rivals["brotli"] is None
                   else rivals["brotli"] + M.HEADER.size),
        "lzma": (None if rivals["lzma"] is None
                 else rivals["lzma"] + M.HEADER.size),
        "container": blob,
    }


def samples() -> list[dict]:
    """The corpus files this host can hand the page without a file dialog."""
    out = []
    for folder in SAMPLE_DIRS:
        d = ROOT / folder
        if not d.is_dir():
            continue
        for p in sorted(d.iterdir()):
            if p.is_file() and p.suffix.lower() in (".bin", ".csv", ".txt"):
                out.append({"name": f"{folder}/{p.name}", "bytes": p.stat().st_size})
    return out


def sample_path(name: str) -> Path | None:
    """Resolve `corpus/x.bin` inside the repo, or None.  No traversal."""
    p = (ROOT / unquote(name)).resolve()
    if p.parent.name not in SAMPLE_DIRS or ROOT not in p.parents or not p.is_file():
        return None
    return p


def engine_info() -> dict:
    """What the page needs to say whether it is talking to the real engine."""
    return {
        "name": "MOC 5.0",
        "codec": "moc_only (MOC's own codec or stored; no deflate, Brotli or LZMA)",
        "python": platform.python_version(),
        "workers": M.JOBS,              # CLI default; a request may ask for more
        "grids": {name: sum(len(g) for g in grids)
                  for name, grids in M.GRIDS.items()},
        "c_core": bool(M._lit_c_lib()),
        "max_bytes": MAX_BYTES,
        "stream_block": STREAM_BLOCK,
        "stream_max": STREAM_MAX,
    }


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MOC 5.0 - run it on your file</title>
<style>
  :root { --bg:#0e1116; --panel:#161b23; --line:#242c38; --ink:#e6edf3;
          --dim:#8b98a9; --accent:#6cc7a3; --warn:#e0b25c; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--ink);
         font:15px/1.55 ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif; }
  main { max-width:880px; margin:0 auto; padding:40px 22px 80px; }
  h1 { font-size:26px; letter-spacing:-.02em; margin:0 0 6px; }
  p.lede { color:var(--dim); margin:0 0 26px; }
  .drop { border:1.5px dashed var(--line); border-radius:14px; padding:34px 22px;
          text-align:center; background:var(--panel); cursor:pointer;
          transition:border-color .15s,background .15s; }
  .drop.hot { border-color:var(--accent); background:#17211d; }
  .drop strong { display:block; font-size:16px; margin-bottom:4px; }
  .drop span { color:var(--dim); font-size:13px; }
  .row { display:flex; gap:14px; flex-wrap:wrap; margin:18px 0; align-items:flex-end; }
  label { display:flex; flex-direction:column; gap:5px; font-size:12px;
          color:var(--dim); text-transform:uppercase; letter-spacing:.06em; }
  select,input { background:var(--panel); color:var(--ink); border:1px solid var(--line);
                 border-radius:8px; padding:8px 10px; font:inherit; }
  button { background:var(--accent); color:#0b1210; border:0; border-radius:9px;
           padding:10px 18px; font:600 14px/1 inherit; cursor:pointer; }
  button:disabled { opacity:.45; cursor:progress; }
  .card { background:var(--panel); border:1px solid var(--line); border-radius:14px;
          padding:20px 22px; margin-top:22px; }
  .kpis { display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:16px; }
  .kpi .v { font-size:24px; font-weight:600; letter-spacing:-.02em; }
  .kpi .k { font-size:11px; color:var(--dim); text-transform:uppercase; letter-spacing:.07em; }
  table { width:100%; border-collapse:collapse; margin-top:6px; font-size:14px; }
  td { padding:7px 0; border-bottom:1px solid var(--line); }
  td:first-child { color:var(--dim); width:38%; }
  .ok { color:var(--accent); } .bad { color:#e06c6c; }
  .note { color:var(--dim); font-size:12.5px; margin-top:18px; }
  code { background:#0b0f14; border:1px solid var(--line); border-radius:5px;
         padding:1px 5px; font-size:12.5px; }
  #status { color:var(--warn); font-size:13px; min-height:20px; margin-top:10px; }
</style></head><body><main>
<h1>MOC 5.0 on your own file</h1>
<p class="lede">The corpus numbers are the project's; these are yours. Drop a file, the
search runs here, and you get the container it would ship with the timings for this
host and this file.</p>

<div class="drop" id="drop">
  <strong>Drop a file, or click to choose</strong>
  <span>up to 4 MiB &middot; nothing leaves this machine</span>
  <input type="file" id="file" hidden>
</div>

<div class="row">
  <label>grid<select id="grid">
    <option value="default">default (6 candidates)</option>
    <option value="full">full (8, literal model 2)</option>
    <option value="size">size (12)</option>
  </select></label>
  <label>geometries<input id="top" type="number" min="1" max="4" value="1" style="width:72px"></label>
  <label>workers<select id="jobs">
    <option value="1">1 (sequential)</option>
    <option value="2">2 (parallel search)</option>
  </select></label>
  <button id="go" disabled>Run</button>
</div>
<div id="status"></div>
<div id="out"></div>

<p class="note">Search time grows with the file: roughly 30 s per 150 KB on the default
grid. <b>workers</b> splits the candidate encodes over processes and does not change
the output by a single byte &mdash; on a 2-core host it is worth about 1.3&times;, and on
inputs under 128 KB it is skipped because the hand-off costs more than it saves.
The file you download is always MOC's own container or the bytes stored unchanged:
no block is ever handed to deflate, Brotli or LZMA. Deflate, Brotli and LZMA appear
here only as outside competitors, so you can see the size MOC ships next to theirs.
A file whose bytes deflate level 1 cannot shrink skips the search, because MOC's
search finds nothing there either. Numbers are one run on a shared host: treat them
as the shape of the cost, not a benchmark record.</p>
</main>
<script>
const drop=document.getElementById('drop'), input=document.getElementById('file'),
      go=document.getElementById('go'), status=document.getElementById('status'),
      out=document.getElementById('out');
let picked=null;
drop.addEventListener('click',()=>input.click());
drop.addEventListener('dragover',e=>{e.preventDefault();drop.classList.add('hot');});
drop.addEventListener('dragleave',()=>drop.classList.remove('hot'));
drop.addEventListener('drop',e=>{e.preventDefault();drop.classList.remove('hot');
  if(e.dataTransfer.files.length) take(e.dataTransfer.files[0]);});
input.addEventListener('change',()=>{if(input.files.length) take(input.files[0]);});
function take(f){picked=f;drop.querySelector('strong').textContent=f.name;
  const est=Math.max(1,Math.round(f.size/153600*30));
  drop.querySelector('span').textContent=(f.size/1048576).toFixed(2)+' MiB - about '+est+' s of search';
  go.disabled=false;status.textContent='';out.innerHTML='';}
const fmt=n=>n.toLocaleString('en-US');
go.addEventListener('click',async()=>{
  if(!picked) return;
  go.disabled=true;out.innerHTML='';
  const grid=document.getElementById('grid').value,
        top=document.getElementById('top').value,
        jobs=document.getElementById('jobs').value;
  const t0=performance.now();
  const tick=setInterval(()=>{status.textContent=
    'searching ('+((performance.now()-t0)/1000).toFixed(1)+' s)';},200);
  try{
    const q=new URLSearchParams({name:picked.name,grid,top,jobs});
    const r=await fetch('/api/run?'+q,{method:'POST',body:picked});
    if(!r.ok) throw new Error((await r.text()).slice(0,400)||r.statusText);
    out.innerHTML=card(await r.json());
  }catch(err){status.textContent='failed: '+err.message;}
  finally{clearInterval(tick);go.disabled=false;
    if(out.innerHTML) status.textContent='done in '+((performance.now()-t0)/1000).toFixed(1)+' s';}
});
function card(d){
  const row=(k,v)=>'<tr><td>'+k+'</td><td>'+v+'</td></tr>';
  return '<div class="card"><div class="kpis">'
    +kpi('packed',fmt(d.packed)+' B')
    +kpi('from',fmt(d.bytes)+' B')
    +kpi('ratio',d.ratio.toFixed(1)+' %')
    +kpi('encode',d.enc_mbs.toFixed(2)+' MB/s')
    +kpi('decode',d.dec_mbs.toFixed(2)+' MB/s')
    +'</div><table>'
    +row('container', d.config)
    +row('axis / shape', (d.axis||'-')+' / '+(d.shape||'-'))
    +row('shifts', d.shifts||'-')
    +row('encode', d.enc_s.toFixed(2)+' s total, of which '+d.search_s.toFixed(2)+' s in the search')
    +row('decode', d.dec_s.toFixed(3)+' s')
    +row('grid / workers', d.grid+' / '+d.jobs)
    +row('deflate -9 (competitor)', fmt(d.zlib)+' B')
    +row('brotli q11 (competitor)', d.brotli?fmt(d.brotli)+' B':'-')
    +row('lzma -9e (competitor)', d.lzma?fmt(d.lzma)+' B':'-')
    +row('round trip', d.ok?'<span class="ok">byte-identical</span>':'<span class="bad">MISMATCH</span>')
    +'</table></div>';
}
const kpi=(k,v)=>'<div class="kpi"><div class="v">'+v+'</div><div class="k">'+k+'</div></div>';
</script></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "moc5-bench"
    timeout = READ_TIMEOUT

    def _length(self) -> int:
        """Content-Length as an int; -1 when it is not a number (callers answer 400)."""
        try:
            return int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return -1

    def _send(self, code: int, body: bytes, ctype: str = "text/html; charset=utf-8",
              extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # A page in a sandboxed frame without allow-same-origin has an opaque
        # origin, so even its own API calls are cross-origin.  The server is a
        # local dev tool, so it answers them.
        self.send_header("Access-Control-Allow-Origin", "*")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass                     # the client left; nothing to report to it

    def _send_file(self, path: Path, name: str) -> None:
        """Stream a finished container to the client, then delete it.

        Content-Length is known before the first byte, so the browser shows
        its own progress bar and writes straight to disk; this process reads
        256 KiB at a time.
        """
        size = path.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Expose-Headers", "Content-Disposition")
        self.end_headers()
        try:
            with open(path, "rb") as fi:
                while True:
                    chunk = fi.read(1 << 18)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass                              # the download was cancelled
        # The container stays for UPLOAD_KEEP seconds, so a blocked or
        # cancelled download can be started again from the same link.

    def _upload(self, q: dict) -> None:
        """Append one slice of a large upload to its temp file."""
        clean_uploads()                       # bounded disk, no timer needed
        sid = sid_of(q)
        if sid is None:
            return self._send(400, b"bad sid: expected 32 hex characters", "text/plain")
        length = self._length()
        if length <= 0:
            return self._send(400, b"empty upload slice", "text/plain")
        if length > CHUNK_MAX:
            self.close_connection = True
            return self._send(413, f"slice larger than {CHUNK_MAX} bytes".encode(),
                              "text/plain")
        part = UPLOAD_DIR / f"{sid}.part"
        have = part.stat().st_size if part.is_file() else 0
        if have + length > STREAM_MAX:
            self.close_connection = True
            return self._send(413, f"upload larger than {STREAM_MAX} bytes".encode(),
                              "text/plain")
        data = self.rfile.read(length)
        if len(data) != length:
            return self._send(400, f"short slice: got {len(data)} of {length} bytes",
                              "text/plain")
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        with open(part, "ab") as fo:
            fo.write(data)
        self._send(200, json.dumps({"bytes": have + len(data)}).encode(),
                   "application/json")

    def _stream(self, q: dict) -> None:
        """Compress a finished upload block by block, check it, offer it."""
        clean_uploads()
        sid = sid_of(q)
        if sid is None:
            return self._send(400, b"bad sid: expected 32 hex characters", "text/plain")
        src = UPLOAD_DIR / f"{sid}.part"
        if not src.is_file():
            return self._send(404, b"no upload for that id", "text/plain")
        name = safe_name(q.get("name", ["upload.bin"])[0], "upload.bin")
        dst = UPLOAD_DIR / f"{sid}.moc5s"
        back = UPLOAD_DIR / f"{sid}.back"
        try:
            t0 = time.perf_counter()
            res = S.compress_stream(src, dst, block=STREAM_BLOCK, codec="moc5",
                                    effort=S.EFFORT_FAST, verify=False)
            enc = time.perf_counter() - t0
            t1 = time.perf_counter()
            S.decompress_stream(dst, back)    # the trailer hash covers the input
            dec = time.perf_counter() - t1
            total = res["bytes"]
            packed = dst.stat().st_size
            out = {
                "bytes": total,
                "packed": packed,
                "ratio": 100.0 * (1 - packed / total) if total else 0.0,
                "enc_s": enc,
                "dec_s": dec,
                "enc_mbs": total / enc / 1e6 if enc > 0 else 0.0,
                "dec_mbs": total / dec / 1e6 if dec > 0 else 0.0,
                "block": STREAM_BLOCK,
                "blocks": {str(k): v for k, v in res["blocks"].items()},
                "config": (f"block stream, MOC range coder, {res['block']} "
                           "byte blocks"),
                "ok": True,
                "name": name + ".moc5s",
                "download": "/api/download?" + f"sid={sid}&name={quote(name + '.moc5s')}",
            }
        except Exception as exc:              # report, do not 500 blindly
            for p in (dst, back, src):
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
            return self._send(500, f"stream error: {exc}".encode(), "text/plain")
        try:
            src.unlink()                      # the input is no longer needed
            back.unlink()
        except OSError:
            pass
        self._send(200, json.dumps(out).encode(), "application/json")

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html", "/lab", "/lab/"):
            if LAB.is_file():                 # the 3D lab page, when checked out
                self._send(200, LAB.read_bytes())
            else:
                self._send(200, PAGE.encode())
        elif path == "/simple":
            self._send(200, PAGE.encode())
        elif path == "/api/engine":
            self._send(200, json.dumps(engine_info()).encode(), "application/json")
        elif path == "/api/samples":
            self._send(200, json.dumps({"files": samples()}).encode(), "application/json")
        elif path == "/api/download":
            q = parse_qs(urlparse(self.path).query)
            sid = sid_of(q)
            p = UPLOAD_DIR / f"{sid}.moc5s" if sid else None
            if p is None or not p.is_file():
                return self._send(404, b"no container for that id", "text/plain")
            name = safe_name(q.get("name", ["file.moc5s"])[0])
            self._send_file(p, name)
        elif path.startswith("/api/samples/"):
            p = sample_path(path[len("/api/samples/"):])
            if p is None:
                return self._send(404, b"no such sample", "text/plain")
            total = p.stat().st_size
            data = p.read_bytes()[:SAMPLE_LIMIT]
            self._send(200, data, "application/octet-stream",
                       {"X-Sample-Bytes": str(len(data)),
                        "X-Sample-Total": str(total),
                        "Access-Control-Expose-Headers": "X-Sample-Bytes, X-Sample-Total"})
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/api/upload":
            return self._upload(q)
        if u.path == "/api/stream":
            return self._stream(q)
        if u.path != "/api/run":
            return self._send(404, b"not found", "text/plain")
        length = self._length()
        if length <= 0:
            return self._send(400, b"empty upload: nothing to compress", "text/plain")
        if length > MAX_BYTES:
            self.close_connection = True
            return self._send(413, b"file larger than 4 MiB: use /api/upload "
                              b"and /api/stream for bigger files", "text/plain")
        data = self.rfile.read(length)
        if len(data) != length:      # aborted upload: never certify half a file
            return self._send(400, f"short upload: got {len(data)} of {length} bytes",
                              "text/plain")
        raw = q.get("raw", ["0"])[0] == "1"
        grid = q.get("grid", ["default"])[0]
        if grid not in M.GRIDS:
            return self._send(400, b"unknown grid", "text/plain")
        try:
            jobs = max(1, min(int(q.get("jobs", ["1"])[0]), 8))
            top = max(1, min(int(q.get("top", ["1"])[0]), 4))
        except ValueError:
            return self._send(400, b"bad jobs/top", "text/plain")
        fast = q.get("fast", ["0"])[0] == "1"
        try:
            res = run(data, grid, top, jobs, fast)
        except Exception as exc:                      # report, do not 500 blindly
            return self._send(500, f"codec error: {exc}".encode(), "text/plain")
        res["name"] = q.get("name", ["upload.bin"])[0][:120]
        if raw:            # the container itself, measurements in the headers
            self._send(200, res["container"], "application/octet-stream", {
                "X-MOC-Bytes": str(res["bytes"]),
                "X-MOC-Packed": str(res["packed"]),
                "X-MOC-Enc-Ms": f"{res['enc_s'] * 1000:.1f}",
                "X-MOC-Dec-Ms": f"{res['dec_s'] * 1000:.1f}",
                "X-MOC-Ok": "1" if res["ok"] else "0",
                "X-MOC-Deflate": str(res["zlib"]),
                "X-MOC-Jobs": str(res["jobs"]),
                "X-MOC-Grid": res["grid"],
                "X-MOC-Skip": "1" if res["skipped"] else "0",
                "X-MOC-Name": res["name"].encode("ascii", "replace").decode(),
                "Access-Control-Expose-Headers":
                    "X-MOC-Bytes, X-MOC-Packed, X-MOC-Enc-Ms, X-MOC-Dec-Ms, "
                    "X-MOC-Ok, X-MOC-Deflate, X-MOC-Jobs, X-MOC-Grid, X-MOC-Skip, "
                    "X-MOC-Name",
            })
            return
        res.pop("container", None)      # bytes are not JSON; ?raw=1 carries them
        self._send(200, json.dumps(res).encode(), "application/json")

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} {fmt % args}", flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="MOC 5.0 upload benchmark")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args(argv)
    clean_uploads()                           # leftovers from an earlier run
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    srv.daemon_threads = True
    print(f"moc5 bench on http://{args.host}:{args.port}", flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
