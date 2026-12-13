# MOC5 architecture — one core, five parts, one boundary

This page fixes the shape of the next generation and maps it to the code that
already works (commit `4c51014`). It is a contract, not a rewrite: every part
below exists today and stays where it is. New work plugs in behind these
interfaces; it does not replace them.

## The rule

One file in. One file out. Every compressed byte comes from MOC's own codec,
or the input is stored unchanged. No outside compressor can write a shipped
byte, and none may decide what MOC ships.

Measured at Part 72: the shipped bytes meet this rule (nine production entry
points, six inputs, rivals blocked). Two *rulers* do not yet: the size gate and
the geometry ranker still score with deflate level 1. Section 6 is the plan for
them, and it is the only work allowed before new modelling.

## The five parts

| part | job | code today | interface | must not change |
| --- | --- | --- | --- | --- |
| 1. Prediction engine | turn the file into a volume and a residual stream | `moc5_volume`: `delta_encode`, `med_encode`, `adaptive_encode`, `scan_order`; `delta1_encode`; `moc5_tab.encode`; `rank_predictors` | `residualise(data, axis, nx, ny) -> (choices, residuals)` | the inverse `restore` matches the forward call byte for byte |
| 2. Residual engine | decide the stream's shape: raw, 1-D delta, table columns, or a geometry | `moc5_rc`: `residualise`, `restore`, `_delta_hint`, `moc_only`, the `moc5_tab` wrap | `moc_only(data) -> (blob, tag, entry)` | the stored form is always a candidate, so no file grows |
| 3. Adaptive context engine | model the next bit from what both sides already decoded | `context_of`, `ResidualModel`, `MatchModel`, `LiteralModel`, `LiteralModel2`, `LiteralModel3`, APM and mixer tables | `encode_residuals` / `encode_lz` and their decoders | encoder and decoder share one definition of every context |
| 4. Entropy coder | turn probabilities into bytes | `RangeEncoder`, `RangeDecoder` (carryless, 32-bit range, 11-bit probabilities) | `bit(probs, idx, bit)`; `bit_p(p, bit)`; `finish()` | the bit order and the update rule; a changed coder is a new container |
| 5. Lossless decoder | rebuild the file, or refuse it | `decompress_lz`, `moc5_volume.decompress` (mode dispatch), `moc5_stream.decompress_stream` | `decompress(blob) -> bytes` | every mode ever shipped keeps decoding; bad input raises `ValueError`, never loops or over-allocates |

Parts 1 and 2 are the place where the code is least tidy: prediction lives in
three forms (volumetric in `moc5_volume`, 1-D in `moc5_volume.delta1_*`, table
in `moc5_tab`). That is allowed — they are three plans of one engine, chosen by
one function (`moc_only`) — but a new plan must present the same
`residualise`/`restore` pair and must keep `moc5_tab.encode`'s self-check.

## The flow

```
file bytes
   │
   ▼  plan choice: raw | 1-D delta | table columns | geometry (axis, gx, gy)
   ▼  prediction: residuals + the plan's side bytes
   ▼  adaptive context: activity, order-N, ROLZ matches, literal models
   ▼  MOC range coder
container: 24-byte header + plan + coded stream
```

Decoding is the same path backwards, and the header is the only thing it
trusts: every length, order and geometry is checked before a table is sized.

## The production boundary

One function is the authority:

```
moc5_rc.production(data, effort)  ->  (blob, tag)
     effort="search"  ->  moc_only: search, 1-D delta, table, stored
     effort="fast"    ->  the range coder over two geometry choices
```

Callers, and only these: `launch.py`, the `moc5_rc.py compress` command,
`moc5_stream.moc_block`, `site/public/py/engine.py` (the page), `serve_bench.run`
and `board/server._moc5` (both ship the container they measure).

The bench is separate and may call the rivals: `moc5_volume.pick_container`,
`moc5_rc.ship_best`, `moc5_rc.cheap_best`, `serve_bench.competitor_sizes`, and
the reference rows of the board. Nothing they return can reach a file: the
`ProductionOnlyTests` and `IsolationTests` classes fail if it does.

## Container modes

| mode | meaning | production writes it | decoder reads it |
| --- | --- | --- | --- |
| stored tag `0xFF` | one tag byte + the input | yes | yes |
| 0 | volumetric permutation + deflate | no | yes |
| 1 | predictor + deflate | no | yes |
| 2 | plain deflate | no | yes |
| 3 | predictor + range coder | yes | yes |
| 4 | predictor + ROLZ / literal model | yes | yes |
| 5 | bare Brotli payload | no | yes |
| 6 | table transform, MOC inside | yes | yes |
| 7 | filter + Brotli or LZMA | no | yes |
| 8 | 1-D delta, MOC inside | yes | yes |

A mode byte is a format, not an implementation choice: 0, 1, 2, 5 and 7 stay in
the decoder so old files open, and they are never written again.

## Invariants

These hold today and every future part must keep them:

1. **Round trip.** `MOC5Decode(MOC5Encode(F)) = F` for every mode and every
   input, including empty files and files at block boundaries.
2. **Stored floor.** A MOC5 file is never larger than the input plus one tag
   byte. No candidate can ship a larger result than the stored form.
3. **No rival bytes.** A shipped container is one of the modes marked "yes"
   above; the audit and its tests enforce it.
4. **Backward decode.** Every mode in the table, and every block-stream record
   ever written (including a deflate record), still decodes.
5. **One definition per context.** `context_of` is the only place the residual
   context formula lives; a second copy is a place for encoder and decoder to
   disagree. The same holds for every model's context hash.
6. **Distrust the header.** The decoder bounds every length, order and geometry
   before it allocates; a forged container fails quickly (`HostileInputTests`).

## Order of work

Nothing new is added until step 1 is done and measured.

1. **Remove the two rulers.** Give `rank_predictors` and the two size gates a
   MOC-native score. A range-coder gate was measured and rejected on
   `corpus3d/cloud.ply` (102.1 % of size against 92.6 % for deflate -1), so this
   needs a stronger MOC-only test, not the first one that fits.
2. **Measure it on the corpus.** The baseline is Part 71/72: text 37 010 B,
   table 166 B, volume3d 9 012 B, and the seven-file stream totals. A new ranker
   must not lose bytes on any file; if it wins, record the new numbers.
3. **Only then** a new plan or model, behind the interfaces above, with its own
   Part and its own measurement.

## What "preserve, do not replace" means

- The files `moc5_rc.py`, `moc5_volume.py` and `moc5_tab.py` are the reference
  implementation. The next generation grows inside them.
- A part may be rewritten for speed (the C literal core already is) only if its
  output is byte-identical. The test for that is `cmp`, not a review.
- A new container mode may be added; an old one is never repurposed. The mode
  byte is the compatibility contract.
- The site copy under `site/public/py/` is the same code, checked by
  `python3 site/sync_py.py --check`. It is not a second implementation.
