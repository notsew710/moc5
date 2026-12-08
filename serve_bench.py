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
laptop-class core, so the upload cap is deliberately small.  A truncated upload
is refused rather than timed, because "byte-identical" on half a file is a lie.
"""
from __future__ import annotations

import argparse
import json
import platform
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import moc5_rc as M

MAX_BYTES = 4 << 20            # ~13 minutes of search at the top end: a demo cap
READ_TIMEOUT = 120             # a client that stalls mid-body must not hold a thread
LAB = Path(__file__).resolve().parent / "lab" / "index.html"
ROOT = Path(__file__).resolve().parent
SAMPLE_DIRS = ("corpus", "holdout")     # only these two, never a path from a client
SAMPLE_LIMIT = 60_000         # prefix served by default: seconds, not minutes, to compress


def search_seconds(spend: dict) -> float:
    """Everything the search spent: candidate encodes, refinement, probe, pool."""
    total = sum(dt for key, dt in spend.items()
                if isinstance(key, tuple)
                and (len(key) == 4 or key[0] in (M.REFINE_KEY, M.PAR_KEY)))
    return total + spend.get(M.PROBE_KEY, 0.0)


def run(data: bytes, grid: str = "default", top: int = 1, jobs: int = 1,
        fast: bool = False) -> dict:
    n = len(data)
    zblob = zlib.compress(data, 9)
    plain = M.HEADER.pack(M.MAGIC, 2, 0, 0, 0, 0, n, 0, 0) + zblob
    spend: dict = {}
    t0 = time.perf_counter()
    entry = M.lz_best_file(data, top, M.GRIDS[grid], level=9, spend=spend,
                           jobs=max(1, min(jobs, 8)), fast=fast)[0]
    enc = time.perf_counter() - t0
    skipped = entry is None
    if entry is None or len(entry[0]) > len(plain):
        blob, chosen = plain, "deflate fallback"
        axis = shape = shifts = None
    else:
        blob, (od, sb, lit, mm), shifts, (ax, gx, gy) = entry
        chosen = f"ROLZ order {od}, {1 << sb} slots, literal model {lit}, min match {mm}"
        axis = "raw" if ax == M.AXIS_NONE else M.AXES[ax]
        shape = f"{gx}x{gy}" if gx else "-"
    br = M.brotli_blob(data)
    if br is not None and len(br) < len(blob):
        blob, chosen = br, f"brotli q{M.BROTLI_QUALITY}"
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
        "zlib": len(zblob) + M.HEADER.size,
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
        "python": platform.python_version(),
        "workers": M.JOBS,              # CLI default; a request may ask for more
        "grids": {name: sum(len(g) for g in grids)
                  for name, grids in M.GRIDS.items()},
        "c_core": bool(M._lit_c_lib()),
        "max_bytes": MAX_BYTES,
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
A file deflate already handles better falls back to deflate, and the search is
skipped entirely if deflate -1 finds it incompressible. Numbers are one run on a
shared host: treat them as the shape of the cost, not a benchmark record.</p>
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
    +row('deflate -9 for comparison', fmt(d.zlib)+' B')
    +row('round trip', d.ok?'<span class="ok">byte-identical</span>':'<span class="bad">MISMATCH</span>')
    +'</table></div>';
}
const kpi=(k,v)=>'<div class="kpi"><div class="v">'+v+'</div><div class="k">'+k+'</div></div>';
</script></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "moc5-bench"
    timeout = READ_TIMEOUT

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
        if u.path != "/api/run":
            return self._send(404, b"not found", "text/plain")
        q = parse_qs(u.query)
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return self._send(400, b"empty upload: nothing to compress", "text/plain")
        if length > MAX_BYTES:
            return self._send(413, b"file larger than 4 MiB", "text/plain")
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
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    srv.daemon_threads = True
    print(f"moc5 bench on http://{args.host}:{args.port}", flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
