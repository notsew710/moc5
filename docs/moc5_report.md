# MOC 5.0 — 3D volume engine: audit and measurements

You posted the design and four code drafts. I rebuilt the engine so it actually round-trips,
then measured both halves of the idea — **sweeping the volume** and **predicting neighbours** —
on five data types. Everything below is measured, not estimated. All sizes are bytes at zlib
level 9 unless stated.

Files: `moc5_volume.py` (engine), `moc5_lab.html` (3D lab), `bench_results.txt` (raw run).

---

## 1. Defects in the drafts

The drafts are a good sketch but none of them can compress anything losslessly yet:

1. **There is no inverse.** `compress_candidate` returns compressed permuted bytes and nothing
   else; the direction `(az, el)` is never stored. Even if you wrote a decompressor, it could not
   know the permutation. As written the pipeline is lossy.
2. **Float sort keys are not portable.** `positions.sort()` orders by `x*dx + y*dy + z*dz` in
   IEEE doubles from `math.cos/sin`. A different libm or CPU may round two cells the other way,
   and decoding then silently corrupts data. Fixed by quantising each direction to an integer
   triple, reducing by gcd, and sorting exact integers — the header carries only `3 × int16`.
3. **The volume shape is guessed from the byte count.** `grid_shape` always makes a cube, so a
   512×512 image is cut into 64×64×64 cells and the "up" neighbour is 64 image rows away. That
   one assumption costs more than any sweep direction (see §3).
4. **The sweep search is the expensive part and the unproductive part.** 84 candidates over a
   100 KB buffer, each with an O(n log n) sort of 5-tuples, to find an ordering that deflate
   then ignores. It also never compares against plain zlib, so it cannot tell you it lost.
5. **The lab draft never touches data.** It is a spinning wireframe cube — no bytes, no scanning,
   no measurement, so it cannot show what the algorithm discovers.

The rebuilt engine fixes all five: exact integer directions, explicit geometry in the header,
a median and a block-adaptive predictor, and a container that never emits more than plain zlib.

---

## 2. Results

Corpus: Python stdlib source text, a 4 000-row CSV, a 512×512 8-bit raster, a genuine 64³
scalar field, and 200 KB of random bytes as a control. Sizes include the 24-byte header.

| file | bytes | zlib | best sweep (dir) | best predictor (axis, shape) | shipped | vs zlib |
|---|---|---|---|---|---|---|
| text.bin | 161 752 | 43 920 | 43 944 (0°/90°) | 43 944 (z, 32×5055) | 43 944 | −0.1% |
| table.csv | 157 372 | 42 894 | 42 918 (0°/90°) | 42 918 (z, 32×4918) | 42 918 | −0.1% |
| raster.bin | 262 144 | 180 503 | 180 527 (0°/90°) | **125 692** (avg, 512×512) | **125 692** | **+30.4%** |
| volume3d.bin | 262 144 | 74 217 | 63 327 (180°/0°) | **10 654** (x, 1024×256) | **10 654** | **+85.6%** |
| noise.bin | 200 000 | 200 071 | 200 095 (0°/−90°) | 200 095 (x, 59×59) | 200 095 | −0.1% |

The −0.1 % cases are the container header: the engine detects that no transform beats plain
deflate and falls back, so it can never be worse than zlib by more than 24 bytes.

### Held-out check (is it just search overfitting?)

Take each file, pick the best configuration on the first half, apply it to the second half:

| file | chosen on first half | zlib on second half | with chosen config | gain |
|---|---|---|---|---|
| raster.bin | avg, 512×256 | 90 582 | 63 080 | +30.4% |
| volume3d.bin | x, 1024×128 | 39 607 | 5 668 | +85.7% |
| text.bin | z, 32×2528 | 21 793 | 21 817 | −0.1% |
| table.csv | z, 32×2459 | 21 764 | 21 788 | −0.1% |

The half-file configs are the same as the full-file configs and the gains land identically, so
the win is real structure, not a lucky direction. (Caveat: these files are homogeneous; a mixed
file would need the configuration re-chosen per block, which mode `adapt` is the first step toward.)

---

## 3. What the numbers say

