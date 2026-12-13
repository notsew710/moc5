# MOC5 Universal Architecture

**One engine. Any file. Lossless.**

This is the official standard (Part 73). Every future feature fits one of the six systems
below, and only MOC5's own code may make a production decision or write a shipped byte.

```
file bytes -> analysis -> transform -> MOC5 coding -> MOC5 container -> exact rebuild
```

The rule in one sentence: a file that MOC cannot shrink is stored, never handed to another
compressor. ZLIB, Brotli and LZMA appear only in the bench, where they measure MOC.

## The six systems

| # | system | job | code today |
| --- | --- | --- | --- |
| A | universal intake | any bytes, any size; blocks for large files; empty and already-compressed input | `moc5_rc.production`, `moc5_stream`, the CLI and page callers |
| B | analysis | size, entropy, runs, repeats, neighbour change, "is this worth compressing" | `_delta_hint`, `incompressible`, `not_worth_searching`, `rank_predictors` |
| C | transformation | raw, 1-D delta, 2-D/3-D MED, directional, table columns | `residualise` / `restore`, `moc5_tab`, `moc5_volume` predictors |
| D | coding | prediction, adaptive contexts, ROLZ, range coding | `context_of`, `ResidualModel`, `MatchModel`, `LiteralModel` 1–3, `RangeEncoder` |
| E | container | magic, version, size, block layout, transform ID and parameters, payload, integrity | `moc5_volume.HEADER` (24 B), `moc5_stream` block records |
| F | decoder | validate, decode, reverse the transform, reassemble, verify | `decompress_lz`, `moc5_volume.decompress`, `decompress_stream` |

## The 3-D arrangement

A block of `n` bytes is a volume `(nx, ny, nz)` with `nz = ceil(n / (nx*ny))` and

```
x = i mod nx        y = (i // nx) mod ny        z = i // (nx*ny)
```

`grid_shape` gives a cube; `candidate_shapes` adds strips (32/64/128/256/512/1024 wide) and
square slabs. The chosen `gx, gy` are in the container header, and the decoder derives `nz`
from `n`, so the mapping is deterministic and needs no extra bytes. 3-D is a mathematical
arrangement of bytes; it is not a claim that the file is a real object.

Neighbours used today: left (`-1`), up (`-nx`) and back (`-nx*ny`); the axis-4 MED predictor
adds the left-up diagonal; axis 3 averages the neighbours that exist; axis 5 picks one of
those predictors for each 1 KiB block. Axis 2 steps by `nx*ny`, so the third dimension is a
real stride, not a renamed second. Production does **not** have a directional sweep: the
permutation in `scan_order` belongs to mode 0, whose container deflate fills.

**Caution, and it is measured:** an arrangement does not make data smaller. The engine must
score a transform with its own model and keep raw storage when nothing wins. The deflate
score used today is the exact failure this rule warns about: on `cloud.ply` the range coder
put the first 64 KiB at 102.1 % while deflate -1 read 92.6 %, so a MOC-only gate would have
skipped a search that saves the file.

## The production boundary

One function is the authority:

```
moc5_rc.production(data, effort) -> (blob, tag)
    effort "search" -> moc_only: search, 1-D delta, table, stored
    effort "fast"   -> the range coder over two geometry choices
```

It has no codec parameter, so no caller can ask for a rival, and an unknown `effort` raises.

| entry point | file | reaches |
| --- | --- | --- |
| library | `moc5_rc.production` | `moc_only` / range coder |
| CLI `compress` | `moc5_rc.py` | `production` |
| launcher | `launch.py` | `production` |
| block stream | `moc5_stream.moc_block` | `production` |
| public page | `site/public/py/engine.py` | `production` |
| bench preview | `serve_bench.run` | `moc_only` for the file, rivals for the columns |
| board | `board/server.py` `_moc5` | `moc_only` |
| lab page | `lab/index.html` | the page engine, one MOC container |

Bench-only and never in a shipped path: `moc5_volume.compress` (modes 0–2, 5, 7),
`pick_container`, `moc5_rc.ship_best`, `cheap_best`, `serve_bench.competitor_sizes`, the
board's reference rows. `ProductionOnlyTests` and `IsolationTests` fail if that changes.

