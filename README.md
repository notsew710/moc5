# MOC 5.0 — 3D volumetric lossless compression engine

A research codec. Bytes are laid out as a 3D volume, transformed by a volumetric predictor
(differencing along x / y / z, a median predictor, or a per-block chosen axis), and then coded
either by DEFLATE or by an adaptive binary range coder with three model layers:

```
file bytes
   │  geometry: cube, flat strip or square slab (nx, ny, nz) — searched, stored in the header
   ▼
predictor:  x | y | z | avg | median | per-1KiB-block adaptive      → residual stream
   │
   ▼
coder:      deflate (level 9)                     ← baseline / fallback
            range coder + local-activity context  ← layer 1
            + order-N context prediction          ← layer 2
            + ROLZ match tokens (len, candidate)   ← layer 3
            + order-N literal context model        ← mode 4, chosen per file
   ▼
container: 24-byte header + body
```

Every mode is verified to round-trip: `decompress(compress(x)) == x`.

## Requirements

Python 3.10 or newer. **No third-party packages** — standard library only.

```bash
python3 --version      # 3.12.3 here
```

## Quickstart

Run everything from this directory (`moc5/`):

```bash
# 1. verify lossless round-trip for every predictor, geometry and mode
python3 moc5_volume.py verify
python3 moc5_rc.py selfcheck

# 2. build the test corpus (text, CSV, 512×512 raster, 64³ volume, random) and benchmark
python3 moc5_volume.py bench      # predictor + deflate pipeline
python3 moc5_rc.py bench          # + range coder (layers 1–2)
python3 moc5_rc.py lzbench        # + ROLZ and the literal model (all layers)

# 3. compress / decompress a file of your own
python3 moc5_volume.py compress myfile.bin out.moc5 --mode delta --axis 5
python3 moc5_volume.py decompress out.moc5 back.bin
cmp myfile.bin back.bin && echo "lossless"

python3 moc5_rc.py compress myfile.bin out.moc5r --axis 3 --nx 512   # range-coded
python3 moc5_rc.py decompress out.moc5r back.bin

# 4. run the regression tests
python3 tests.py -v
```

`lzbench` tries four configurations per file and keeps the smallest, so it is the slow one
(~2 minutes for the ~1 MB corpus). Everything else is seconds.

## Measured results

Corpus: Python stdlib text, a 4 000-row CSV, a 512×512 8-bit raster, a genuine 64³ scalar field,
and 200 KB of `os.urandom`. Sizes in bytes, containers include the 24-byte header; every pipeline
falls back to plain deflate when it would otherwise lose, so nothing expands by more than 24 bytes.

| file | zlib | lzma | pred + deflate | full engine |
|---|---|---|---|---|
| text.bin | **43 920** | 39 188 | 43 944 | 43 944 (falls back) |
| table.csv | 42 894 | **16 980** | 42 918 | **39 949** |
| raster.bin | 180 503 | 143 748 | 125 692 | **114 511** |
| volume3d.bin | 74 217 | 26 556 | 10 654 | **10 513** |
| noise.bin | 200 071 | 200 072 | 200 095 | 200 095 (falls back) |
| **total** | 541 605 | 426 544 | 423 303 | **409 012** |

Where it stands, stated plainly:

* **Continuous-tone data (raster): −8.9 %** against the best deflate pipeline, −36.6 % against zlib.
  This is the strongest, most reproducible result and it survives held-out halves (+9.3 %).
* **Smooth volumetric data (64³ field): −85.8 %** against zlib, and 1.3 % ahead of the deflate
  pipeline — which on the held-out half flips to 9.6 % behind, so: parity, not a win.
* **CSV: −6.9 %** against zlib. First file where the engine beats plain zlib on merit.
* **Text: still 1.4 % behind zlib** (2.20 vs 2.17 bits/byte) and 13 % behind lzma, so it falls back.
* **Random data: untouched.** Deflate is shipped, +24 bytes of header.

Overall: 3.4 % under the best deflate pipeline and 4.1 % under `lzma` on this corpus, almost
entirely driven by the raster result.

## Layout

```
moc5_volume.py     geometry, predictors, DEFLATE container, benchmark CLI
moc5_rc.py         range coder, context models, ROLZ + literal model, its own CLIs
tests.py           regression tests (round-trip, fallbacks, known behaviour)
moc5_lab.html      3D lab: load a file, see the volume, sweep it, measure deflate sizes
docs/moc5_report.md  full write-up: design, measurements, bugs found, next steps
results/*.txt      raw output of the three benchmarks
```

## Container format

24-byte header, little endian, on every mode:

```
magic "MOC5" | mode | axis | dx dy dz (int16) | n (uint32) | nx (uint32) | ny (uint32)
```

`mode` is `0` volumetric sweep, `1` predictor + deflate, `2` plain deflate fallback, `3` predictor
+ range coder, `4` predictor + range coder with ROLZ / literal model. For mode 4, `axis` is the
predictor, `dx` the match context length, `dy` the candidate-set index width, `dz` the literal
model and minimum match length. `nz` is derived as `ceil(n / (nx·ny))`.

Nothing is transmitted for the probability models: every counter starts at ½ and adapts, so model
cost is zero on small inputs.

## The 3D lab

`moc5_lab.html` is a single self-contained page (needs internet for the Three.js CDN). It loads a
file or a synthetic raster, maps each byte to a voxel coloured by value, animates a scan plane
along the chosen azimuth/elevation, and measures real `deflate-raw` sizes for the selected
direction or all 72 of them. Its JavaScript was syntax-checked only — it has not been verified in
a browser here.

## Limits worth knowing

* Pure Python. The range coder processes ~30–70 KB/s; the benchmarks are minutes, not seconds.
  A C or Rust port is the obvious next move for real use.
* The match finder is greedy with no optimal parsing and no repeat offsets, which is why lzma is
  2.35× smaller on the CSV.
* Text needs a secondary estimation (SSE/APM) stage and adaptive mixing weights; the current
  count-weighted mix is about one percent short of zlib.
* Full detail, including two real bugs found in the literal model and the numbers behind every
  claim above, is in `docs/moc5_report.md`.