**Sweeping the volume mostly does not compress.** A permutation preserves the byte histogram, so
order-0 entropy is unchanged; only context for the LZ/deflate match finder changes. Across text,
CSV, raster and noise, **0 of 62 distinct directions beat the original byte order** — the search
kept rediscovering the identity permutation, and the worst sweeps were 60 KB worse. On the genuine
64³ volume, **16 of 62 directions did beat it** (74 217 → 63 327, +14.7 %), which is the one place
the hypothesis of §MOC 5.0 holds. Sweeping is a real signal only when the data is really volumetric.

**Prediction is the engine.** The same volume, same bytes: 3D neighbour differencing gave −30 % on
the raster and −86 % on the volume, without a single direction being searched.

**Geometry matters more than direction.** Compressing the 512×512 raster with the cube layout
(64-byte rows) gave 131 082; the same x-delta with correct 512-byte rows gave 125 679 — about 4 %,
more than any sweep direction produced on that file, for zero search cost. This is the item your
roadmap lists first ("every byte gets a position in the volume") and it is the one that pays.

**Text and noise are settled.** deflate already captures what is there; every predictor and every
sweep made them larger. Any future engine needs a cheap detector that says "leave this alone".

---

## 4. Where the remaining gain is

The measurements point away from search and toward **coding the residuals better**:

1. The winners are `avg` (2D) and `x` (3D field) residuals; deflate then codes them as bytes.
   A residual stream out of a good predictor wants an **arithmetic/rANS coder with an adaptive
   context** (e.g. context = magnitude of the two neighbour residuals). That is typically another
   10–25 % over deflate on exactly this data, and it is where "lossless compression engine"
   actually lives. zlib is now the bottleneck, not the scan.
2. Keep geometry search, drop the full 360° sweep, or keep it only as a cheap probe that enables
   volumetric permutation when it wins by more than its own header cost.
3. Mixed files need per-region configuration (`adapt` generalises to per-block predictor *and*
   geometry choice, with the choices stored in the header).

---

## 5. The lab

`moc5_lab.html` is a single self-contained page (needs internet for the Three.js CDN). It loads a
file or a synthetic raster, maps each byte to a voxel coloured by value, draws the volume, animates
the sweep plane along the chosen azimuth/elevation, and measures real `deflate-raw` size for the
direction you pick or for all 72 directions at once. It reports the honest result — for most data
the sweep will not beat the baseline, and now you can watch that happen.

Not verified visually: I have no browser here, so the page's JavaScript was syntax-checked only.
Open it and the cube should orbit-drag, and "Search 360°" should fill the table.

---

# Part 2 — adaptive-context entropy coder (`moc5_rc.py`)

§4 predicted 10–25 % from replacing deflate with an adaptive coder on the residuals.
Measured, on the same corpus: **9.4 % on the one file where it applies, and a tie overall.**
Here is exactly what was built and what the numbers say.

## The coder

* **Binary range coder**, LZMA layout: 32-bit range, 11-bit probabilities, adaptive
  shift 5. No probability tables are transmitted; every counter starts at p = 1/2.
* **Layer 1, local activity.** Residual byte → signed magnitude, coded as zero flag →
  unary bit-length → mantissa bits → sign. Context: `min(15, |left residual| + |up
  residual|)`, i.e. how noisy this neighbourhood is, computed from data the decoder
  already has. 256 adaptive counters.
* **Layer 2, order-N context prediction.** A 20-bit hash of the previous N residuals
  indexes a table holding the byte that followed that context last time. The coder
  guesses only where the table already has an entry, spending one adaptive flag, and on a
  miss codes the difference through layer 1. N ∈ {0, 4, 8} is tried and the winner is
  written into the header byte, so the choice is part of the format, not of the data.

Both layers and every order round-trip: 60 random residual streams and the full container
matrix (7 predictor axes × 4 geometries × 2 orders) decode byte-identically, and the CLI
end-to-end compress/decompress of the raster is identical to the input.

## Results (containers include the 24-byte header, plain-deflate fallback on both pipelines)