**Gap, and it is Phase 1's first task:** two rulers inside the production search still call
zlib. 2 352 calls come from `rank_predictors` (which geometry to try), 14 from
`incompressible` and 4 from `not_worth_searching` (whether to try at all). They decide what
MOC ships, so under the strict reading of this rule they are not allowed.

## Container

```
magic "MOC5" | mode u8 | axis u8 | dx i16 | dy i16 | dz i16 | n u32 | gx u32 | gy u32
```

24 bytes, then the payload. When the plan is `adaptive` (axis 5), one plan byte per 1 KiB
block follows the header, so modes 3 and 4 carry it too.
`stored` is a different shape: one `0xFF` tag byte, then the input.

| mode | meaning | production writes | decoder reads |
| --- | --- | --- | --- |
| `0xFF` | stored | yes | yes |
| 0 | directional permutation + deflate | no | yes |
| 1 | predictor + deflate | no | yes |
| 2 | plain deflate | no | yes |
| 3 | predictor + range coder | yes | yes |
| 4 | predictor + ROLZ and literal models | yes | yes |
| 5 | bare Brotli payload | no | yes |
| 6 | table columns, MOC inside | yes | yes |
| 7 | filter + Brotli or LZMA | no | yes |
| 8 | 1-D delta, MOC inside | yes | yes |

Missing today, and part of Phase 1: the single-file container has no checksum, no block
index and no reserved version field; the block stream has both a checksum per block and a
magic of its own (`MOC5S1\n`). A new field must arrive with an unused mode or a version that
older decoders reject cleanly, never by changing a byte that existing files rely on.

## Invariants

1. `D(E(F)) = F` for every input, including empty files and block boundaries.
2. A container is never larger than the input plus one tag byte.
3. A shipped container is one of the modes marked "yes"; no rival bytes, ever.
4. Every mode ever shipped keeps decoding, and so does every stream record.
5. Encoder and decoder share one definition of every context and every geometry.
6. The decoder bounds every declared length before it allocates; forged input fails fast.
7. No file extension and no file-name hint may choose a transform.

## Roadmap, with the real position

| phase | deliverable | position at `e20811a` |
| --- | --- | --- |
| 1. Lock the foundation | one production encoder and decoder, no rival in a decision, standard container | shipped bytes already MOC-only (Part 72). Rulers, container integrity and versioning open. **Current work.** |
| 2. 3-D byte-volume engine | deterministic mapping, X/Y/Z neighbours, 3-D prediction, directional transforms, metadata | mapping, X/Y/Z, MED, avg and per-block adaptive already ship in modes 3/4; the directional permutation (mode 0) is benchmark-only. Open. |
| 3. Adaptive selection | candidates scored by MOC statistics, the smallest real container wins, raw fallback | four candidates already chosen by real encoded size; the geometry ranker still scores with deflate. Open. |
| 4. Coding core | better models, contexts, ROLZ, residual coding, less overhead | order-1/5/8 mixing, five literal modes, APM, match model and the C literal core exist; no universal advantage is established. Open. |
| 5. Large files and streaming | independent blocks, files over memory, index, integrity, partial recovery | 4 MiB blocks with a checksum per block and damage detection exist; no random-access index. Partly open. |
| 6. Universal optimisation | broad gains, known weak categories, no file-specific compressors | not started. |
| 7. Commercial release | fixed format, spec, demo, published comparisons, licence | not started. |

## Order of work

1. Give the gate and the ranker a MOC-native score, then measure it on the corpus against
   the Part 71/72 baseline (text 37 010 B, table 166 B, volume3d 9 012 B). If it loses a byte
   on any file, it is not done.
2. Add the container's integrity and version fields behind a new mode, and prove old files
   still decode.
3. Move the directional permutation into production mode space, chosen by the new score.

Nothing in phase 4 starts before step 1 is measured.

## Preservation

`moc5_rc.py`, `moc5_volume.py` and `moc5_tab.py` are the reference. A part may be rewritten
for speed (the C literal core already is) only when its output is byte-identical, checked
with `cmp`. A mode byte is a format, not an implementation choice. `site/public/py/` is the
same code, kept equal by `python3 site/sync_py.py --check`.