| file | zlib | lzma | best predictor+deflate | coder N=0 | coder auto (N) | vs deflate | vs zlib |
|---|---|---|---|---|---|---|---|
| text.bin | 43 920 | 39 188 | 43 944 | 43 944 | 43 944 (4) | 0.0 % | −0.1 % |
| table.csv | 42 894 | **16 980** | 42 918 | 42 918 | 42 918 (4) | 0.0 % | −0.1 % |
| raster.bin | 180 503 | 143 748 | 125 692 | 113 898 | **113 898** (0) | **+9.4 %** | **+36.9 %** |
| volume3d.bin | 74 217 | 26 556 | **10 654** | 74 241 | 23 167 (8) | −117.4 % | +68.8 % |
| noise.bin | 200 071 | 200 072 | 200 095 | 200 095 | 200 095 (0) | 0.0 % | −0.0 % |
| **total** | 541 605 | 426 544 | **423 303** | 475 096 | **424 022** | −0.2 % | +21.7 % |

The zero rows are the fallback talking: the coder cannot beat plain deflate on text and
noise, and the container ships deflate instead.

**Held-out check** (config chosen on the first half, applied to the second): the picks are
identical on both halves and the gains reproduce — raster +9.8 %, volume3d −116.4 %,
text −74.2 %. So the model selection generalises; the losses are real, not noise.

## What it means

1. **The coder wins exactly where prediction leaves noise.** On the raster the residuals are
   near-random locally, which is what an adaptive magnitude model is for: 125 692 → 113 898,
   and 36.9 % below zlib. That is the real, reproducible gain: about 10 % over the best
   deflate pipeline on continuous-tone data.
2. **It loses where the residual stream is highly repetitive.** The 64³ volume's residuals
   repeat with a visible period; deflate's 32 KiB match window expresses that in a few bytes
   per repeat, while a byte-at-a-time model pays per byte. 10 654 vs 23 167. Raising the
   context order to 8 closed most of the gap (74 241 → 23 167) but cannot match LZ77.
   A byte-oriented order-N model is not a match model.
3. **Text and CSV want neither half of this engine.** lzma gets 16 980 on the CSV where the
   predictor pipeline gets 42 918 — the predictor actively destroys structure that LZ uses.
   The current fallback (plain zlib) is far too weak; it should fall back to an LZ-grade coder.
4. **Net: a tie (−0.2 % vs the deflate pipeline, +21.7 % vs zlib), not the 10–25 % §4 guessed.**
   The honest read is that the remaining gap is architectural, not a tuning problem.

## What would actually beat deflate across the board

**ROLZ / LZP + a range coder**: keep the match step, but code matches as (short offset into
an LZ table, run length) instead of copying bytes — this is the architecture of LZMA, LZ4+ANS
and of every modern lossless codec, and it is the only known way to hold both properties at
once (long matches *and* fractional-bit entropy coding). Concretely, the next build should be:

1. a match table keyed on 2–4-byte contexts, emitting `(context id, match length)` tokens;
2. this module's layer-1 model, unchanged, as the literal/escape coder;
3. per-block selection between that and the predictor path, with the choice in the header
   (the `adapt` mode already does this for prediction axes).

That is a real build, roughly the size of this engine again, and it is the one with a credible
path to 15–25 % over zlib on every file type rather than on one of five.

---

# Part 3 — ROLZ match layer (`moc5_rc.py`, mode 4)

Part 2's coder had no way to say "these bytes repeat"; it paid per byte. Part 3 adds the match
step: a hash of the previous N residuals indexes a set of K recent candidates (the reduced-offset
set), the encoder takes the longest match and emits `flag → length → candidate index`, skipping the
matched bytes, with literals still coded by layer 1. N and K are stored in the header, so the
decoder rebuilds the identical table. Encoder tries (N, K) ∈ {(3,4), (8,4), (8,16)} and records
the winner.

## Results (containers include the 24-byte header, plain-deflate fallback on every pipeline)

| file | zlib | lzma | pred+deflate | coder alone (Part 2) | + ROLZ | ROLZ N/K | vs deflate |
|---|---|---|---|---|---|---|---|
| text.bin | 43 920 | 39 188 | 43 944 | 43 944 | 43 944 | 3/4 | 0.0 % |
| table.csv | 42 894 | **16 980** | 42 918 | 42 918 | 42 918 | 3/4 | 0.0 % |
| raster.bin | 180 503 | 143 748 | 125 692 | 113 898 | 114 511 | 3/4 | **+8.9 %** |
| volume3d.bin | 74 217 | 26 556 | **10 654** | 23 167 | **10 513** | 8/16 | **+1.3 %** |
| noise.bin | 200 071 | 200 072 | 200 095 | 200 095 | 200 095 | 3/4 | 0.0 % |
| **total** | 541 605 | 426 544 | 423 303 | 424 022 | **411 981** | | **+2.7 %** |

The engine now beats the best deflate pipeline and lzma on the total (+2.7 % and +3.4 %),
and that is the first time either is true.

## But look at where the win comes from

**On the repetitive data the match layer closed the gap without passing it.** volume3d went
23 167 → 10 513 by adding match tokens, i.e. from 117 % behind deflate to 1.3 % ahead. On the
held-out half of the same file the result flips: ROLZ 6 214 vs deflate 5 668 (−9.6 %). A 1.3 %
edge on a 262 KB file is inside the noise of table warm-up, so the honest statement is **parity
on periodic data, not a win**.

**Essentially the whole net gain is the raster.** Of the 11 322 bytes saved against the deflate
pipeline, 11 181 (98.8 %) are the raster, where no matches exist at all and the win is layer 1's
entropy coding. Four releases of work on the match side bought 141 bytes.

**Text and CSV still fall back, and lzma is still far ahead of everything here.** On the CSV,
lzma gets 16 980 where the entire predictor pipeline gets 42 918. Two specific reasons:

* literals are coded against local residual activity only — there is no order-N literal context,
  so text costs ~4.4 bits/byte against zlib's 2.17;
* the match finder is greedy, single-pass, with no optimal parsing, no repeat offsets and no
  match-length-aware length coder — LZMA has all three.

## Held-out check

Config chosen on the first half of each file, applied to the second half:

| file | pick | zlib | deflate | ROLZ | vs deflate |
|---|---|---|---|---|---|
| raster.bin | avg 512×256, N/K 3/4 | 90 582 | 63 080 | 57 218 | **+9.3 %** |
| volume3d.bin | x 1024×128, N/K 8/16 | 39 607 | 5 668 | 6 214 | −9.6 % |
| text.bin | z 32×2528, N/K 3/4 | 21 793 | 21 817 | 28 905 | −32.5 % |
| table.csv | z 32×2459, N/K 3/4 | 21 764 | 21 788 | 29 531 | −35.5 % |

The picks reproduce exactly, so the selection is stable; the raster gain is real and reproducible
at ~9 %, and the volume result is a coin flip that happens to land slightly ahead on the full file.

## What is left

1. **Order-N literal context** (the actual PPM/CM step). This is the single biggest missing piece:
   it is what makes text and CSV cost ~3 bits/byte instead of ~5, and it is orthogonal to the
   match layer. Expected: closes most of the text/CSV gap to zlib, maybe past it.
2. **Optimal parsing + repeat offsets** for the match layer, as in LZMA. Greedy matching with a
   fresh 4-bit candidate index every token is what holds the periodic file at parity instead of
   ahead.
3. **A serious fallback.** The container still falls back to zlib. It should fall back to an
   lzma-grade path, because on text/CSV that is a 2.5× difference and no amount of work on the
   residual coder changes it.

Ordered by expected return, (1) then (3) then (2).

---

# Part 4 — order-N literal context model

Part 3's literals were coded against local residual activity only, which is right for smooth data
and wrong for text. Part 4 replaces them, per file, with a real context model.

## The model

Three byte contexts: the previous byte exactly, plus two hashed contexts of length 2 and 4.
Each carries a probability for every node of the byte's binary tree, and they are averaged with
weights equal to how often that exact (context, node) pair has been visited. That count weighting
*is* the backoff: a novel long context gets weight 0 and the order-1 estimate decides, which is
what PPM buys with escape symbols, without transmitting escapes. Minimum match length is also a
per-file choice now, and (N, K, literal model, min-match) all live in the header.

## Results

| file | zlib | lzma | pred+deflate | Part 3 | + literal model | pick N/K/L/M |
|---|---|---|---|---|---|---|
| text.bin | **43 920** | 39 188 | 43 944 | 43 944 | 43 944 (fallback) | 3/4/1/3 |
| table.csv | 42 894 | 16 980 | 42 918 | 42 918 | **39 949** | 3/4/1/6 |
| raster.bin | 180 503 | 143 748 | 125 692 | 114 511 | 114 511 | 3/4/0/3 |
| volume3d.bin | 74 217 | 26 556 | 10 654 | 10 513 | 10 513 | 8/16/0/3 |
| noise.bin | 200 071 | 200 072 | 200 095 | 200 095 | 200 095 | 3/4/1/3 |
| **total** | 541 605 | 426 544 | 423 303 | 411 981 | **409 012** | |

## Did text and CSV stop losing?

**CSV: yes.** 42 918 → 39 949, which is 6.9 % under the best deflate pipeline and 6.9 % under
zlib itself (2.03 bits/byte against zlib's 2.18). That is the first file where the engine beats
plain zlib outright rather than by falling back.

**Text: no, by 1.4 %.** The literal model moved text from 56 431 to 44 542 (2.20 bits/byte); zlib
is 43 920 (2.17) and lzma 39 188 (1.94). Since 44 542 > 43 920 + 24 the container falls back, so
the *shipped* number is unchanged at 43 944. The gap is now 622 bytes on 161 752, i.e. parity in
practice, but a loss on the record.

**lzma is still far ahead on CSV** (16 980, 2.35× smaller than this engine). Repeat offsets plus
optimal parsing is what pays there: CSV rows differ only in their digits, so the same match is
reused with tiny literals and LZMA codes an offset once and repeats it. Our finder re-prices a
candidate index on every token.

**Raster and volume are unchanged** because the per-file search keeps picking the residual
magnitude model there (literal model 0) — correct, since those residuals have small magnitudes
and no byte-context structure.

## Two real bugs found in the new model

Both were caught by a sanity check that should never fail: two configurations that must produce
different output produced byte-identical sizes.

1. **Index from the low bits of a multiply.** Multiplication leaves low bits determined by the
   low bits of the operand, so every context length ≥ 3 bytes hashed to the same slot — the
   "order-6" model was a silent duplicate of the order-3 one. Fixed by taking index bits from the
   top of the product.
2. **Node term shifted away.** After fix 1, adding the 32-bit tree-node id and then shifting right
   by 44 discarded it entirely, collapsing all eight bit-nodes of a byte onto one counter. Fixed
   by mixing node into the value *before* the multiply.

Neither would have shown up in a round-trip test — both compress and decompress consistently, and
both are symmetric. Only comparing sizes across configurations exposes them.

## Held-out check

| file | pick | zlib | deflate | this engine | vs zlib |
|---|---|---|---|---|---|
| table.csv | 3/4/1/6 | 21 764 | 21 788 | 20 779 | **+4.5 %** |
| raster.bin | 3/4/0/3 | 90 582 | 63 080 | 57 218 | **+36.8 %** |
| text.bin | 3/4/1/3 | 21 793 | 21 817 | 23 837 | −9.4 % |
| volume3d.bin | 8/16/0/3 | 39 607 | 5 668 | 6 214 | +84.3 % |

The CSV and raster wins reproduce on unseen halves; text still loses, consistently, by ~9 %.

## What would close text

Text is now decided by a few hundred bytes, so small, well-known gains would flip it:

1. **An SSE/APM stage** (secondary symbol estimation): a small table that refines the mixed
   probability using the model's own recent error rate. Typically 3–5 % on text, and it is the
   standard last stage in lpaq/paq-class coders.
2. **Adaptive mixing weights** instead of count weights (logistic mixing), typically another 2–4 %.
3. **A third context** (order-3) in the mix; the sweep shows the model is sensitive to which two
   orders it gets, which suggests it is under-parameterised.

For CSV, the remaining 2.35× to lzma is not a modelling problem, it is the match finder: repeat
offsets and optimal parsing.
