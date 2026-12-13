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
scalar field, and 200 000 random bytes as a control. Sizes include the 24-byte header.

Byte counts are exact. Prose deltas in KB are 1024-byte units (`4 101 B = 4.0 KB`); prose
*file-size* labels follow the byte count in decimal (`text.bin` is 161 752 B ≈ 161 KB), which is the
only place the two conventions meet, and the tables always carry the exact bytes.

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
| text.bin | 43 920 | 39 188 | 43 944 | 43 944 | **43 485** | 3/4/2/3 |
| table.csv | 42 894 | 16 980 | 42 918 | 42 918 | **27 532** | 3/4/2/6 |
| raster.bin | 180 503 | 143 748 | 125 692 | 114 511 | 114 511 | 3/4/0/3 |
| volume3d.bin | 74 217 | 26 556 | 10 654 | 10 513 | 10 513 | 8/16/0/3 |
| noise.bin | 200 071 | 200 072 | 200 095 | 200 095 | 200 095 | 3/4/1/3 |
| **total** | 541 605 | 426 544 | 423 303 | 411 981 | **396 136** | |

The table.csv and text.bin figures are the currently shipped model, which `lzbench` picks per file.
At literal model 1 — the model this section describes — the CSV was 39 949 and text 43 944 (a
fallback); Part 6 took the CSV to 33 241, Part 8 to 32 418, Part 10's retuned shifts to 27 597 and
Part 11's mixer rate to 27 532, which is also where text stopped falling back (43 485). The other
three rows are unchanged.

## Did text and CSV stop losing?

**CSV: yes.** 42 918 → 39 949 at literal model 1, which is 6.9 % under the best deflate pipeline
and zlib itself (2.03 bits/byte against zlib's 2.18) — the first file where the engine beats plain
zlib outright rather than by falling back. Part 6 replaces this stage with a mixed model and takes
the same file to 33 241, Part 8 to 32 418, Part 10 to 27 597 and Part 11 to **27 532** (35.8 % under
zlib), so 39 949 is now one rung of a long ladder, not the shipped number.

**Text: no, by 1.4 %.** The literal model moved text from 56 431 to 44 542 (2.20 bits/byte); zlib
is 43 920 (2.17) and lzma 39 188 (1.94). Since 44 542 > 43 920 + 24 the container falls back, so
the *shipped* number was unchanged at 43 944 — at this point in the ladder. Parts 6–11 improve the
literal model by 31 % on the CSV (39 949 → 27 532) and 23 % on text (56 431 → 43 485), and text
finally stops falling back at 43 485 (Part 11).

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
| table.csv | 3/4/2/6 | 21 764 | 21 788 | 13 965 | **+35.8 %** |
| raster.bin | 3/4/0/3 | 90 582 | 63 080 | 57 218 | **+36.8 %** |
| text.bin | 3/4/2/3 | 21 793 | 21 817 | 22 573 | −3.6 % |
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

# Part 5 — optimal parsing and repeat offsets (negative result)

The CSV column is the engine's largest loss against `lzma` (39 949 vs 16 980, 2.35×). §254
"what is left" blamed the greedy match finder with no optimal parsing and no repeat offsets.
That diagnosis was tested directly. It is wrong, and the code was reverted.

## What was built

* **Optimal parsing.** A forward DP over the same reduced-offset table both sides build (the
  table is filled from raw positions, so it is parse-independent and can be walked ahead of
  the emission loop). Token prices: literal price × 1, length ≈ 2·bit_length(L − min) + 1,
  distance ≈ 2 + slot_bits.
* **Repeat offsets.** Four LZMA-style distances. First version as a separate `isRep` flag plus
  a unary index; second version folded into the distance symbol itself (`nslots + 4` symbols
  on one adaptive tree), with the emitter upgrading any match whose distance is already an
  active repeat.
* Literal price swept 1–7 bits; minimum match 3, 4, 6, 8, 10, 12.

Everything round-tripped — 90 container/predictor/config combinations, no corruption — and was
still 0.9 % worse than the code it would replace.

## Measured, table.csv (157 372 B; zlib 42 894, lzma 16 980)

| configuration | bytes | vs greedy |
|---|---|---|
| mode 4 greedy (unchanged baseline) | **39 949** | — |
| mode 5, rep flag + unary index | 41 102 | +1 153 |
| mode 5, reps folded into the distance symbol | 40 361 | +412 |
| mode 5, as above, literal price swept 1–7 | **40 321** | **+372 (0.93 %)** |
| mode 5, min match 8 / 10 / 12 | 40 475 / 40 724 / 43 995 | worse |

Runtime roughly doubled (~2.5 s vs ~1.1 s per file) for the loss.

## Why it lost

Instrumented token counts on the same file:

| | matches | match bytes | mean len | median | **max** | repeat rate |
|---|---|---|---|---|---|---|
| greedy | 9 691 | 71 281 (45.3 %) | 7.4 | 6 | **10** | 59 % |
| optimal DP | 12 164 | 76 234 (48.4 %) | 6.3 | 6 | **10** | 37 % |

1. **There is nothing to optimise.** Every CSV row is unique (`i`, `user00000+i`,
   `1700000000+i`), so the longest match anywhere in the file is **10 bytes** and the median is
   6 — the minimum. Greedy already takes the longest of its four candidates, which at 6 bytes is
   already optimal; the DP's only freedom is to fragment matches, and it did: 25 % more matches
   for 3 % more coverage.
2. **Repeat distances do not pay for themselves.** Repeats fire on only 37–59 % of tokens, so
   widening the distance index from 2 bits (4 slots) to an adaptive 3-bit tree (8 symbols) costs
   more than the repeat tokens save. Removing the extra flag bit recovered 741 bytes; not enough.

## What this rules out

`lzma`'s 0.86 bits/byte on this file cannot be a match-coding result: with a 10-byte ceiling on
matches there is almost no match structure to code. The whole 22.4 KB gap (39 949 → 16 980) is **literal
modelling** — byte contexts and a properly mixed probability model over the CSV's field
structure. Match-side work (optimal parsing, repeat offsets, longer searches) is a dead end for
this file and should not be attempted again without a full-dictionary match finder that can
actually find longer matches first.

Corrected direction: the literal context model (§342) and an SSE/APM stage, on both CSV and text.
That direction is taken up in Part 6.

---

# Part 6 — mixed-context literal model (`lit_mode = 2`)

Part 5's verdict was that the CSV gap is literal modelling, not match coding. Part 4 already had an
order-N literal model, but it combined its contexts by visit count. Part 6 turns that stage into a
real context mixer, and it is the change that finally moves the total.

## The model

Four inputs, each holding a probability for every node of the byte's binary tree:

| input | context |
|---|---|
| `m0` | order-0 (node only) |
| `m1` | previous byte exactly, × node |
| `m2` | 20-bit hash of the last 2 bytes, × node |
| `m3` | 20-bit hash of the last 4 bytes, × node |

The four stretched probabilities are combined by **logistic mixing** with per-node weights trained
online (`dw = (err · stretched input) >> 16`), where `err` is the coding error of the mixed
prediction itself — so a context that keeps being wrong loses its vote instead of merely staying
quiet, which is what count weighting could not do. The mixed probability then passes through an
**APM/SSE stage**: a 4096-context table indexed by (previous byte, high bits of node), 33 bins,
interpolated between the two nearest bins and adapted with shift 6.

The learning-rate shift was swept: 15 oscillates (weights overshoot and never settle), 16 is the
knee, 17 and above adapt too slowly to pay back within a 157 KB file. It lives in `MIX_SHIFT`.

`lit_mode = 2` is a value inside the **existing mode-4 container**, not a new mode: both sides pick
the model from the header, so no format break and every older blob still decodes. `LZ_COMBOS` now
carries two entries at literal model 2, and `lzbench` keeps the smallest result per file the same
way it does for every other (N, K, L, M).

## Results

| file | literal model 1 (Part 4) | literal model 2 | lzma | shipped pick |
|---|---|---|---|---|
| table.csv | 39 949 | **33 241** | 16 980 | 3/4/2/6 |
| text.bin | 45 221 | 47 835 (falls back to 43 944) | 39 188 | 3/4/1/3 |
| raster.bin | 114 511 | — (model 0 still wins) | 143 748 | 3/4/0/3 |
| volume3d.bin | 10 513 | — (model 0 still wins) | 26 556 | 8/16/0/3 |
| noise.bin | 200 095 | — (falls back) | 200 072 | 3/4/1/3 |
| **total** | 409 012 | **402 304** | 426 544 | |

These are the numbers for the model exactly as this section introduced it. Part 8 then adds a second
APM stage to it and takes the same file to 32 418 and the total to 401 481. Part 10 then retunes the
three adaptation shifts to 1/5/4, giving 27 597 and 396 660.

**table.csv: −6 708 bytes (−16.8 %) from the literal stage alone**, 39 949 → 33 241. That is 22.5 %
under the best deflate pipeline, 1.69 bits/byte where zlib needs 2.18, and it moves the gap to
`lzma` from 2.35× to **1.96×** — the first time anything has moved that gap at all, after match-side
work (Part 5) failed to move it by a single percent. Coding statistics: the literal stream went
from 2.507 to 1.894 bits/byte, −24.5 %.

**text.bin got worse**, 45 221 → 47 835 (+5.8 %). Nothing in the corpus selects model 2 there, so
the per-file pick keeps model 1 and the shipped text number is unchanged. This directly contradicts
"What would close text" in Part 4, which predicted 3–5 % on text from an SSE/APM stage. Measured,
that prediction is **wrong** and is withdrawn: text was already the one file where byte contexts
carry most of the signal, so a heavier mixer mostly adds noise and dilution on 161 KB.

**Total: 409 012 → 402 304**, i.e. 5.0 % under the best deflate pipeline and 5.7 % under `lzma`
(previously 3.4 % and 4.1 %).

## Cost

`lzbench` grew from 70.7 s to 137.3 s, because it now runs six candidate configurations per file
per pass and model 2 costs about 2.2× a model-1 encode. That is the price of the per-file search;
a production encoder would pick the model once per data class and skip the sweep.

## Two bugs, both silent

Neither showed up as corruption — a symmetric model compresses and decompresses consistently no
matter how wrong it is. Both showed up only as size:

1. **Stretch table off by one.** Counters initialise at 2048, so `STRETCH` needs 2049 entries; the
   table was sized 2048 and the top entry was silently the last valid logit.
2. **Inverted update target.** This coder's `p` is **P(bit == 0)** (`bound = (range >> 11) * p`), so
   both the mixer error and the APM target must be `(1 - bit) << 11`, not `bit << 11`. With the
   sign flipped the model learned the complement of the data and did slightly worse than model 1
   while remaining perfectly lossless.

---

# Part 7 — position-within-row context (negative result)

Part 6 closed the CSV gap by 16.8 % with byte contexts alone. The obvious next context for
*tabular* data is position: in a CSV, a byte's offset within its record decides which field it
belongs to. This is LZMA's `lp` (literal position bits) idea, and it was expected to be the
natural next win on `table.csv` specifically. It is not; the code was reverted.

## What was built

A fifth mixer input: a counter table indexed by **(position within the row, node)**, folded into
the existing logistic mix with its own trained weight, plus the APM stage unchanged. Both sides
compute the position from the absolute output index, so it is symmetric and carries no state. The
row width is the container's geometric `nx` (32 for the shape the bench picks on both files); the
number of column bins was made a module constant, `COL_CTX`, so it could be swept.

Everything round-tripped (13/13 tests, plus the 90-combination sanity matrix) at every bin count.

## Measured

base = the shipped 4-input model on the same configuration; negative percentages are losses.

| column bins | table.csv (base 33 241) | text.bin (base 52 013) |
|---|---|---|
| 2 | 33 380 (−0.42 %) | 53 046 (−1.99 %) |
| 4 | 33 292 (−0.15 %) | 52 978 (−1.86 %) |
| 8 | 33 533 (−0.88 %) | 52 956 (−1.81 %) |
| 16 | 33 927 (−2.06 %) | 53 015 (−1.93 %) |
| 32 | 34 378 (−3.42 %) | 53 131 (−2.15 %) |

Every bin count lost on both files, and on the CSV the loss grows with the number of columns.

## Why it lost

The CSV's records average **39.33 bytes** (4 000 rows, 23–40 bytes each, `id,name,city,amount,ts`),
while the container's geometry stride is **32**. So `position mod 32` does not track the column at
all: it slips by 7.3 bytes per row and lands on a different field each time. More bins do not buy
more resolution, they buy a sharper aliasing pattern, which is exactly the monotone trend in the
table.

The 2-bin result is the informative one for the other direction: splitting literals into even and
odd positions can barely mislead anyone, and it still costs 0.42 %. That is plain dilution — a
fifth input with near-zero information still takes a share of the mix and slows every other model's
weight from converging. On `text.bin`, where position is meaningless, the loss is a flat ~2 % at
every bin count, the signature of an input that carries nothing.

## What this does and does not rule out

It rules out position-within-row **as the container can express it today**: the header carries a
geometric shape (32 × 4918), never a record length, so the coder cannot know where a row begins.
A proper test needs a record-length field in the header and a per-file search for that stride.

It does not rule out column context in principle — on a real table with a fixed stride it is one of
the best contexts there is. But given that byte contexts alone already took 16.8 % off this file,
and that the remaining 1.96× to `lzma` is a match-model and parsing gap (Part 5), spending header
space on a record length is not where the return is.

## Where the literal model stands

Model 2 is the shipped CSV path. (After Parts 8 and 10 the total is 396 660.) The next
candidates, in the order the measurements support them:

1. **A second APM stage** keyed on a different context (e.g. the order-2 hash rather than the
   previous byte). Cheap, and the standard lpaq/paq arrangement; untried here.
2. **Retuned counter adaptation** for the four inputs independently — all four still use shift 5,
   which was chosen for the residual model, not for this mixer.
3. **Not more behaviours on text.** Text is decided by the match layer, not by this model: model 2
   costs 5.8 % there while deflate still wins outright.

---

# Part 8 — second APM stage on the order-2 hash

The first item in "where the literal model stands" was a second APM keyed on a different context.
Built and measured: **it works, on both files** — the first literal-side change since Part 6 that
improves `text.bin` rather than only the CSV.

## What was built

Part 6's chain was *mixer → APM(previous byte, node) → coder*. Part 8 appends a second stage:

* **APM 2 context**: `h2 ^ ((node >> 3) · 0x9E3779B1)`, masked to 16 384 entries with 33 bins — the
  same 20-bit order-2 hash the `m2` counter table already uses, so the stage sees the two-byte
  history that a previous-byte APM structurally cannot.
* It is **chained, not averaged**: stage 1's output is stretched to select the two nearest bins in
  stage 2, and stage 2's interpolation is what reaches the coder, blended `W:4−W` with stage 1's
  value (`pf = (pr2 · W + pr1 · (4 − W)) >> 2`).
* Both tables are scored against the same target `(1 − bit) << 11` and adapted with shift 6, so the
  stage is trained whether or not its output is coded.

## Measured

`base` = the shipped Part 6 model on the same configuration.

| variant | table.csv | vs 1 APM | text.bin | vs 1 APM |
|---|---|---|---|---|
| 1 APM (Part 6) | 33 241 | — | 47 835 | — |
| 2 APM, W=0 (stage 2 computed, output unused) | 33 241 | 0.00 % | 47 835 | 0.00 % |
| 2 APM, W=1 | 32 914 | 0.98 % | 47 308 | 1.10 % |
| 2 APM, W=2 | 32 688 | 1.66 % | 46 905 | 1.94 % |
| 2 APM, W=3 | 32 530 | 2.14 % | 46 605 | 2.57 % |
| 2 APM, W=4 (stage 2 replaces stage 1) | 32 446 | 2.39 % | 46 411 | 2.98 % |
| 2 APM, W=4, 16 384 hash entries | **32 418** | **2.48 %** | **46 368** | **3.07 %** |
| 2 APM, W=4, 65 536 hash entries | 32 415 | 2.48 % | 46 362 | 3.08 % |

**W=0 is the control that makes the table trustworthy**: the second stage is computed and adapts its
counters, but none of its output is coded, and the size comes back *bit-identical* to Part 6's
(33 241 / 47 835). So the difference in every other row is the stage itself, not an incidental
change to the surrounding model.

The gain is monotone in the blend weight and still climbing at W=4, the largest value the /4 blend
admits. Rather than invent a wider blend, I took the structural reading: at W=4 the order-1 APM no
longer reaches the coder at all, so it survives only as the bin-selection input for stage 2. Table
size was then swept separately — 16 384 entries is the pick, since 65 536 buys 3 bytes on the CSV
and 6 on text for 4× the memory and a slower per-model init.

## Results

| file | Part 6 | Part 8 | lzma |
|---|---|---|---|
| table.csv | 33 241 | **32 418** | 16 980 |
| text.bin | 47 835 (falls back to 43 944) | 46 368 (still falls back) | 39 188 |
| **total** | 402 304 | **401 481** | 426 544 |

**CSV: 33 241 → 32 418 (−2.48 %)**, i.e. 1.648 bits/byte against zlib's 2.181, 24.4 % under zlib,
and the gap to `lzma` goes 1.96× → **1.91×**. Cumulative from the pre-literal-model baseline:
39 949 → 32 418, −18.9 %.

**Text: 47 835 → 46 368 (−3.07 %).** That is real and it is the first literal-side gain on text,
but 46 368 is still above 43 920 + 24, so the container keeps falling back and the shipped text
number does not move. Part 7's conclusion — that text is decided by the match layer, not by this
model — survives, with the correction that this model does now help text a little.

**Total: 402 304 → 401 481**, i.e. 5.2 % under the best deflate pipeline and 5.9 % under `lzma`
(5.0 % and 5.7 % before this stage).

**Held-out** (CSV, config chosen on the first half): 16 905 → **16 426** on the second half, against
zlib 21 764 and pred+deflate 21 788 — +24.5 % vs zlib, up from +22.3 %. The gain reproduces on
unseen data, so it is not the model memorising the first half.

## Cost

`lzbench` went 137.3 s → 168.1 s (+22 %); a model-2 encode is now roughly 25 % slower than inside
Part 6. `selfcheck` still passes all three groups (60 residual streams, 42 container combinations,
9 samples × 6 combos × 5 axes × 2 shapes), so the chained stage is symmetric.

## Why it works, and what it says about the order-1 stage

Part 6's APM corrects the mixed probability in a 256-way context (the previous byte). The mixer's
order-2 hash input knows more, but its own correction is spread over the whole node space. The new
stage is the product of the two — two-byte history × tree position — which is strictly finer than
either, and on tabular data that resolution is exactly what exists to be exploited.

The monotone climb to W=4 is itself a finding: as a *coder*, the order-1 APM is dominated — its
probability never reaches the coder at W=4. It survives because it feeds stage 2's bin selection.
That looked like an easy simplification (feed stage 2 the stretched mixer output and drop stage 1),
so it was built and measured. It is faster and worse: see Part 9.

## What is left on the literal model

1. ~~**Independent adaptation shifts per input.**~~ Done in Part 10: 5/6/6 → 1/5/4, worth −14.9 % on
   the CSV.
2. ~~**A stage-2-direct variant**, dropping the order-1 APM.~~ Built and rejected in Part 9: 21 %
   faster and 3.1–6.2 % larger.
3. **An order-4 hash APM as a third stage**; the pattern of this part says finer context pays, but
   the corpus is only ~160 KB per file, so dilution is a real risk.

---

# Part 9 — stage 2 fed from the mixer directly (negative result)

Part 8 ended with a suspicion: at W=4 the order-1 APM's probability is never coded, so it looks like
dead weight that only slows the encoder down. Dropping it makes encodes measurably faster — and the
output **3.1–6.2 % larger**. Rejected.

## What was built

A variant of the shipped model with the order-1 stage removed end to end: no `apm` table, no init
loop, no update, no slot. Stage 2 is binned on `STRETCH[p]` (the mixer's own output) instead of on
stage 1's refined value, and its interpolation `pr2` is coded with no blend. 1 259 lines against
the shipped 1 294, and it round-trips: 24 container/predictor combinations plus the empty, random
and long-run cases.

## Measured

| file | chained (shipped) | direct, 16 384 | direct, 65 536 | encode time |
|---|---|---|---|---|
| table.csv | **32 418** | 33 440 (+3.15 %) | 33 425 (+3.11 %) | 3.3 s → 2.6 s (−21 %) |
| text.bin | **46 368** | 49 224 (+6.16 %) | 49 256 (+6.23 %) | 2.0 s → 1.8 s (−10 %) |

So the speed prediction was right and the size prediction ("may gain slightly") was wrong in the
other direction. Enlarging the stage-2 table does not recover it either — 65 536 entries differ from
16 384 by 15 bytes on the CSV and are *worse* by 32 on text.

## Why it loses

The mixer's `p` is a weighted sum of logits, not a calibrated probability. It is systematically
over- or under-confident, and its raw logit therefore lands in the wrong bin of a 33-bin table. The
order-1 APM exists to fix exactly that: it maps the mixer's logit to the observed frequency in the
previous-byte context, which is the strongest single calibration available. Stage 2 then interpolates
in a well-calibrated neighbourhood and only has to refine it.

Remove stage 1 and stage 2 is asked to do calibration *and* refinement at once, from a coarser
context (order-2 hash × node). That is why the loss is much larger on text (+6.2 %) than on the CSV
(+3.1 %): on text the previous byte carries most of the signal, so removing its calibration hurts
more.

So Part 8's reading needs one correction, now made there: the order-1 APM is dominated as a *coder*,
but it is not redundant — it is the calibration step that makes the finer stage work.

## Where the speed went

One `STRETCH` lookup, two table reads and two table updates per coded bit, which is 10–21 % of an
encode here. If encode time ever matters more than 3 % of size this is the knob to turn; for the
stated goal — beat deflate and lzma on size — it is not worth taking.

The shipped model is unchanged by this part, so `results/*.txt` were untouched; the figures quoted
above are the state before Part 10 retuned the adaptation shifts.

---

# Part 10 — retuning the three adaptation shifts

Part 9 closed with the observation that all four literal counters and both APMs were still using
adaptation constants borrowed from the residual model (5 and 6) and never tuned against this mixer.
They are now three separate globals — `CTR_SHIFT`, `APM1_SHIFT`, `APM2_SHIFT` — swept one at a time.
This is **the largest single gain since the literal model was introduced**, and it changed no
structure: three integers.

## What changed

Only constants. Each is bound to a local at the top of both coder functions (`shc`, `sA1`, `sA2`) so
that a module-global lookup does not land in the per-bit loop. A shift of `s` means the counter moves
`1/2^s` of the way to the target on each update, so *lower* means faster adaptation.

## Measured, one at a time, from the inherited 5/6/6

Baseline 32 418 / 46 368; negative percentages are losses.

Counter shift, with both APMs at 5/5:

| `CTR_SHIFT` | table.csv | text.bin |
|---|---|---|
| 0 | 32 409 (+0.03 %) | 51 551 (−11.18 %) |
| 1 | **27 757 (+14.38 %)** | 44 905 (+3.16 %) |
| 2 | 28 289 (+12.74 %) | **44 686 (+3.63 %)** |
| 3 | 29 127 (+10.15 %) | 45 041 (+2.86 %) |
| 4 | 30 471 (+6.01 %) | 45 517 (+1.84 %) |
| 5 | 31 841 (+1.78 %) | 45 619 (+1.62 %) |
| 6 | 32 851 (−1.33 %) | 45 708 (+1.42 %) |
| 7 | 33 719 (−4.01 %) | 45 932 (+0.94 %) |

`APM1_SHIFT` (with `CTR_SHIFT` 2, `APM2_SHIFT` 5):

| shift | table.csv | text.bin |
|---|---|---|
| 3 | 28 490 | 45 134 |
| 4 | 28 239 | 44 679 |
| 5 | 28 289 | 44 686 |
| 6 | 28 345 | 44 879 |

`APM2_SHIFT` (with `CTR_SHIFT` 2, `APM1_SHIFT` 4):

| shift | table.csv | text.bin |
|---|---|---|
| 3 | 28 661 | 44 886 |
| 4 | 28 293 | **44 602** |
| 5 | **28 239** | 44 679 |
| 6 | 28 365 | 44 884 |

So all three were badly mis-set in the same direction: every one of them was adapting too slowly.
The counter optimum is at 1 and is properly **bracketed** — 0 collapses on text (−11.2 %, the model
stops tracking and latches onto the last bit), while 2 and above fall away monotonically on the CSV.
Both APMs want 4–5 rather than 6.

The two files do not agree on the exact values (CSV prefers counter 1 and APM2 5; text prefers
counter 2 and APM2 4), so the shipped triple was chosen on the corpus sum:

| `CTR/APM1/APM2` | table.csv | text.bin | sum |
|---|---|---|---|
| **1/5/4** | **27 597** | 44 812 | **72 409** |
| 1/4/4 | 27 763 | 44 832 | 72 595 |
| 1/4/5 | 27 729 | 44 906 | 72 635 |
| 1/5/5 | 27 757 | 44 905 | 72 662 |
| 2/4/4 | 28 293 | 44 602 | 72 895 |
| 2/4/5 | 28 239 | 44 679 | 72 918 |

## Results

| file | Part 8 | Part 10 | lzma |
|---|---|---|---|
| table.csv | 32 418 | **27 597** | 16 980 |
| text.bin | 46 368 (falls back) | 44 812 (still falls back) | 39 188 |
| **total** | 401 481 | **396 660** | 426 544 |

**CSV: 32 418 → 27 597 (−4 821, −14.9 %)**, i.e. 1.403 bits/byte against zlib's 2.181, 35.7 % under
zlib, and the gap to `lzma` goes 1.96× → **1.63×**. Cumulative from the pre-literal-model baseline:
39 949 → 27 597, −30.9 %.

**Text: 46 368 → 44 812 (−3.4 %)**, now 2.0 % behind zlib (2.22 vs 2.17 bits/byte) instead of 5.6 %,
but still above 43 920 + 24, so the container keeps falling back and the shipped text number stays
43 944.

**Total: 401 481 → 396 660**, i.e. 6.3 % under the best deflate pipeline and 7.0 % under `lzma`
(5.2 % and 5.9 % before).

**Held-out** (CSV second half, config from the first half): 16 426 → **14 077** against zlib 21 764 —
+35.3 % vs zlib, up from +24.5 %. The gain reproduces on unseen data.

## Caveats

* **Shift 1 is aggressive.** At rate 1/2 the counters behave nearly like two-state predictors. It is
a genuine optimum on these files — bracketed by 0 (catastrophic on text) and 2 (532 bytes worse on
the CSV) — but it is tuned on two files, and a wider corpus could move it. This is the kind of
constant that should be re-checked whenever the corpus grows.
* **The shifts are global constants, not header fields.** The codec already carries per-file N/K/L/M,
so making the shifts per-file is the honest generalisation and would recover the text-side optimum
too; it was not done because it changes the container format.
* **`lzbench` took 147 s against 168 s before.** That is not a speed claim: the shifts do not change
how many literals are coded, and the earlier run differs by host noise.
* Nothing else moved: `raster.bin`, `volume3d.bin` and `noise.bin` still select literal model 0 or 1,
so the shifts only touch the CSV path — which is why the entire corpus gain is the −4 821 bytes on
`table.csv`.

---

# Part 11 — retuning the mixer learning rate (`MIX_SHIFT`)

Part 10's own caveat was that its change invalidates older tuning: the four counter inputs now adapt
at shift 1 instead of 5, so they are far more volatile, and `MIX_SHIFT = 16` had been chosen in Part 6
against the shift-5 regime. Swept 12–22 against the current 27 597 / 44 812.

## Measured

| `MIX_SHIFT` | table.csv | text.bin |
|---|---|---|
| 12 | 33 737 (−22.3 %) | 52 992 (−18.3 %) |
| 13 | 32 498 (−17.8 %) | 52 226 (−16.5 %) |
| 14 | 30 880 (−11.9 %) | 50 406 (−12.5 %) |
| 15 | 28 923 (−4.8 %) | 47 575 (−6.2 %) |
| 16 (old) | 27 597 | 44 812 |
| **17 (new)** | **27 532 (+0.24 %)** | **43 485 (+2.96 %)** |
| 18 | 29 268 (−6.1 %) | 43 792 (−2.3 %) |
| 19 | 32 432 (−17.5 %) | 47 819 (−6.7 %) |
| 20 | 36 550 (−32.4 %) | 52 548 (−17.3 %) |
| 21 | 47 100 (−70.7 %) | 54 326 (−21.2 %) |
| 22 | 44 177 (−60.1 %) | 54 963 (−22.7 %) |

17 beats the old value on **both** files, which is the clean case this sweep was looking for: no
trade-off to arbitrate. 18 is still better than 16 on text but collapses on the CSV (−6.1 %), and 19
onward lose everywhere, so 17 is not an edge extrapolation — it is a peak with a sharp drop on both
sides. The ridge is narrow, though: one step in either direction costs 0.2–6 %.

So Part 10's reasoning was right in direction and wrong in size: the more volatile inputs did want
slower weights, but only by one step, not five.

## Results

| file | Part 10 | Part 11 | zlib | lzma |
|---|---|---|---|---|
| table.csv | 27 597 | **27 532** | 42 894 | 16 980 |
| text.bin | 44 812 (fell back) | **43 485** | 43 920 | 39 188 |
| **total** | 396 660 | **396 136** | 541 605 | 426 544 |

**table.csv 27 532** (−65): 1.400 bits/byte, 35.8 % under zlib, 1.62× `lzma`.

**text.bin 43 485 — it stops falling back.** This is the first time the engine ships text on merit:
43 485 against zlib's 43 920, −1.0 % (2.151 vs 2.172 bits/byte), where Parts 4–10 were 500–2 500 bytes
behind zlib and the container had to fall back. It is still 11 % behind `lzma`.

**Total 396 136**, 6.4 % under the best deflate pipeline and 7.1 % under `lzma` (6.3 % / 7.0 % before).

## The honest caveat on text

Held-out, second half of each file with the config chosen on the first half:

| file | zlib | this engine | vs zlib |
|---|---|---|---|
| table.csv | 21 764 | 13 965 | **+35.8 %** |
| text.bin | 21 793 | 22 573 | **−3.6 %** |

The CSV result reproduces and improves. Text does **not**: on the unseen half the engine is 780 bytes
*behind* zlib, even though it is 435 bytes ahead on the whole file. So text's −1.0 % is a full-file
result that does not survive the half-split — the same status Part 3 gave the volume file. It is a
parity result, and the report should not sell it as more than that.

## Caveats

* `MIX_SHIFT` is a single global constant, and the sweep shows a narrow ridge — a peak at 17 with
  0.2–6 % lost one step either way. That sensitivity means it should be re-checked if the counter
  shifts or APM structure change again; it is the third constant in this model to move once the
  regime under it changed.
* Like the other constants, it is not a per-file header field. Everything tuned since Part 6 is
  corpus-global and would be better as a per-file choice stored with `N/K/L/M`.
* `lzbench` took 141 s, within noise of Part 10's 147 s; no speed claim either way.

---

# Part 12 — the tuned constants on data they were not tuned on

Parts 10 and 11 chose `CTR_SHIFT = 1`, `APM1_SHIFT = 5`, `APM2_SHIFT = 4` and `MIX_SHIFT = 17` from
sweeps on two files, and both sweeps had narrow optima. Four constants fitted on two samples is a
shortness of evidence, so they are now checked against two samples deliberately outside the
benchmark corpus.

## The samples

| sample | size | zlib | lzma | what it is |
|---|---|---|---|---|
| `text2.bin` | 161 752 | 40 008 | 35 852 | the **tail** of the same stdlib walk that produced `text.bin` (22 files, no overlap) |
| `csv2.csv` | 161 087 | 41 883 | 35 180 | a synthetic log table: six fields, mostly numeric, variable row length, seed 20261206 |

Both are built by `holdout_check.py` and land in `holdout/` (git-ignored), so the published corpus
and `results/*.txt` are untouched — verified by checksum before and after.

## Protocol

Per file: the same configuration search `lzbench` does (best predictor geometry, then the smaller of
the two literal-model-2 combos), then one constant at a time around the shipped 1/5/4/17.

## `text2.bin` (z `32×5055`, combo 3/2/2/3)

Shipped constants give **39 907**, 0.25 % under zlib.

| swept | values | shipped wins? |
|---|---|---|
| `CTR_SHIFT` | 0: 43 055, **1: 39 907**, 2: 40 490, 3: 41 615 | yes, exactly |
| `MIX_SHIFT` | 15: 44 144, 16: 41 280, **17: 39 907**, 18: 40 100, 19: 43 431 | yes, exactly |
| `APM1_SHIFT` | 4: 40 038, **5: 39 907**, 6: 39 945 | yes, exactly |
| `APM2_SHIFT` | 3: 40 180, **4: 39 907**, 5: 39 958 | yes, exactly |

## `csv2.csv` (z `32×5034`, combo 3/2/2/6)

Shipped constants give **38 420**, 8.27 % under zlib.

| swept | values | shipped wins? |
|---|---|---|
| `CTR_SHIFT` | 0: 41 528, **1: 38 420**, 2: 38 528, 3: 39 226 | yes, exactly |
| `MIX_SHIFT` | 15: 40 210, 16: 38 896, **17: 38 420**, 18: 38 821, 19: 41 998 | yes, exactly |
| `APM1_SHIFT` | 4: 38 476, **5: 38 420**, 6: 38 456 | yes, exactly |
| `APM2_SHIFT` | 3: 38 847, 4: 38 420, 5: **38 413** | no — 5 is 7 bytes better |

So **7 of 8 checks reproduce exactly**, on data the constants never saw.

## The one miss, checked properly

`APM2_SHIFT` is the only disagreement, and it is 7 bytes on a 161 KB file (0.02 %). Rather than
argue from a sweep made at different settings, the two values were compared at the shipped
1/5/4/17 on all four files:

| file | `APM2_SHIFT` 4 | `APM2_SHIFT` 5 |
|---|---|---|
| table.csv | **27 532** | 27 693 (+161) |
| text.bin | **43 485** | 43 549 (+64) |
| text2.bin | **39 907** | 39 958 (+51) |
| csv2.csv | 38 420 | **38 413** (−7) |

4 wins on three of four files and loses by 7 bytes on the fourth, so it stays. (Part 10's sweep had
suggested 5 for the CSV, but that was at `CTR_SHIFT = 2`; at the shipped counter shift the sign
flips. This is the kind of interaction that makes single-constant sweeps approximate.)

## What the independence check actually shows

1. **The two headline constants are real.** `CTR_SHIFT = 1` and `MIX_SHIFT = 17` are exactly optimal
   on both new samples, and the new samples show the same narrow ridges: `MIX_SHIFT` 16 costs 3.4 %
   on text2 and 1.2 % on csv2, 18 costs 0.5 % and 1.0 %; `CTR_SHIFT` 0 collapses (43 055 / 41 528).
   A value that only worked because of two specific files would not survive that.
2. **The model itself generalises past the corpus.** Literal model 2 beats zlib on both new files
   (+0.25 % on text2, +8.27 % on csv2), so it is not fitted to `table.csv` and `text.bin` either.
   But text2's margin is 101 bytes on 161 752 — parity, like everything text-side in this report.
3. **What it does not show.** `csv2.csv` is synthetic (my generator), so it is an independent
   *shape*, not an independent real-world source; `text2.bin` is real text but from the same family
   (Python source) as `text.bin`. Four files of two families is better than two files of two
   families, and it is still not a corpus. Constants this narrow should be re-checked again before
   they are treated as settled.

Reproduce with `python3 holdout_check.py` (about 2–3 minutes); it writes only to `holdout/`.

---

# Part 13 — the adaptation constants move into the container

Parts 10–12 ended in an awkward place: four constants, two files tuned on, two files checked, narrow
optima, and the files disagreeing (text wanted `CTR_SHIFT` 2, the CSVs wanted 1; csv2 wanted
`APM2_SHIFT` 5, the rest 4). A single global triple has to compromise all of that. The container
already stores N/K/L/M per file, so the constants now travel the same way.

## Format change

The fixed header (`<4sBBhhhIII`, 24 bytes) is full: mode 4 already uses all three shorts for order,
slot bits and `lit_mode*16 + min_match`. Rather than grow the header for every mode, a **2-byte
control block follows the header** — after the axis-`adapt` choices bytes — and only when
`lit_mode == 2`. Modes 0–3 and mode-4 blobs with literal model 0/1 are byte-for-byte what they were.

```
b0 = ctr_shift | (apm1_shift << 4)
b1 = apm2_shift | ((mix_shift - 8) << 4)      # mix is biased by 8 to fit four bits
```

`pack_shifts` / `unpack_shifts` validate the ranges (each field 0–15, mix 8–23), and the cost is
2 bytes on files that select literal model 2.

Part 14 then made this self-versioning: the presence of the block is flagged in the spare bits of
the header's `packed` field, so a `lit_mode == 2` blob written before this part fails with a clear
message instead of being decoded with whatever its first two bytes happen to mean.

## The search

```python
LZ_SHIFTS = ((1, 5, 4, 17), (2, 4, 4, 17), (1, 4, 5, 17))
```

Tried inside the existing combo loop whenever `lit_mode == 2`, smallest container wins, winner
written to the header — the same shape as `LZ_COMBOS`, and `lzbench` now prints the chosen set.

## Results

| file | Part 12 | Part 13 | pick N/K/L/M | shifts | vs defl |
|---|---|---|---|---|---|
| text.bin | 43 485 | 43 487 | 3/4/2/3 | 1/5/4/17 | 1.0 % |
| table.csv | 27 532 | 27 534 | 3/4/2/6 | 1/5/4/17 | 35.8 % |
| raster.bin | 114 511 | **113 643** | 3/4/2/3 | **1/4/5/17** | **9.6 %** |
| volume3d.bin | 10 513 | 10 513 | 8/16/0/3 | — | 1.3 % |
| noise.bin | 200 095 | 200 095 | 3/4/1/3 | — | 0.0 % |
| **total** | 396 136 | **395 272** | | | **6.6 %** |

Two things happened, and the second is the interesting one.

1. **Text and the CSV pay 2 bytes** for the control block and keep exactly the constants they had.
   The search does no harm, and costs almost nothing in size.
2. **`raster.bin` gains 868 bytes and switches model.** With a fixed 1/5/4/17, literal model 2 never
   won on the raster and the file always shipped model 0; with the shift search it selects
   **model 2 at 1/4/5/17** and drops 114 511 → 113 643. So the constants were never only a
   text/CSV knob — the wrong ones were actively hiding model 2 from a whole file family.

Net **−864 bytes** on the corpus: 6.6 % under the best deflate pipeline and 7.3 % under `lzma`
(6.4 % / 7.1 % before). The raster held-out check also improves: 57 042 against zlib's 90 582 on the
second half (+37.0 %), with the same 1/4/5/17 pick on data the choice was not made on.

## Cost

`lzbench` went 147 s → **298 s** (2.0×). The shift set triples the literal-model-2 encodes, and those
are 2 of the 6 combos, so about 1.7× is structural; the rest is noise between hosts.

## What this buys, and what it does not

* The requirement on the constants changed from "must be right for the whole corpus" to "the
  candidate set must contain something reasonable per file". That is a much weaker requirement, and
  it is why this is the right place for them: on the two holdout files the search picked 1/5/4/17 for
  `text2.bin` (39 909) and **1/4/5/17 for `csv2.csv`** (38 366, against 38 422 with the fixed set).
* It is **not** a search over the space: 16×16×16×16 combinations exist and three are tried. A
  coordinate descent from each candidate would find more, at proportional cost. The narrow optima in
  Parts 10–12 suggest the headroom is small but real.
* The 2× encode cost is the price. A production encoder would cut the set to the one or two sets that
  ever win, which on this corpus is exactly two.
* The constants are now data, not code: `DEFAULT_SHIFTS` remains only as the fallback for callers that
  do not search.

---

# Part 14 — review of the per-file shift change

Re-read as if for the first time, the change had three things worth fixing: a redundant parameter, a
duplicated branch, and a silent wrong answer for old blobs.

## Simplified

1. **`lit_search` is gone.** It overlapped `shifts` (`shifts=None` already meant "search
   `LZ_SHIFTS`"), so there were two ways to say the same thing and one caller for the flag. Now
   `shifts` is the only knob.
2. **One loop instead of two branches.** The combo loop had a `lit_mode == 2` arm with an inner shift
   loop and a near-identical arm without it. Now:

   ```python
   for sh in (shift_tries if lm == 2 else (DEFAULT_SHIFTS,)):
       prefix = pack_shifts(sh) if lm == 2 else b""
       blob = head + choices + prefix + encode_lz(..., sh)
   ```

   one comparison, one blob construction, one size test.
3. **`SHIFT_MAX` removed** in favour of explicit `< 16` bounds, and the byte layout lives in one
   comment at the constants instead of being split between a constant, a comment and two functions.

## The hole that mattered

A `lit_mode == 2` blob written before Part 13 has no control block. Decompression read its first two
range-coder bytes as the shift set — which *always* unpacks to a plausible tuple — so the decoder
either produced garbage or died deeper in with `corrupt match reference`, a message that blames the
data rather than the version.

The header's `packed` field holds `lit_mode*16 + min_match`, at most 47, so **bit 7 was free**. Blobs
now set `0x80` there when a shift block follows, and the decoder requires it:

```
ValueError: literal model 2 without a shift block: this blob predates
per-file shifts and cannot be decoded - recompress it
```

No new mode number, no extra bytes, and every other container is untouched. Verified by taking a real
blob, clearing the flag and confirming the specific error, and there is now a test for it:
`test_literal_model_2_needs_its_shift_block` (13 → 14 tests).

## Does volume3d want model 2?

Yes — by 6.5 % — but not through a shift set outside the three candidates.

| N/K/L/M | shifts | bytes | vs shipped |
|---|---|---|---|
| 8/16, lit 0 (**shipped**) | — | 10 513 | — |
| 8/16, lit 2 / min match 6 | 1/4/5/17 (candidate) | **9 825** | **−688** |
| 8/16, lit 2 / min match 6 | 1/5/4/17 (candidate) | 9 832 | −681 |
| 8/16, lit 2 / min match 6 | 2/4/4/17 (candidate) | 9 833 | −680 |
| 8/16, lit 2 / min match 6 | 1/4/4/16 (**outside**) | 9 916 | −597 |
| 8/16, lit 2 / min match 6 | 0/4/4/17 (**outside**) | 10 051 | −462 |
| 8/16, lit 2 / min match 3 | best of the same five | 9 951 | −562 |

Two separate answers:

1. **The candidate shift set is adequate here.** Both sets tried outside it are worse than all three
   inside it, so nothing is being missed on the shift axis.
2. **The real blocker is the combo set.** `LZ_COMBOS` pairs order 8 only with literal model 0, so the
   bench never forms (order 8, 16 slots, literal model 2) and cannot find a combination it never
   tries. The shift machinery was fine; the `(N, K, L, M)` grid has a hole.

The fix is two entries, `(8, 4, 2, 3)` and `(8, 4, 2, 6)`, worth −688 bytes on `volume3d.bin`. It is
not done in this part because it changes the benchmark's candidate set and deserves its own
measurement: it also costs 4 more encodes per file, so `lzbench` would go from 298 s to roughly
360 s.

## State after the review

Sizes were unchanged by the review — `table.csv` 27 534, `text.bin` 43 487, `raster.bin` 113 643, total 395 272 —
because the review moved a flag into spare bits and deleted a parameter, not the format's bytes. So
`results/*.txt` was not regenerated and still matched the shipped code. `tests.py` 14/14; `selfcheck`
unchanged. Part 16 then widened the combo grid, which does move these numbers; its table is current.

---

# Part 15 — throughput against zlib

Everything above measures size. This measures speed on the same five files, with `speed.py` (best of
three runs, MB/s = 10^6 bytes/s, one 2-vCPU Xeon host, CPython 3.12). "engine" is the shipped
pipeline including its per-file configuration search; zlib is level 9, the level every size number in
this report uses.

| file | bytes | zlib9 | engine | zlib enc | engine enc | zlib dec | engine dec | enc | dec |
|---|---|---|---|---|---|---|---|---|---|
| text.bin | 161 752 | 43 920 | 43 487 | 9.8 | 0.06 | 358.6 | 0.07 | 154× | 5 317× |
| table.csv | 157 372 | 42 894 | 27 534 | 7.8 | 0.05 | 542.6 | 0.06 | 152× | 8 630× |
| raster.bin | 262 144 | 180 503 | 113 643 | 26.0 | 0.03 | 246.6 | 0.04 | 797× | 6 453× |
| volume3d.bin | 262 144 | 74 217 | 10 513 | 60.6 | 1.12 | 396.7 | 1.49 | 54× | 267× |
| noise.bin | 200 000 | 200 071 | 200 095 | 67.6 | 0.00 † | 3 500.1 | 3 058 † | — | 1× |

† `noise.bin` ships **deflate**, so its decode *is* zlib. Its encode column is the search running to
conclusion: **40.7 s spent on those 200 000 bytes to discover that nothing beats deflate**, against zlib's fraction
of a second for the same answer. (That figure is one raw-axis call; the benchmark searches two
geometries per file and pays 121 s — see Part 23.)

Over the four files the engine actually encodes (843 412 B): **0.058 MB/s to compress and 0.072 MB/s
to decompress**, against zlib's 16.5 and 342 — **284× slower to encode, 4 729× slower to decode**.

## Where the time goes

* The literal path does ~40 adaptive-model updates plus two APM interpolations **per bit**, i.e. eight
  times that per byte, in pure Python. At a plausible 2–3 µs per coded bit that lands exactly where
  the table does, 30–110 KB/s across the literal-heavy files.
* **Decode is not faster than encode per byte** on literal-heavy files: there is nothing to skip, so
  the same work happens on both sides. It only drops when matches dominate — `volume3d` decodes 267×
  slower than zlib instead of ~6 000×.
* **The search multiplies encode.** Six `(N, K, L, M)` candidates, up to three shift sets for the
  literal-model-2 ones, two passes — and it is paid on every file, including the one that ships
  deflate anyway.

## What this number is and is not

It is **not** an algorithmic verdict. Context-mixing coders of this class (lpaq, cmix) are also
100–1 000× slower than deflate, in C; the ratio here is dominated by the language, not by the model.
What the table says is that a pure-Python research prototype is not a drop-in replacement for `zip`
on speed, and that the honest comparison is size-per-byte against a fixed time budget.

If speed ever mattered, in cost order:

1. **Stop searching.** Fixing the configuration instead of sweeping it removes most of the encode
   time; what it costs in size has never been isolated in this report, and should be measured before
   anyone decides.
2. **Short-circuit incompressible input.** A cheap entropy probe would skip the 40.7 s spent on
   `noise.bin` before falling back — 121 s for the two geometries the benchmark actually searches.
3. **Port the two coder functions.** They are straight-line integer loops with no Python-only
   behaviour, so a native or Cython build is a constant-factor 50–100× and would put this in
   single-digit MB/s territory.

The numbers in this part were measured on the six-combo grid; Part 16 re-measures them after the two
order-8 entries were added.

---

# Part 16 — order 8 joins literal model 2

Part 14 found the hole: `LZ_COMBOS` paired order 8 only with literal model 0, so the bench could never
form the combination `volume3d` wanted. Two entries close it — `(8, 4, 2, 3)` and `(8, 4, 2, 6)` — and
the probe's prediction held exactly.

| file | Part 13 | now | Δ | pick |
|---|---|---|---|---|
| text.bin | 43 487 | 43 487 | — | 3/4/2/3, shifts 1/5/4/17 |
| table.csv | 27 534 | **23 433** | **−4 101 (−14.9 %)** | 8/16/2/6, shifts 1/5/4/17 |
| raster.bin | 113 643 | 113 643 | — | 3/4/2/3, shifts 1/4/5/17 |
| volume3d.bin | 10 513 | **9 825** | **−688 (−6.5 %)** | 8/16/2/6, shifts 1/4/5/17 |
| noise.bin | 200 095 | 200 095 | — | deflate fallback |
| **total** | **395 272** | **390 483** | **−4 789 (−1.2 %)** | |

**7.8 %** under the best deflate pipeline and **8.5 %** under `lzma`, up from 6.6 % / 7.3 %.

## The CSV was the bigger prize

The change was made for `volume3d`'s 688 bytes and found **4 101** on the CSV — six times as much.
`table.csv` had been shipping order-3 literals not because order 3 was best but because nothing in the
grid paired order 8 with model 2. Its rows carry a 32-byte z-stride, so an 8-deep hash context is
exactly the depth that pays; the bench simply never offered it.

That is the standing cost of searching a hand-written candidate list: the list is an assumption, and an
unmeasured assumption looks identical to a measured result.

**Part 17 checks whether this gain holds out. Headline: it reproduces on `table.csv`'s own second half,
but it does not transfer to a differently shaped CSV, where forcing it costs 2.6 KB.**

## What it costs in time

| | Part 13 grid | now |
|---|---|---|
| combos | 6 | 8 |
| encodes per pass | 10 (4 plain + 2 lit-2 × 3 shifts) | 16 (4 plain + 4 lit-2 × 3 shifts) |
| `lzbench` total | 298.3 s | **672.1 s (+373.8 s, +125 %)** |

Both new entries are literal-model-2 combos, so each one costs *three* encodes per pass (one per shift
candidate): 6 extra encodes on top of 10, ×2 passes, on every file, at roughly 6 s an encode here.

A good trade for 4 789 bytes; a bad one for throughput, and it pushes against everything Part 15
measured. If the search ever needs to be fast, the answer is not fewer shift candidates but not
searching per file at all.

## Speed re-measured

MB/s = 10⁶ B/s, best of three, same host. Two significant figures, ±20 % run-to-run noise.

| file | engine enc | engine dec | vs zlib enc | vs zlib dec |
|---|---|---|---|---|
| text.bin | 0.10 | 0.11 | 131× | 3 595× |
| table.csv | 0.03 | 0.02 | 208× | **24 533×** |
| raster.bin | 0.04 | 0.04 | 770× | 7 003× |
| volume3d.bin | 0.63 | 0.73 | 99× | 561× |

Over the four files the engine encodes: ~0.06 MB/s compressing and ~0.05 MB/s decompressing, against
zlib's ~16 and ~350 — about **260× and 6 800× slower** (Part 15 had 284× and 4 729×).

Two things moved, and only one is explained by the bigger search:

* **Encoding.** 60 % more encodes means more time, and 260× vs 284× is within the noise of these
  measurements, so: the same, slightly worse.
* **Decoding `table.csv` collapsed: 0.06 → 0.02 MB/s, 8 630× → 24 533× slower than zlib.** The file is
  15 % smaller and three times slower to decode, because it now runs order-8 contexts across 16 slots
  on every literal bit. `volume3d` went the *other* way (267× → 561×) because fewer bytes and longer
  matches mean less model work.

Size and decode speed are different axes, and this change traded one for the other on text-like data.
Stated as one line: **−4 789 bytes for +125 % bench time and a 3× slower decode on the file that gained
most.**

## A bug this exposed

Part 14 put the shift-block flag in bit 7 of `packed`, and the bench's row printer derived
`lit = packed // 16`, `mm = packed % 16` from the raw field. Every literal-model-2 row therefore printed
`/10/3` instead of `/2/3`, and the first run of this part showed exactly that. The decoder had always
masked the flag; only the printer forgot.

It stayed hidden because Part 14 deliberately did not regenerate `results/`, so the artifact on disk
remained byte-identical and was never read back through the new code. That is a decent argument for
regenerating the artifact as part of the change that alters its format rather than after it. Fixed with
`packed & 0x7F`; the tables above come from the corrected run.

## State

* Corpus: **390 483** bytes, 7.8 % under the best deflate pipeline, 8.5 % under `lzma`.
  `results/lz_results.txt` is the output of this run.
* Tests 14/14 — they iterate `LZ_COMBOS`, so the order-8 literal-model-2 pairings are now covered by the
  round-trip suite as well.
* Bench 672.1 s; throughput table above.

---

# Part 17 — does the order-8 win hold out?

The earlier CSV claims were checked against samples outside the corpus (`holdout/csv2.csv`, a generated
log table with a different shape, and second halves of the corpus files). The same treatment for the new
combos, using the full per-file selection (top-1 predictor geometry + raw bytes, all combos, all shift
candidates) rather than a fixed configuration:

| sample | 6-combo grid | 8-combo grid | Δ | winning config |
|---|---|---|---|---|
| `table.csv` (corpus) | 27 534 | **23 433** | −4 101 (−14.9 %) | 8/16/2/6, 1/5/4/17 |
| `table.csv` second half | 13 967 | **11 944** | **−2 023 (−14.5 %)** | 8/16/2/6, 1/5/4/17 |
| `holdout/csv2.csv` | 38 366 | 38 366 | **0** | 3/4/2/6, 1/4/5/17 |
| `text.bin` (corpus) | 43 487 | 43 487 | 0 | 3/4/2/3, 1/5/4/17 |
| `text.bin` second half | 22 575 | 22 575 | 0 | 3/4/2/3, 1/5/4/17 |
| `holdout/text2.bin` | 39 909 | 39 909 | 0 | 3/4/2/3, 1/5/4/17 |

So: **it reproduces inside `table.csv` and does not transfer outside it.** The second half picks the same
`8/16/2/6` / `1/5/4/17` configuration and gains almost exactly the full file's proportional share, which
means it is exploiting row structure the whole file shares, not memorising the first half. On the
holdout table the search rejects it outright and keeps order 3 — and this is not a near miss, because
forcing the new combos on `csv2.csv` is clearly worse:

| config on `holdout/csv2.csv` | bytes | vs best |
|---|---|---|
| 3/4/2/6 (winner) | 38 366 | — |
| 8/16/2/6 | 41 024 | **+2 658 (+6.9 %)** |
| 8/16/2/3 | 44 200 | **+5 834 (+15.2 %)** |

## What the two CSVs are, and why they differ

`table.csv` has 32-byte rows of five fixed-width symmetric fields, so an 8-byte hash context lands on the
same field position of previous rows. `csv2.csv` has ~40-byte rows of variable-width numbers with a
strictly incrementing timestamp: eight bytes of context spans several rows without lining up, and 16
slots split the counts across contexts that do not recur. Four slots over a 3-byte context already
capture what structure there is. That is a hypothesis from the two files, not something this report
measured directly.

The absolute holdout levels have not moved at all, which is the point: `csv2.csv` reaches 38 366 —
**+8.4 % against zlib** (41 883) and 9.1 % *worse* than `lzma` (35 180); `text2.bin` reaches 39 909 —
**+0.2 % against zlib** (40 008), 11.3 % worse than `lzma` (35 852). The engine's 45 % CSV advantage was
always a `table.csv`-shaped advantage, and Part 16's framing — "the CSV was the bigger prize" — should
have said so. Corrected here.

## Re-checking the earlier claims at the same time

The narrow slips survive: the `table.csv` second half with the old grid gives 13 967 (the report's
decision log says 13 965, a 2-byte difference because that number reused the full file's configuration
instead of re-searching the half), now **+45.1 % against zlib** instead of +35.8 %; the `text.bin` second
half is 22 575, −3.6 % against zlib, unchanged.

## Caveats worth stating

* One holdout table, from one fixed seed. The result is "does not transfer to this differently shaped
  CSV", not "never transfers to tabular data".
* The corpus total (−4 789) is real, but 4 101 of it is one file and 688 the other; only the
  `volume3d` share has a second data set behind it (Part 14's probe), and it has no *held-out* check at
  all — the volume corpus is synthetic with one geometry.
* The probe written for this part had a bug worth recording: it cached results keyed on `id(data)`, and
  Python reused the freed id of the first slice for the second one, so `text.bin`'s raw-axis rows were
the table's numbers. The round-trip assertion inside the probe caught it (`rt=FAIL`); the affected axis
  was remeasured from scratch (22 576, unchanged) and no conclusion moved. A probe that only compared
  sizes would have passed with the wrong file's data.

---

# Part 18 — was adding the two combos right?

**Verdict: keep the candidates, change how they are validated and which grid is the default. Do not
scrap them.** Nothing was reverted while writing this part; the recommendation is a proposal.

## The case against, honestly

* **4 789 bytes**, 1.2 % of the corpus, of which 4 101 is one file and 688 another.
* **+373.8 s of bench time** (298.3 → 672.1 s, +125 %), i.e. ~78 ms of benchmark time per byte saved.
* **`table.csv` decode got 3× slower** — 0.06 → 0.02 MB/s, 8 630× → 24 533× slower than zlib — for a file
  14.9 % smaller. `volume3d` also decodes slower per byte (1.49 → 0.73 MB/s).
* **The holdout does not transfer**: on `holdout/csv2.csv` the new combos buy nothing and cost 2.6 KB if
  forced (Part 17).

## The case for

It is not a marginal tweak, and that is what changes the decision. Measured per file against the best
*cheap* configuration each file has:

| file | best plain/mixed config | its size | best order-8 **plain** | best order-8 **lit 2** |
|---|---|---|---|---|
| `table.csv` | 3/4/1/6 | 39 949 | 105 757 | **23 433** |
| `raster.bin` | 3/4/0/3 | 114 511 | 114 614 | 113 705 |
| `text.bin` | 3/4/1/3 | 45 221 | 82 901 | 47 901 |
| `volume3d.bin` | 8/16/0/3 | 10 513 | 10 513 | **9 825** |

On `table.csv` the order-8 **literal model 2** candidate is 41 % under the best cheap config and 14.9 %
under what shipped — the largest single structural win anywhere in the literal-model line. On `raster`
the same candidate gives 113 705, second only to the shipped 113 643, so the entries are competitive
elsewhere too, not junk.

## The obvious staging heuristic is dead

I expected the search waste to be prunable: *only try order-8 literal-model 2 where order 8 already wins
with a cheaper literal model*. The table above refutes it. On `table.csv` order-8 **plain** is the worst
candidate in the whole grid — 105 757, 165 % above nothing-in-particular — while the same order and slot
count with literal model 2 is the best: 23 433. The literal model is what makes 16 slots usable at all;
the cheap probe would have skipped the one win that matters.

That non-monotonicity is the real lesson: candidate costs do not order, so any rule of the form "explore
high-order only when low-order wins" is unsound here, and the 125 % is not waste to be trimmed by
cleverness. It is the price of a grid whose cells interact.

## Recommended policy

1. **Keep both entries in `LZ_COMBOS`.** Scrapping them buys back time that only the benchmark spends
   (a caller compresses once, it does not sweep) and gives up the biggest per-file finding in the model.
2. **Make the six-combo grid the default and the eight-combo grid an explicit size mode, and report both
   totals.** A codec that decodes 3× slower for 1.2 % must not do that silently in its headline number.
   The corpus line should read *395 272 (default) / 390 483 (size)*, not one figure that hides the choice.
3. **Gate every future candidate on five checks, in this order:** gain on its own corpus file; then the
   same gain on that file's **second half** (structure, not memorisation); then no harm on a
   **differently shaped sample of the same family** (transfer); then its **decode-time delta**; then its
   **bench-time delta**. Part 16 added on check 1 alone and shipped a 3× decode regression inside a size
   table; Part 17 had to walk back the "CSV win" framing because check 3 had never been run.
4. **Price the trade explicitly for the two files it affects**, since a 1 MB corpus makes every byte look
   cheap: per 100 MB of `table.csv`-shaped data this change is ~2.6 MB saved for ~3× decode time, which
   is a good trade for archival and a bad one for a hot read path.

## Residual risks this decision does not fix

* The `volume3d` 688 bytes still has **no held-out check**; the volume corpus is synthetic with one
  geometry, so "order 8 helps volumes" is currently one sample.
* Decode speed is now a first-class result that no part of the benchmark measures automatically. `speed.py`
  is manual and three files long; until it is part of `lzbench`, this trade can happen again unnoticed.

---

# Part 19 — two grids, both reported

Part 18's recommendation is now implemented: the six-candidate grid is the default, the eight-candidate
grid is a named size mode, and the bench, `results/` and the README report both totals.

## What changed

* `LZ_COMBOS` is back to six entries; `LZ_COMBOS_SIZE = LZ_COMBOS + ((8, 4, 2, 3), (8, 4, 2, 6))`.
  Nothing about the container changed, so no blob on disk needed rewriting — the grids differ only in
  what the encoder searches.
* The candidate loop moved out of `compress_lz` into `_lz_search`, which both `compress_lz` and the new
  `lz_best(data, axis, ..., grids=(...))` use. `lz_best` returns the best entry of *each* grid for one
  predictor geometry and encodes the **union** once, memoising by candidate, so reporting both grids
  costs one grid's worth of encodes rather than two.
* `lzbench --grid {both,default,size}`; `both` is the default. It prints a row per file per grid, a
  `TOTAL` line for each, and then the size-mode delta.
* `test_size_grid_is_opt_in` pins the policy: the default grid is a prefix of the size grid, order-8
  literal-model-2 is absent from the default and never appears in a default encode, and `lz_best` agrees
  with `compress_lz` size-for-size on both grids. 15 tests.

## Results

| grid | total | vs deflate | vs lzma |
|---|---|---|---|
| default (6 candidates) | **395 272** | 6.6 % | 7.3 % |
| size (8 candidates) | **390 483** | 7.8 % | 8.5 % |

Both reproduce their previous values exactly — the default is Part 13's 395 272, size mode is Part 16's
390 483 — which is the check that this refactor changed policy and presentation, not compression.
`results/lz_results.txt` is this run, 28 lines, both totals.

## Cost of reporting both

804.2 s for both grids, against 672.1 s for size-only in Part 16. The encoded work is identical
(16 candidate encodes per axis either way, shared through the cache), so the extra 133 s is the second
decompression per file — both modes verify round-trip — plus host variance on a shared VM. It is not a
second grid's worth of encoding.

## The trade, in one file

`table.csv` is where the two grids disagree, so it is where the numbers matter:

| | default | size mode |
|---|---|---|
| size | 27 534 | **23 433** (−14.9 %) |
| encode | 0.05 MB/s | 0.03 MB/s |
| decode | 0.06 MB/s | **0.02 MB/s (3× slower)** |

On the other four files both grids pick the same configuration and produce identical bytes, so the
choice costs nothing anywhere else.

## Still not fixed

* `volume3d`'s 688 bytes has no held-out check; one synthetic geometry is still one sample.
* Decode time is documented, not enforced: `speed.py` measures the default grid only and is still run by
  hand. Making `lzbench` time its own decode, per grid, is the change that stops this trade from
  recurring silently — it is the next thing this project should do, not another candidate. **Done in
  Part 20.**

---

# Part 20 — the bench times its own decode

Part 19's open item: `lzbench` now measures decode speed for every file and every grid, in the same row
as the size, so a small size win that costs decode time cannot pass unnoticed again.

## How it measures

* `_decode_mbps(blob, nbytes, repeat=3)` — fastest of three decodes, MB/s on the original byte count.
* It times **the container that actually ships**: the engine blob when that beat deflate, otherwise the
  plain-deflate container. So `noise.bin` reports zlib-like decode speed, which is the truth about that
  entry rather than a number for a blob nobody uses.
* When both grids choose the **same bytes**, the measurement is reused instead of repeated. The first
  version re-timed them and printed 0.04 vs 0.03 MB/s for `raster.bin` — where both grids emit an
  identical container — presenting pure timing noise as a finding. Sharing the measurement makes the
  number identical by construction and stops the totals double-counting work.
* Output: a `dec MB/s` column beside `rolz`, overall decode MB/s in each `TOTAL`, and a closing block
  with the bytes saved, the decode cost **on only the files that change**, and one line per such file.

## What it shows, in this run (717.2 s)

| | size | decode |
|---|---|---|
| `table.csv` default | 27 534 | 0.06 MB/s |
| `table.csv` size mode | **23 433 (−4 101, −14.9 %)** | **0.04 MB/s (1.74× slower)** |
| `volume3d.bin` default | 10 513 | 1.08 MB/s |
| `volume3d.bin` size mode | **9 825 (−688, −6.5 %)** | **0.50 MB/s (2.15× slower)** |

`text.bin`, `raster.bin` and `noise.bin` pick identical containers in both grids, so they report
identical numbers. Corpus totals: 395 272 at 0.09 MB/s against 390 483 at 0.07 — but that aggregate is
diluted, because only two of five files change. On the two that do, decode time rises **78 %**, and the
summary line says exactly that before quoting the corpus-wide 17 %.

## Two things this corrects

1. **`volume3d`'s 688 bytes is not cheap.** Part 16 described that gain as coming from a cheaper match
   path; measured, it doubles decode time. It is the same trade as the CSV, just smaller in both
   directions — and until now only the size half of it was in the table.
2. **The `table.csv` ratio is a range, not a constant.** This bench run says 1.74×; `speed.py` measured
   3.1× on the same containers earlier. Both are single measurements on a shared VM where decode
   throughput moves 25–35 % run to run (`volume3d` default read 1.33 MB/s in one run and 1.08 in the
   next). The honest citation is "1.7–3× slower decode", which is what the README now says. The bench
   makes the variability visible instead of hiding it inside one prose number.

## An incident worth recording

The first full run of this change produced a log full of NUL bytes. I launched a second run while the
first still had the same output file open, so two processes wrote to one file at different offsets. I
killed the stray by PID, deleted the log and re-ran alone; the artifact in `results/` is from that
single clean run.

It is the same failure mode as Part 17's `id()` bug: a harness that reuses one fixed output path has no
protection against being started twice. The runner script now clears the log and its sentinel before it
starts, which closes the hole for this harness — but the general lesson is that a benchmark whose output
is its only record needs to refuse to share that output.

---

# Part 21 — review of the decode-timing change

A fresh read of Part 20 straight after writing it. The feature is right; the code around it had
accreted. This part removes the duplication, not the measurement.

## Cut

1. **`_decode_mbps` is gone.** It returned `(MB/s, seconds, output)` where MB/s = bytes/seconds. There is
   now a shared `best_time(fn, repeat)` returning `(seconds, result)`, and MB/s is computed at the two
   places that print it. One less special-purpose helper, one less thing to keep consistent.
2. **The `timed` dict keyed by container bytes is gone.** There are exactly two grids, so a one-slot
   "same container as last time?" comparison does the job — and it does not hash a 250 KB blob to look
   itself up.
3. **`seen[name]` stored the same number twice** (`MB/s` and `seconds`); it is `(shipped, seconds)` now.
4. **`plain` is built lazily.** The deflate container was constructed for every file, re-compressing
   bytes that had just been compressed for the `zlib` column. It is now built from that blob, and only
   when a mode actually loses to deflate — one file in five.
5. **Two copies of "try this geometry, keep the smaller"** (top-ranked axes, then raw bytes) became one
   loop in a new `lz_best_file`, which also removed the duplicated post-raw comparison block.
   `speed.py` re-implemented the same selection and its own timing loop; it now calls both helpers
   (114 → 96 lines, no duplicated logic left in it).
6. **Nine header lines became five.** The stale one — "size mode … decodes table.csv ~3x slower
   (0.06 -> 0.02)" — no longer described anything the bench printed.

## Kept on purpose

* Best of three, and timing **the container that ships**: a fallback row reporting zlib speed is the
  truth about that row.
* Reusing a measurement when both grids emit the same bytes. Without it the bench reports two different
  decode speeds for one container.
* Both numbers in the summary: the cost on the files that change, and the diluted corpus-wide cost.
* `--grid {both,default,size}`.

## Effect

`lzbench` went 109 → 95 lines *while keeping* the decode column, and the module went 1 451 → 1 449 with
`best_time` and `lz_best_file` added as shared helpers. `speed.py` 114 → 96.

Re-run after the refactor: sizes are byte-identical — **395 272 default / 390 483 size** — which is the
check that this was a cleanup and not a change of behaviour.

| | size | decode |
|---|---|---|
| `table.csv` default → size | 27 534 → **23 433 (−14.9 %)** | 0.06 → **0.03 MB/s (1.81× slower)** |
| `volume3d.bin` default → size | 10 513 → **9 825 (−6.5 %)** | 1.28 → **0.47 MB/s (2.74× slower)** |

Corpus 0.08 → 0.07 MB/s; **+87 % decode time on the two files that change**, +21 % corpus-wide.
758.2 s for the run. `results/lz_results.txt` is this run; the numbers quoted in Part 20 are from the
pre-refactor run and are superseded by these.

## The ratio is genuinely a range

`volume3d` read 2.15× in Part 20 and 2.74× here; `table.csv` 1.74× then 1.81×. Same containers, same
code — a shared VM moving under a single-shot timing. That is why the README says "1.7–3×" rather than
quoting one run as if it were a constant.

`tests.py` 15/15 after the refactor.

---

# Part 22 — `speed.py` end to end after the refactor

The one path this session had never actually executed since it started using `best_time` and
`lz_best_file`. Run in full: `python3 speed.py`, 409 s, exit 0, output saved as `results/speed.txt`.

| file | `speed.py` engine | bench, default grid | | decode `speed.py` | decode bench |
|---|---|---|---|---|---|
| text.bin | 43 487 | 43 487 | match | 0.10 | 0.08 |
| table.csv | 27 534 | 27 534 | match | 0.06 | 0.06 |
| raster.bin | 113 643 | 113 643 | match | 0.04 | 0.04 |
| volume3d.bin | 10 513 | 10 513 | match | 1.47 | 1.28 |
| noise.bin | 200 095 | 200 095 | match | 2 345.11 | 2 708.74 |

Every size is byte-identical to the default grid in `results/lz_results.txt`, which is the check that
matters: `speed.py`'s rewritten `shipped()` picks the same configuration the bench does. Decode speeds
agree to within the usual run-to-run spread (text 0.10 vs 0.08; volume3d 1.47 vs 1.28; the deflate
row's 2 345 vs 2 709 MB/s is the same zlib call). Encode is 0.09 / 0.06 / 0.03 / 1.05 MB/s on the four
literal-heavy files — the same shape as every earlier run, and only `speed.py` reports it per file.

## Two README claims this run disproved

1. It said size mode decodes `table.csv` "0.06 → 0.02 under `speed.py`". `speed.py` measures the
   **default** grid now, so it cannot produce a size-mode number at all; that 0.02 came from the two
   turns when the size grid *was* the default. The README now says the ratio is a range and says why.
2. It said "roughly 300× slower to encode" next to a `speed.py` that prints 2 774×. Both are right about
   different sets: 280× is over the four files the engine actually encodes, 2 774× is the all-files total,
   which includes the 40 s the search burns on the random file before falling back. The README now gives
   the four-file figures and names the all-files ones with their cause.

`results/speed.txt` is committed alongside the other three artifacts so the numbers above can be checked
without re-running five minutes of Python.

---

# Part 23 — encode time in the same table

The search is the most expensive thing this project does, and until now it appeared only as one
wall-clock total at the end of a run. Each row now carries `enc s` beside the size and the decode speed.

## How it is measured, without paying twice

`_lz_search` times every candidate encode it actually performs and accumulates into an optional `spend`
dict keyed by `(order, slots, lit, mm)`; `lz_best` and `lz_best_file` pass it through. A grid's number
is then the sum over the candidates that grid contains — so the default grid's time is genuinely
*measured*, and the size grid's is measured too, from the same single encode of each shared candidate.
Nothing is extrapolated and nothing is encoded twice: the union pass already existed, this only reads a
clock inside it. Geometry ranking and the deflate proxy are per file rather than per grid, are excluded,
and the header says so.

## What it shows (768.5 s run)

| file | enc s default | enc s size | size Δ | dec default | dec size |
|---|---|---|---|---|---|
| text.bin | 33.9 | 74.6 | 43 487 → 43 487 | 0.07 | 0.07 |
| table.csv | 44.6 | 111.2 | 27 534 → **23 433** | 0.06 | 0.04 |
| raster.bin | 121.0 | 220.4 | 113 643 → 113 643 | 0.04 | 0.04 |
| volume3d.bin | 22.6 | 42.0 | 10 513 → **9 825** | 1.47 | 0.67 |
| noise.bin | 121.1 | 217.7 | 200 095 → 200 095 | 2899 | 2899 |
| **TOTAL** | **343** | **666** | 395 272 → **390 483** | 0.08 | 0.07 |

Sizes are unchanged from the pre-column run, which is the check that the instrumentation changed nothing.

## Three things this makes obvious

1. **Size mode costs +94 % encode for −1.2 % size.** The two order-8 candidates are not merely extra
   candidates, they are the slowest ones: they add 6 encodes to the 10 the default grid already runs
   (+60 %), and 94 % more wall time corpus-wide — +120 % on `text.bin`, +149 % on `table.csv`, +86 %
   on `volume3d`, +82 % on `raster.bin`, +80 % on `noise.bin`. Encoding count would predict 60 %,
   and it is off by half.
2. **The cost is concentrated on files that gain nothing.** `raster.bin` (121 s) and the random file
   (121 s) are 70 % of the default grid's encode time, and in size mode both are searched again for
   220 s and 218 s to produce byte-identical containers. Over half of the size grid's 666 s is spent
   on two files where its answer is "no change".
3. **Encode cost is a property of the data, not its size.** `volume3d.bin` is 262 KB and takes 22.6 s —
   ten times less than the 157 KB CSV — because matches dominate and literals (the expensive path) are
   skipped. Any future "make the search cheaper" work should start from that asymmetry, not from
   candidate count.

## A number this corrects

Part 15 has said since it was written that discovering nothing beats deflate on the random file costs
**40.7 s**. Measured in the bench, that file costs **121 s** of candidate encoding (218 s in size mode).
Both numbers are real: 40.7 s was one `compress_lz(..., AXIS_NONE)` call, while the benchmark also tries
the top-ranked geometry, which roughly triples the work on incompressible data. The Part 15 lines now
carry the correction, and this is a good argument for the column existing at all — a cost quoted from a
narrower measurement survived nine parts of review because nothing printed it next to the thing it
produced.

`tests.py` 15/15; `results/lz_results.txt` is this run.

---

# Part 24 — two gates that stop the search when the answer is already known

Part 23's column made the shape of the cost impossible to ignore: 438 s of the size grid's 666 s went
into re-searching two files whose answer was the identical container, and 121 + 218 s went into
searching 200 KB of random data that ends in the deflate fallback either way. Both are answerable
before the search starts.

## Gate A — the file is incompressible

```python
def incompressible(data):
    return len(data) >= 1 << 14 and len(zlib.compress(data, 1)) >= len(data)
```

If a 32 KiB-window LZ with Huffman coding removes not one byte, the ROLZ search has to find
redundancy that deflate could not, and then beat deflate by the 24 header bytes it costs. On the
corpus this fires on `noise.bin` and nothing else (zlib -1: 200 071 ≥ 200 000). It is in
`lz_best_file` (the search returns `None`, the bench ships the fallback) and in `compress_lz` (returns
the fallback container directly), so the shipped bytes are unchanged here — they were already the
fallback — and `speed.py` shows the effect plainly: 0.00 → 32.33 MB/s on that row, which is just
the zlib call it always ended up paying for.

## Gate B — the extra candidates lose the prefix

Matches only look backwards, so the first *k* bytes of a candidate's stream are exactly what encoding
that prefix produces. Before paying for the six order-8 candidates, encode 64 KiB of the same
residual with the current best container and with those candidates: if none of them beats it, skip
them for the whole file. A tie is a skip — they have to win the prefix to earn a full search.

The verdict is made once per file (a `gate` dict carries `armed`/`skip` across geometries) and only
when two grids are requested, so plain `compress_lz` and `--grid default` never pay for it.

### The probe's verdicts, against what the full search found

| file | 64 KiB prefix, extras vs base | probe | truth |
|---|---|---|---|
| text.bin | +10.0 % | skip | extras lose (43 487 either way) |
| table.csv | −9.0 % | keep | extras win 4 101 B |
| raster.bin | +0.01 % | skip | extras lose (113 643 either way) |
| volume3d.bin | −13.3 % | keep | extras win 688 B |

Four for four. The size mattered: at 32 KiB, `raster.bin` read −1.6 % (extras apparently winning),
which would have kept the search running and cost the 99 s the gate exists to save. The crossing is
between 32 and 64 KiB, so 64 is the smallest prefix that gets this file right.

## Results

| file | enc s default before → after | enc s size before → after | shipped |
|---|---|---|---|
| text.bin | 33.9 → 34.0 | 74.6 → **43.8** | 43 487 both grids |
| table.csv | 44.6 → 43.8 | 111.2 → 123.1 | 27 534 / **23 433** |
| raster.bin | 121.0 → 105.3 | 220.4 → **118.3** | 113 643 both grids |
| volume3d.bin | 22.6 → 21.5 | 42.0 → 41.5 | 10 513 / **9 825** |
| noise.bin | 121.1 → **0.0** | 217.7 → **0.0** | 200 095 both grids |
| **TOTAL** | 343 → **205** | 666 → **327** | 395 272 / 390 483 |

* **Bench: 768.5 s → 415.1 s (−46 %).** Candidate encoding 343/666 s → 205/327 s.
* **Every shipped container is byte-identical**, all ten rows, checked against the Part 23 artifact.
* `speed.py`: 409 s → 190 s, same 395 272 bytes, encode ratio 2 774× → 242× (all-files) because the
  waste it used to include is gone.
* `table.csv` is the one file that gets slower in size mode (111.2 → 123.1 s): it keeps its order-8
  candidates and now pays a ~12 s probe for the privilege. That is the honest price of a gate that
  must decide before it knows.
* Holdout unchanged, checked by running the old and new code on the same bytes: `csv2.csv` 38 366 and
  `text2.bin` 39 909 on both grids, identical before and after.

## Two things this got wrong first

1. **The gate was applied after the fact.** The first implementation computed both grids (which is
   where the extras are encoded) and then replaced the size entry when the probe said skip. The
   numbers moved 768.5 → 745.8 s and looked like a modest win; in fact the extras were still being
   encoded and thrown away, and the only real saving was gate A. The decision has to come *before*
   `_lz_search` is called for the second grid, which is where it now lives.
2. **The probe kept ties.** With a 2 % margin meaning "keep unless the extras lose clearly",
   `raster.bin`'s +0.01 % was a keep — the exact file the gate was written for. A margin in that
   direction protects the search from noise by never using it; a tie has to mean skip.

## What this could cost, and how to check it

The gates are heuristics that can only ever make the search *smaller*, so their failure mode is
silent: a file where zlib -1 finds nothing but ROLZ beats deflate, or one where order-8 wins overall
while losing the first 64 KiB. Neither occurs on the corpus or the two holdout files, but five files
is five files. The validation gate from Part 18 gains a step: **a candidate result must be reproduced
with the gates disabled** before it is believed, because with them on, "the search found nothing
better" and "the search was not run" print the same size.

## A caveat about the time column

`raster.bin`'s default-grid row cost 121.0 s in the Part 23 run, 171.0 s in the first gated run (same
code path, no gate involved), and 105.3 s here. That is ±40 % on identical work on this shared VM, so
per-file deltas of less than about 30 % in these tables mean nothing. The two structural savings do:
121 + 218 s on the random file becoming 0, and 99 s of order-8 search on `raster.bin` becoming a
13 s probe. The totals are quoted as measured, twice, on the same host.

`tests.py` 18/18, `selfcheck` clean, `results/lz_results.txt` and `results/speed.txt` are this pair of
runs (see Part 25 for the re-run after the gate review). The three new tests are behavioural, like the rest: an incompressible buffer must return the
deflate container with `encode_lz` patched to fail if a search starts, a compressible one must still
search, and a single-grid `lz_best_file` must never call `_probe_extra` (the same mock is asserted to
fire exactly once when two grids are asked, so the test cannot pass by never being able to observe
the probe at all). Disabling gate A at runtime makes the first one fail, which is how it was checked.

---

# Part 25 — reviewing the gates

Fresh read of Part 24's code, same behaviour, less of it. Nothing below changes a shipped byte: all ten
rows of `results/lz_results.txt` are identical to the pre-review artifact, checked by parsing both.

## 1. Two flags became one verdict

The gate was a dict with `armed` ("still allowed to probe") and `skip` ("the answer is no"), which
made `lz_best` read it as three cases and append the same entry from two places:

```python
if gate is not None and gate["skip"]:            # skip for the rest of the file
    out.append(out[0]); continue
if gate is None or gate["armed"]:                # undecided: probe
    ...
    if not keep:
        out.append(out[0]); continue            # same line again
```

`armed` was only ever `not skip` after the first probe, so it was the same bit twice. It is now one
tri-state — `None` (undecided), `True` (keep), `False` (skip) — and one append:

```python
verdict = None if gate is None else gate.get("keep")
...
    out.append(out[0] if extras and not verdict else
               _lz_search(...) + (geom,))
```

`lz_best_file` no longer builds the dict conditionally; an empty dict *is* "undecided".

## 2. The `i == 1` magic index is gone

The gate applied only to `combos in enumerate(grids[1:], 1)` with `i == 1`, so a third grid would have
been searched without a probe and the reader had to work out why. The rule is now uniform: any grid
that adds candidates to the first is decided once per file. With two grids defined there is no
behavioural difference, but the loop says what it means.

## 3. One copy of "literal model 2 searches the shifts"

`_lz_search` and `_probe_extra` both wrote `shift_tries if lit_mode == 2 else (DEFAULT_SHIFTS,)`. That is
a real rule — the other models have one fixed shift set — and the probe *must* mirror the search
exactly, or it would compare candidates on unequal terms. Both now call
`_shifts_for(lit_mode, shift_tries)`.

## 4. A real bug in `compress_lz`

Gate A returned the deflate container unconditionally:

```python
if incompressible(data):
    return plain
best = _lz_search(...)
if not fallback:
    return best          # unreachable for incompressible input
```

`fallback=False` promises a range-coded container — tests and measurement paths rely on it — and gate A
silently broke that promise for any incompressible buffer over 16 KiB. No test caught it because the
suite's buffers are smaller than the threshold. The gate now reads `if fallback and ...`.

## 5. The gate stopped compressing twice

`compress_lz` already builds `plain` (deflate at level `level`) for the comparison it is about to make,
so asking `incompressible()` for a *second* full-buffer deflate at level 1 was redundant work with a
weaker signal. It now uses what it has:

```python
plain = HEADER.pack(...) + zlib.compress(data, level)
if fallback and len(plain) >= n + HEADER.size:
    return plain            # deflate took nothing out: nothing else will
```

That is a stronger test than level 1 (level 9 is the fallback actually shipped) and it costs nothing.
`lz_best_file` keeps `incompressible()`, because it has no fallback container to look at.

While there, the residual was being computed *before* the gate, so an incompressible input paid for a
residualisation it then threw away; the fallback is now built first and `residualise` runs only when
the search does.

## Re-run

`tests.py` 18/18. Bench 423.9 s with candidate encoding at 219.4 s (default) and 336.2 s (size) — against
Part 24's 415.1 / 205 / 327 s, i.e. within the run-to-run noise this host has shown all along (each
per-file time moved by up to 22 % here: `text.bin` 34.0 → 28.6 s, `raster.bin` 105.3 → 128.6 s). Sizes
are byte-identical, which is the property the refactor had to preserve; the time column in
`results/lz_results.txt` is now this run's.

`raster.bin`'s probe: 144.1 − 128.6 = 15.5 s of size-mode time that is not search — the same ~13 s
figure Part 24 reported, and still roughly a sixth of the 99 s it replaces.

---

# Part 26 — speed.py on the current code

`speed.py` is the one path that quotes `compress_lz` directly (the "encode with the choice already
made" column), so it was re-run end to end after Part 25's change to that function rather than left
pointing at a pre-refactor artifact. Same command, same host, 5 files; `results/speed.txt` is now this
run.

## Nothing about size moved

43 487 / 27 534 / 113 643 / 10 513 / 200 095, total **395 272** — identical to the previous run and to
the default column of `results/lz_results.txt`, and the zlib column is unchanged too. That is what the
`compress_lz` gate edit had to preserve: for incompressible input it now tests the level-`level`
fallback it already built instead of asking for a second level-1 deflate, and the container it returns
is the same bytes either way.

## What did move

| file | zlib enc | engine enc | zlib dec | engine dec |
|---|---|---|---|---|
| text.bin | 13.0 → 13.0 | 0.10 → 0.10 | 412.0 → 420.4 | 0.11 → 0.11 |
| table.csv | 7.9 → 7.8 | 0.06 → 0.06 | 599.0 → 638.9 | 0.06 → 0.07 |
| raster.bin | 29.0 → 30.8 | 0.04 → 0.04 | 246.8 → 248.8 | 0.04 → 0.04 |
| volume3d.bin | 62.3 → 61.6 | 1.16 → 1.19 | 451.0 → 415.2 | 1.60 → 1.61 |
| noise.bin | 66.8 → 67.1 | 32.33 → 33.19 | 3487.5 → 3474.1 | 3073.42 → 3024.99 |

Every cell is within 13 % of its previous value, most within 3 % — the noise floor of this host, not a
signal. The ratios that the README quotes:

* four files the engine actually encodes (843 412 B): engine 0.0765 → 0.0766 MB/s, zlib 18.49 → 18.58,
  **242× → 243×**; decode 0.0780 → 0.0808 MB/s against zlib 366.9 → 364.2, **4 703× → 4 505×**.
* all five files including the skipped random one: encode **242× → 239×**, decode **4 614× → 4 456×**.

The decode ratio is the one number that moved enough to change the prose: the README said "~367 MB/s"
and "4 700×", both from the retired run, and now says "~364 MB/s" and "4 500×". The encode side is
unchanged at "about 240×". Note what these describe: wall-clock Python encode including the whole
configuration search, versus a single zlib call. Part 25 did not make the engine faster; the container
and the work are the same, and the numbers agreeing is the point.

The noise row is the only place `compress_lz`'s gate is visible here: encode reads 32.33 → 33.19 MB/s
because the row times the deflate fallback alone (mode 2 — `speed.py` prints `t_search` for it), which
is a zlib call on 200 KB and therefore pure jitter.

---

# Part 27 — against other compression engines

> **Note (Part 31).** The MOC5 column and every delta below are **run 6**, before the refinement pass
> of Part 31. Run 7 is the shipped comparison: `results/codec_compare.txt` holds it, and Part 31 §7
> repeats this section's tables for it. The other seven codecs' cells are identical in both runs — the
> competitors have not changed in any of the six runs — so everything below reads correctly as long as
> the MOC5 column is read as "384 843, pre-refinement".

Every comparison before this one was against zlib and lzma. Both are LZ designs from the 1990s and
2000s; MOC5 is a context-mixing coder, so the category bar — and the bar any user would apply — was
never measured. This run fills that in: zlib, zstd, bzip2, xz, brotli and two context mixers, on the
same five files, with round-trip verification on every codec. Raw output is `results/codec_compare.txt`.

The second mixer is the point of this revision. Part 27 first measured `lpaq1` alone and called its
numbers a *lower* bound on the gap to the CM family. `paq8px` is that family's current reference, so
the bound is now measured instead of guessed — and it was optimistic by 15.5 % overall.

## Setup

| codec | version / settings |
|---|---|
| zlib −9 | Python 3 `zlib.compress(data, 9)` |
| zstd −19 | `zstandard` 0.26.0, level 19, 1 thread (`--ultra -22 --long=27` measured the same: 474 631 vs 474 633 bytes) |
| bzip2 −9 | Python `bz2.compress(data, 9)` |
| xz −9e | `lzma.compress(data, preset=9 \| PRESET_EXTREME)` |
| brotli −11 | `brotli` 1.2.1, quality 11, `lgwin` 24 (installed for this run; not previously available) |
| lpaq1 −8 | Matt Mahoney's LPAQ1 (2007, GPL), `lpaq1.zip` from `https://mattmahoney.net/dc/`, `g++ -O2 -w`, N=8 (≈771 MB) |
| paq8px −8 | `paq8px` v217 (GPL), `hxim/paq8px` master, built per the recipe below, level −8: 2 184 MB resident, measured |
| MOC5 | default grid, sizes from `results/lz_results.txt`, timed in the harness with the rest |

### Rebuilding it

```
pip install --user --break-system-packages brotli zstandard   # PEP 668 blocks a plain install

curl -sSLO https://mattmahoney.net/dc/lpaq1.zip
python3 -c "import zipfile; zipfile.ZipFile('lpaq1.zip').extractall('.')"
g++ -O2 -w -o lpaq1 lpaq1.cpp        # -w silences the 2007-era warnings

curl -sSL https://github.com/hxim/paq8px/archive/refs/heads/master.tar.gz | tar xz
cd paq8px-master && mkdir obj && cd obj
gcc -c -DNDEBUG -I../zlib -O2 -fno-fast-math -ffp-contract=off -fexceptions -include unistd.h \
    ../zlib/{adler32,crc32,deflate,gzlib,inffast,inflate,inftrees,trees,zutil}.c
g++ -DNDEBUG -I../zlib -O3 -fno-fast-math -ffp-contract=off -funroll-loops -ftree-vectorize \
    -fno-rtti -std=gnu++17 *.o ../src/{file,filter,model,text,lstm}/*.cpp ../src/*.cpp -o ../paq8px
cd ../.. && cp paq8px-master/paq8px runs/cm/paq8px       # or pass --paq8px PATH

python3 codec_compare.py             # prints the tables below, writes results/codec_compare.txt
```

The paq8px lines are its own `build/build-linux-with-gcc.sh` with `-static` and `-flto` dropped (there
is no static libstdc++ on this image, and LTO only doubled the build time); it builds in about two
minutes on two cores. `codec_compare.py` is the harness (repo root, next to `speed.py`). It takes
MOC5's sizes from `results/lz_results.txt`, and times MOC5 in the same passes as everything else: the
configuration search for each file is paid once before the timed passes, and every pass then
re-encodes with the configuration that search picked — the work `results/speed.txt` calls `engine
enc` — and must reproduce the shipped byte count or the run stops. Charging MOC5 a search no other
codec performs would make its MB/s incomparable, and taking its throughput from a session of its own,
as the first version of this table did, let the host's drift move every ratio (see below). It runs
each codec over all five files before the next one starts, decompresses and compares every codec's
output before printing, and it drops either CM column with build instructions rather than guessing if
a binary is missing (`--lpaq PATH`, `--paq8px PATH` if they live elsewhere). `unzip` is absent on this
image, hence the `zipfile` line. Sizes are reproducible: five runs of this script printed identical
byte counts in all 42 cells that do not belong to MOC5, and every repeat is checked against the first,
so only the MB/s rows move. MOC5's column moved exactly once, by design, when literal model 3 and the
C core shipped (Part 30); this run is the first with it. One harness bug had to be fixed to get here:
the plan builder read a file's shift set out of its container only for literal model 2, so a mode-3
file would have been re-encoded with the default shifts and failed the size check — the check is what
said so, before a single byte of the table was written. Speeds are the median of three whole passes
over the corpus (`--repeats`, default 3), because a single pass is noisy enough to move every ratio,
and every per-pass reading goes to stderr so the median can be audited. A run takes 25–40 minutes
here depending on how contended the host is, most of it paq8px.

The two mixers bracket the family from its weakest practical member (`lpaq1`, 0.8 GB, 2007) to its
current reference implementation (`paq8px`, 2.2 GB at level 8, 2026). The only step above paq8px is
`cmix`, and it does not fit this host: its readme recommends 32 GB of RAM, and it has been measured
at ~18 GB peak on a 1 MB input, at ~1.6 kB/s. On 3.9 GB and two cores that is not a measurement I can
make, so the top of the family stays unmeasured — the deficits below are still lower bounds, just far
tighter ones. Within paq8px, −8 is mid-range: its own help lists −12 at 24 583 MB and the `L` flag adds
an LSTM model on top, neither of which fits here either.

## Sizes, by data class (bytes)

| class | file | zlib −9 | zstd −19 | bzip2 −9 | xz −9e | brotli −11 | lpaq1 −8 | paq8px −8 | **MOC5** |
|---|---|---|---|---|---|---|---|---|---|
| text | text.bin (162 KB) | 43 920 | 39 685 | 37 027 | 39 224 | 36 968 | 31 103 | **24 957** | 40 728 |
| tabular | table.csv (157 KB) | 42 894 | 27 528 | 25 626 | 17 060 | 14 599 | 11 709 | **462** | 20 654 |
| raster | raster.bin (262 KB) | 180 503 | 161 514 | 117 722 | 144 380 | 148 342 | 111 932 | **98 518** | 112 853 |
| volumetric | volume3d.bin (262 KB) | 74 217 | 36 396 | 32 272 | 26 336 | 31 747 | 26 206 | **6 579** | 10 513 |
| incompressible | noise.bin (200 KB) | 200 071 | 200 015 | 201 316 | 200 072 | **200 005** | 200 943 | 200 069 | 200 095 |
| **TOTAL** | 1 043 412 B | 541 605 | 465 138 | 413 963 | 427 072 | 431 661 | 381 893 | **330 585** | 384 843 |

## Which classes it wins, and which it loses

**None of them, and that is the new result.** paq8px is the smallest on four of the five files;
brotli keeps the incompressible one by 90 bytes. MOC5's total is 14.1 % behind paq8px, 0.8 % behind
lpaq1, and smaller than the other five: bzip2 −7.0 %, xz −9.9 %, brotli −10.8 %, zstd −17.3 %,
zlib −28.9 %. Literal model 3 (Part 30) moved that total 10 429 bytes and the paq8px gap 4.7 points;
the order of the codecs did not move.

* **Volumetric — the win is gone, and it was the whole point.** paq8px gets 6 579 against MOC5's
  10 513 (**1.60× smaller**, +59.8 %), and 3.98× smaller than lpaq1's 26 206. It does that as a plain
  byte-stream mixer: its own segmentation prints `default` for this file, so no image or 3D transform
  was applied — no geometry, no residualisation, just a strong CM on the raw bytes. Whatever the
  3D sweep and neighbour prediction are worth, they are worth less than the model around them. What
  survives is the comparison against the LZ tools: MOC5 is still 60 % under the best of those
  (xz 26 336) on this file, so the residualisation itself beats an LZ coder by a wide margin — it just
  is not enough to reach a modern CM.
* **Raster — third.** 112 853 is 14.6 % behind paq8px's 98 518, 0.8 % behind lpaq1, and 22–24 %
  ahead of xz and brotli. paq8px again applies no image model (`default` block), and still improves
  12.0 % on lpaq1: the 2007 mixer was not a proxy for the class, it was 12.0 % worse than the class.
* **Text — last by 63 %.** 40 728 against paq8px 24 957 (+63.2 %), lpaq1 31 103 (+30.9 %), bzip2
  37 027 (+10.0 %), brotli 36 968 (+10.2 %), xz 39 224 (+3.8 %) and zstd 39 685 (+2.6 %); it does now
  beat zlib's 43 920 by 7.3 %. The weak-text result found in Part 8 is the only row where MOC5 is
  last, and the margin has grown with every stronger opponent.
* **Tabular — not a fair test, and the worst row anyway.** paq8px produces **462 bytes** for a
  157 372-byte file, 44.7× smaller than MOC5's 20 654 (+4 371 %), because `table.csv` is fully
  deterministic: `id` increments, `name` is `user%05d`, `city` cycles, `amount` is `0.00 + 3.01·i`
  and `ts` is `1700000000 + i`. A CM with indirect and sparse contexts learns those sequences; an LZ
  matcher cannot, which is why xz needs 17 060 bytes for a file with 462 bytes of actual information.
  This row measures *detection of generated sequences*, and MOC5 models none of it: its 20 654 is
  51.8 % under deflate (the repeated per-row prefix) and 44.7× over paq8px (the arithmetic).
* **Incompressible — a tie with everyone.** MOC5 ships the deflate container (+24 bytes of header)
  at 200 095; brotli reaches 200 005, paq8px 200 069. No expansion, no win.

Read as a table: no wins, one tie, four losses, and a corpus total 14.1 % behind paq8px.

## Why the corpus total is misleading

The total still says MOC5 beats zlib by 28.9 %, zstd by 17.3 %, bzip2 by 7.0 %, xz by 9.9 % and
brotli by 10.8 % — which reads like a strong general-purpose result. It is an artefact of 1 MB of bytes being
weighted by size and not by class:

* Half the corpus (524 KB) is `raster.bin` + `volume3d.bin`, where MOC5 is 3rd and 2nd. Against xz it
  wins 47 350 B there and loses 5 098 B on the 319 KB of text and CSV — a 9.9 % "win" produced by
  the class mix, not by the codec. Change the mix and the verdict flips: on `table.csv` alone MOC5 is
  5th of eight, behind paq8px, lpaq1, brotli and xz.
* Against paq8px the total does not cancel: every class is a loss. The 54 258-byte deficit is 66.3 %
  text and CSV (15 771 + 20 192), 26.4 % raster (14 335), 7.2 % volumetric (3 934) and 26 bytes of
  incompressible. The two files that used to carry MOC5 are still part of the loss.

So the honest summary is per class, not per corpus: **a volumetric codec that is 1.6× behind a
generic context mixer on volumetric data, competitive on continuous-tone 2D data and not competitive
on 1D data**, whose total advantage over the LZ tools comes from two files being large.

## Speed

Run 6, the artifact in `results/codec_compare.txt`, measured on the code as it stands after Part 30:

| codec | measured enc | measured dec | corrected enc | corrected dec |
|---|---|---|---|---|
| bzip2 −9 | 21.4 | 44.9 | 21.5 | 45.1 |
| zlib −9 | 21.6 | 383 | 21.6 | 383 |
| zstd −19 | 6.31 | 1 014 | 6.30 | 1 012 |
| xz −9e | 3.58 | 90.1 | 3.58 | 90.1 |
| brotli −11 | 0.993 | 377 | 0.989 | 376 |
| lpaq1 −8 | 0.426 | 0.429 | 0.427 | 0.429 |
| **MOC5** | **0.285** | **0.367** | **0.291** | **0.375** |
| paq8px −8 | 0.00434 | 0.00439 | 0.00445 | 0.00450 |

MOC5 is **1.5× slower to encode and 1.2× slower to decode than the 2007 mixer** (1.47× and 1.15× from
the corrected columns, 1.50× and 1.17× as measured), **74× / 1 020× slower than zlib −9**, and
12×–74× slower to encode and 120×–2 700× slower to decode against the LZ family. Against the modern
mixer the direction flips by two orders of magnitude: **MOC5 is 65× faster to encode and 83× faster
to decode than paq8px −8** (65.4× and 83.2× from the corrected columns). It is second-slowest of eight
on both axes, but behind lpaq1 by one and a half rather than by the factor of six run 5 measured: the C
literal core moved this row 4.7× on encode and 5.8× on decode. paq8px still buys a 14.1 % smaller
corpus and a 60 % smaller volumetric file for its 65×.

The timings for the CLI codecs include process start and file I/O on inputs of 160–260 KB, so their
real throughput is higher than shown; lpaq1's and paq8px's numbers are inflated the same way, and
paq8px's include reading its 2.2 GB of model state. lpaq1 is the row most exposed to it: 843 KB at
0.38–0.55 MB/s is 1.5–2.2 s of work per pass spread over 15 process launches, and three runs of the
same binary read it 0.548, 0.345 and 0.383 MB/s — a 37 % spread that no change to MOC5 can explain.
MOC5's cells are its own medians from this run, and the C core has exposed them to the same effect: a
timed pass over the four files is now ~3 s of work, so its three passes read 0.2629, 0.2848 and
0.3146 MB/s encode (a 20 % spread) and 0.3060, 0.3669, 0.3884 decode (27 %). The median is what is
quoted, and the ratios are computed from the unrounded corrected figures, not from the rounded cells.
`results/speed.txt`'s 0.0766 / 0.0808 is `speed.py`'s pre-C window (Part 26) and no longer describes
the shipped engine.

### How these numbers were taken, and how far to trust them

Every cell is the median of three whole passes over the corpus (`--repeats`, default 3), and each
repeat must reproduce the first pass's byte counts or the run stops — so a repeat tests the encoder,
not only the clock. MOC5 is timed in those same passes: its per-file configuration search is paid once
before them, every pass re-encodes with the configuration that search picked, and the container it
produces must be the 384 843 bytes `results/lz_results.txt` ships. One codec still runs over all five
files before the next starts: interleaved per file, the codecs timed after paq8px had loaded its 2.2 GB
read zlib at 12.55 MB/s, 31–41 % below their separated readings, which is a bigger effect than most of
the differences below.

The host is calibrated at the start and at the end of every codec's passes, in this process, against
two references: zlib −9 over the corpus, timed per file exactly as its own row is, and a fixed Python
loop whose work is bytecode like MOC5's model. Both are in `results/codec_compare.txt`, before and
after every codec. They answer the question the first version of this table could not: whether a codec
reading slower is a slower codec or a busier host. Run 6's windows were the tightest of the five — the
zlib reference held 20.52–21.72 MB/s across the sixteen readings and the loop 13.99–15.17 Mops/s —
with the low end still in the places that predict it: paq8px's window (21.68 / 14.84 before its passes,
20.52 / 14.30 after, its 2.2 GB of model state evicting the page cache) and MOC5's (21.25 / 13.99
before, 21.09 / 14.69 after, the search having just run). Run 5's, for comparison, ranged 17.4–21.6.

That is what the corrected columns are for: each codec's median multiplied by the ratio of the run's
median calibration (21.62 MB/s, 15.08 Mops/s) to its own window's, so every row reads as if it had been
measured in the same window. For MOC5 the correction is +2.1 %: 0.2848 → 0.2909 MB/s encode and
0.3669 → 0.3747 decode. Taking it from the Python reference instead gives 0.2994 / 0.3858, 2.9 % apart,
which is the evidence that the two references are measuring the same thing here.

Five runs of this table now exist: runs 2 and 3 predate Part 28's micro-optimisation, runs 4 and 5
follow it, and run 6 is the first with Part 30's literal model 3 and C core. No competitor build
changed in any of the five, so every row but MOC5's is a measurement of drift.

| codec | run 2 | run 3 | run 4 | run 5 | run 6 (shipped) | spread, 2→6 |
|---|---|---|---|---|---|---|
| bzip2 −9 | 21.67 / 46.16 | 21.68 / 45.31 | 20.80 / 44.69 | 20.96 / 44.98 | 21.36 / 44.90 | 4 % / 3 % |
| zlib −9 | 21.69 / 382.3 | 21.35 / 375.1 | 19.29 / 347.5 | 20.68 / 360.6 | 21.61 / 383.0 | 12 % / 10 % |
| zstd −19 | 6.37 / 1 097 | 5.90 / 1 033 | 4.98 / 1 001 | 5.45 / 1 041 | 6.31 / 1 014 | 28 % / 10 % |
| xz −9e | 3.80 / 89.93 | 3.80 / 90.78 | 2.95 / 81.29 | 3.25 / 87.31 | 3.58 / 90.14 | 29 % / 12 % |
| brotli −11 | 0.976 / 376.8 | 1.00 / 395.3 | 0.947 / 342.1 | 0.979 / 374.1 | 0.993 / 377.1 | 6 % / 16 % |
| lpaq1 −8 | 0.547 / 0.549 | 0.548 / 0.534 | 0.345 / 0.352 | 0.383 / 0.377 | 0.426 / 0.429 | 59 % / 56 % |
| paq8px −8 | 0.00486 / 0.00510 | 0.00465 / 0.00466 | 0.00465 / 0.00436 | 0.00544 / 0.00550 | 0.00434 / 0.00439 | 25 % / 26 % |
| **MOC5** | 0.0649 / 0.0728 | 0.0569 / 0.0628 | 0.0734 / 0.0783 | 0.0605 / 0.0636 | **0.285 / 0.367** ‡ | — |
| host, zlib / py | — † | 21.5 / 15.2 | 20.8 / 14.7 | 20.5 / 15.0 | 21.6 / 15.1 | — |

† run 2 predates the calibration itself, so its windows are known only from the per-pass lines.
‡ run 6's MOC5 row is a different codec — literal model 3, C core — so it is a fifth measurement of
MOC5, not a fifth sample of the same binary, and it does not belong in a drift spread.
`results/speed.txt`'s own 0.0766 / 0.0808 is a session of its own, the mixed window the calibration
removed.

The 59 % — lpaq1's row — is the important number there. It is the same binary every time, on the same
843 KB, in windows its own correction calls normal (0.552, 0.360, 0.383 after correction), and it moved
more than any codec whose code did change. What moves it is not the host's rate but how long a process
takes to start and to get its share of the machine, and with 0.5 s of work per pass spread over 15
launches that is a large fraction of the measurement. The mode-2 MOC5, which ran in this process for
three minutes at a stretch, was the least exposed and also the tightest row: corrected, it spans
0.0636–0.0707 encode and 0.0669–0.0755 decode across runs 3–5, against lpaq1's 0.360–0.552. The C core
spent exactly that advantage — a pass is 3 s now — which is why run 6's MOC5 row carries a 20 %/27 %
spread of its own and is quoted as a median rather than a tight cell.

The correction narrows a window's error; it does not remove it. Run 3's MOC5 row reads 22 % below run
4's measured and 10 % below it corrected, on a window the calibration flags 12 % slow; run 5's reads
18 % below measured and 10 % below corrected on a window only 5 % slow. So for the mode-2 engine the
ratios that hold across all three are spans, not cells: **5–9× slower than lpaq1 and 11–15× faster
than paq8px** (5.1–8.6× and 11.1–15.4× from the corrected columns). Run 6's mode-3 engine sits outside
that span, as it should: 1.5× slower on encode and 1.2× on decode against lpaq1, 65× and 83× faster
than paq8px. Any single run's cell is one sample from its own engine's span.

Across a longer stretch the host moves far more than that. The first window of this table read zlib at
16.25 and paq8px at 0.0029; run 5 reads 20.68 and 0.00544 — 27 % faster for zlib and 88 % for paq8px.
Five consecutive passes earlier in the project read zlib between 13.20 and 20.84 MB/s, with zstd's
decode between 552 and 1 047 MB/s. That is why the ratios stay at two significant figures, and what
they are worth: good to roughly a factor of 1.5. The MOC5-to-paq8px ratio is the sturdiest of them,
because both sides come from the same run and the same correction — 11–15× encode and 12–17× decode
across runs 3–5 for the mode-2 engine, 65× and 83× in run 6 for the mode-3 one — while the zlib and LZ
ratios are the fragile ones: the 74× this run reads could honestly be written 66× with run 4's window.
Part 26's zlib figures for the same corpus (18.58 / 364.2, from `speed.py`) sit inside that spread as
well.

## What this changes

1. **The "lower bound" caveat was real, and large.** Adding the family's reference implementation
   moved the total from 3.5 % behind to 19.6 % behind, and turned the one class MOC5 won into a 60 %
   loss. Any future claim has to be made against paq8px or better, not lpaq1.
2. **The 3D win needs a CM with the same residualisation before it is a result.** paq8px beats MOC5
   on the volumetric file with no geometry at all, which says the model around the transform matters
   more than the transform. The experiment this demands — MOC5's axes and predictors feeding a CM
   literal model instead of a ROLZ/deflate stage — is now the only one that can establish the idea.
3. **Text and tabular are the work, not the polish.** Parts 5–8 already located the gap as literal
   modelling; the paq8px column says the gap to the class is bigger than the gap to 2007, and the CSV
   row says the target includes indirect/sparse contexts that MOC5 has no equivalent of.
4. **Speed stopped being the second wall.** With the C literal core MOC5 is 65× faster to encode and
   83× to decode than paq8px, and within 1.5× of lpaq1 — a codec only 0.8 % smaller on this corpus.
   That is the first version of this table in which the 2007 mixer does not dominate MOC5 on both axes
   at once: 1.5× its encode time buys a corpus 0.8 % larger than lpaq1's and 28.9 % smaller than
   zlib's, and the mode-2 engine's 5–9× gap is gone. Size is now the only axis that separates the two
   mixers, which is where the remaining work is. The first version of this table said 26× against
   paq8px: MOC5's throughput came from a faster session than paq8px's, and timing both together halved
   the advantage.

## Limits of this table

One file per class, 1 MB total, so the percentages are indicative of classes rather than measured over
them; exact sizes are exact, and every codec round-tripped. `table.csv` is a deterministic generator
(see above), so its row is a lower bound on how badly a coder that cannot model sequences loses, not a
measurement of real CSV. No `cmix` (does not fit this host), no `zpaq`, no `bsc`/`lrzip`, no neural
compressor. brotli's window is 16–24 depending on build and `lgwin=24` is the maximum, which flatters
it slightly on 262 KB inputs. `lpaq1` N=8 versus N=6 differs by 0.1 % on text and 2.1 % on CSV, so the
lpaq1 column is not very sensitive to its memory setting; paq8px at −8 is mid-range and its −12/LSTM
modes would go further, so its column is a lower bound too — on the other side.

# Part 28 — a cleanup pass: scratch, dead names, two hot-loop wins

A sweep of the whole project for anything missed — speed, size, tidiness — found one clear piece of
waste at the repository level (process scratch kept as if it were evidence), three dead names, and two
changes aimed at the hot loops without moving a single output byte. Every size in Parts 17–27 still
holds, because the containers are byte-identical; and the timings are stated with this host's measured
noise floor beside them — and re-checked afterwards: two of the three changes account for seconds of
the bench, while the third is worth one or two per cent and no more.

## Where the time goes

`cProfile` over two encodes of `table.csv` with the configuration that ships for it (order 3, 4 slots,
literal model 2, min match 6, shifts 1/5/4/17), on the pre-change module — container 27 534 bytes, the
one in `results/lz_results.txt`:

| function | calls | tottime (s) | share |
|---|---|---|---|
| `_lit2_encode` | 172 182 | 4.52 | 73 % |
| `RangeEncoder.bit_p` | 1 377 456 | 0.25 | 4.1 % |
| `_match_len` | 729 208 | 0.17 | 2.8 % |
| `LiteralModel2.__init__` | 2 | 0.13 | 2.1 % |
| `context_of` | 191 564 | 0.13 | 2.1 % |
| `_lz_hash` | 334 120 | 0.07 | 1.2 % |
| `RangeEncoder._shift_low` | 55 016 | 0.04 | 0.7 % |

6.15 s of profile time in 3.6 M calls. The default grid ships literal model 2 on text, CSV **and**
raster, so this is the shipped path, not a corner of it. Decode profiles the same way: `_lit2_decode`
is 2.22 s of 2.81 s, 79 %.

This replaces a table the first draft of this part carried (302 092 literal calls, 11.1 s, `bit_p` at
2 416 736 calls, `_match_len` at 176 396) which does not reproduce from this configuration on either
module: the token stream is fixed by the container, so the call counts cannot differ between versions
of the code, and `_match_len` runs 729 208 times here — four times that figure, not a fifth.

## 1. Every literal model rebuilt the same two tables

The two APM stages start from a fixed mapping, `SQ((bin − 16)·128)` — nothing in it depends on the
file. It was rebuilt, in Python, for every model instance:

| stage | cost |
|---|---|
| APM 1 (4 096 contexts × 33 bins) | 13.5 ms |
| APM 2 (16 384 × 33) | 53.9 ms |
| the counters (`m0`–`m3`, `w`) | 1.0 ms |
| **total per `LiteralModel2`** | **65.1 ms** end to end |

The three rows are re-measured on today's host — 13.4, 54.0 and 1.0 ms, 68.4 ms of build; the 0.3 ms
this row first said was an underestimate, and the re-allocation is 1.0 ms. The 65.1 ms total is an
end-to-end init in the window this part was written in; today's end-to-end figure is 72.1 ms, which is
the 68.4 ms of build plus the 3.7 ms copy. Both windows are used below as "about 65 ms".

A default-grid bench builds 12 of them per file in its encodes (2 geometries × 2 literal-2 candidates ×
3 shift sets) and the size grid 24 — measured, not counted on paper — plus 3 more in the round-trip
decodes, so this was 0.8 s and 1.5 s per file of pure setup. The table is now built once
per process and copied into each model: **5.1 ms** per instance against 72.2 ms for a rebuild on this
run's host (65.1 ms on the quieter one that produced the table above), a 14× cut, with the copy
verified equal to the built table element by element. Of the 5.1 ms, 3.7 ms is that copy of 675 840
integers; handing each model the cached array itself would read 1.4 ms and is not done, for the reason
in the review below.

## 2. The bit loops read their constants as module globals

`_lit2_encode` and `_lit2_decode` touch `STRETCH`, `SQUASH`, `LIT_MASK`, `LIT_SHIFT`, `MASK64`,
`MIX_MODELS`, `MIX_CLAMP`, `APM_BINS`, `APM2_BINS` and `APM2_CTX` about ten times per bit, each a
`LOAD_GLOBAL` in the innermost loop of the codec. They are now default arguments of the two functions —
`LOAD_FAST` — and the two `APM_BINS − 2` bounds are hoisted. Measured by interleaving the two versions
on the same container, medians of 6 (text) and 4 (raster) pairs:

| run | before | after | median gain | per-pair range |
|---|---|---|---|---|
| text.bin encode (6 pairs) | 1.560 s | 1.533 s | **+1.8 %** | −7.5 … +2.1 % |
| raster.bin encode (4 pairs) | 7.182 s | 7.135 s | **+0.7 %** | −5.2 … +2.8 % |
| text.bin decode (6 pairs) | 1.498 s | 1.491 s | **+0.5 %** | −7.5 … +5.3 % |

Containers verified byte-for-byte against `results/lz_results.txt` (43 487 and 113 643 bytes), and A/A
runs in the same session spread 7 % (text encode), 1 % (raster encode) and 1 % (decode).

The first draft of this section claimed **+7.6 %** and **+4.3 %**, on 1.894 → 1.759 s and 7.461 →
7.153 s. Neither reproduces. What is here is one or two per cent, and on raster the median is inside
that session's A/A spread. (An intermediate pass at this re-check timed a 16-slot configuration — the
bench prints slot *counts*, so `3/4/2/3` is `(3, 2, 2, 3)` — and read +7.2 % on text and −0.9 % on
decode; the shipped 4-slot path comes out smaller still.)

The change is kept because it is free — identical containers, no new code path, strictly fewer global
lookups in the inner loop — not because a speedup was established. The honest claim is that it costs
nothing measurable and may be worth a per cent on text; the file that dominates the bench
(`raster.bin`, 102.8 s of the 186 s `enc s`) moves +0.7 % against 1 % A/A noise.

## 3. `lzbench` ranked every file twice

`rank_predictors` scores 6 axes × 11–12 candidate shapes with the deflate pipeline — **66–72** of them,
not the 42 this section first claimed — which costs 3.2–5.9 s per file (4.42 s on `raster.bin` and
3.08 s on `text.bin` in the window these numbers came from; 4.76 and 3.22 s re-measured later).
`lzbench` called it, then called `lz_best_file`, which called it again for the same file. The ranking
is now passed in (`ranked=`), so the proxy sweep runs once: 21 s across the five files re-measured,
about 15 s on the quieter window this remark was written in, off a 424 s bench — with no effect on any
candidate's time column, because the ranking was never part of `enc s`.

## Review: does anything else share state?

A second read of these three changes, looking for the failure mode they invite: a cache that escapes.
`LiteralModel2.__init__` assigns the template's return value straight to `self.apm` / `self.apm2`, and
`_lit2_encode` / `_lit2_decode` adapt those arrays in place — so a function that returned the cache
itself would give every model in the process one array, and the first model to code anything would seed
every model built after it. That is not a theoretical hazard: monkeypatching the old behaviour back in,
an 8 000-byte sample encodes to **121 bytes from a cold process and 86 bytes** after another file has
run in the same one. Containers would depend on what was compressed before them, and the only symptom
would be a size that changes between runs.

`_apm_template` now returns `array("H", table)`, so the cache never leaves the module: 3.7 ms of the
5.1 ms above, and the reason the per-instance figure is not 1.4 ms. The other tables (`m0`–`m3`, `w`)
were already fresh per instance, built by `array(...) * n`.

Two tests pin it, in a new `LiteralModelTests` class:

* `test_two_literal_models_do_not_share_tables` — every table of two models is a distinct object
  (`is not`, checked by name so a failure prints one line rather than 540 k integers); mutating one
  model leaves its sibling and a model built afterwards pristine; and the copies equal an independently
  re-derived inline build of the same mapping, so "a copy" is not silently "a different table".
* `test_encoding_does_not_leak_model_state` — the same input produces the same container after an
  unrelated encode has adapted every table.

Their teeth were checked the only way that counts: with `_apm_template` monkeypatched back to returning
the cache, seven subtests across the two fail. With the fix, 20 tests pass.

No size on disk moved: both lz totals are still 395 272 / 390 483, and all 48 codec-comparison cells are
identical to the run before the change (Part 27's drift table is that comparison, four runs deep).

## What was tried and dropped

* **List-backed model tables.** `array("H")` reads allocate an integer per access, so Python lists
  should win; they lost by 10 % (text 1.574 → 1.705 s, raster 7.252 → 8.029 s) because every write
  then allocates an object instead, and peak memory went from 129 to 131 MB for a 262 KB input. Dropped.
* **Precomputed node-multiply tables, folding the `APM2_W == 4` blend term away, hoisting
  `base = ((prev << 4) | (node >> 4)) * APM_BINS` into a 4 096-entry table.** Each landed between −1 %
  and +2 %, i.e. inside the noise measured above. Dropped rather than shipped on faith.
* **Inlining `_block_pred` in `adaptive_encode`.** Measured first: 0.16 s for `raster.bin`'s whole
  4-candidate block search. Not worth the duplicated code.

## What was not attempted

Nothing that changes what is coded. A new shift set, an extra candidate, a different `LZ_SLOTS` or a
match-length penalty all move the shipped containers, and then Parts 16–27 have to be re-measured to
support the claim — for gains the earlier sweeps already bounded (Parts 11–18 put the remaining
literal-model tuning at single-digit bytes per file). The size work of this project was done; this pass
was about not paying twice for it.

## Verification

* `python3 moc5_rc.py lzbench`, both grids, into `runs/lz_after.log`: **all eight size cells, both
  totals, and every `N/K/L/M`, shift set, axis and shape are identical** to `results/lz_results.txt`
  (395 272 / 390 483), and every row round-tripped. Same code, same choices, same bytes.
* Re-checked claim by claim against those two artifacts: `results/lz_results.txt` reads 219 s / 336 s
  of `enc s` and 423.9 s wall, `runs/lz_after.log` reads 186 s / 287 s and 354.2 s, both at identical
  sizes — 69.7 s of wall clock and 33 s / 49 s of candidate encoding. A default-grid file builds 15
  `LiteralModel2` (12 in the encodes, 3 in the round-trip decodes), a size-grid file 27, so change 1 is
  48 builds × 60 ms ≈ 3 s of the 33 s. That figure cannot be read off a pair of runs: the same file
  measured 46 s with the template rebuilt and 37 s with it cached, a 9 s gap where the arithmetic
  predicts 1 s, because those are two windows and not two versions.
* Re-measured the rest of this part: the profile above (3.6 M calls, `_lit2_encode` 73 % of an encode,
  `_lit2_decode` 79 % of a decode), `rank_predictors` at 66–72 deflate pipelines and 21 s across the five
  files, `adaptive_encode(raster.bin)` at 0.16 s and on text at 0.10 s, the three stage costs of §1, and
  the A/B on the shipped containers: +1.8 % text encode, +0.7 % raster encode, +0.5 % text decode,
  against A/A spreads of 7 %, 1 % and 1 %. The first draft's profile set (302 092 literal calls, 11.1 s),
  its +7.6 %/+4.3 % A/B gains, its "42 deflate pipelines" and its 0.3 ms counter row did not reproduce
  and are corrected above.
* 20 tests pass in 6–8 s (`python3 tests.py`).
* `results/lz_results.txt` and `results/speed.txt` are left as measured: their numbers describe the
  same containers this code produces, and only their timing columns predate the changes. Part 27 was
  re-timed on this code afterwards, twice (its runs 4 and 5), and reads MOC5 at 0.0636–0.0707 MB/s
  encode corrected against 0.0639 for the pre-change run 3 — the gain is at the edge of what this host
  resolves, which is what the micro-benchmarks in this part said it would be.

Search seconds in that verification run, next to the shipped artifact:

| grid | `enc s` shipped | `enc s` now | bench wall time |
|---|---|---|---|
| default | 219 | 186 | 423.9 → 354.2 s |
| size | 336 | 287 | |

Most of that is the host, not the code: `noise.bin`'s decode — the deflate path, which none of these
changes touch — read 2 919 MB/s in the shipped run and 2 987 MB/s here, and `volume3d.bin` (literal
model 0) read 1.23 → 1.40. Change 1 accounts for about 3 s of the 33 s — 12 builds in each of
the four files the grid encodes, times the 60 ms saved by each (65 ms → 5 ms), is 2.9 s; `enc s` excludes the
ranking that change 3 removed — and the rest is the window. The honest summary is: the model setup is 14×
cheaper and about 3 s of the 33 s bench delta is attributable to it, the hot-loop change is worth 1–2 %
on encode rather than the 4–8 % first claimed, `lzbench` does one ranking instead of two (21 s on a
later window, about 15 s in this one), and no size moved.

## What was removed

| path | what it was |
|---|---|
| `runs/final/`, `runs/orig/`, `runs/replay/`, `runs/rerun/` | 292 KB of logs, `.status` files and `DONE` markers from earlier benchmark sessions, superseded by `results/` |
| `runs/report_before_repair.md` | 84 KB snapshot of the report before Part 25's repair |
| `runs/patch2.py`, `runs/patch3.py`, `runs/patch_lzbench.py` | one-off source-editing scripts |
| `runs/speed_prereview.py`, `runs/speed_prereview.txt`, `runs/codec_compare_adhoc.txt` | superseded by `speed.py` / `results/speed.txt` and the full comparison run |
| `runs/*.log`, `runs/*.status`, `runs/DONE`, `runs/run_all.sh` | console logs and markers of runs whose output lives in `results/` |
| `__pycache__/`, `runs/__pycache__` | bytecode caches |
| `LZ_ORDERS_TRIED`, `MODES`, `direction_angles` | dead names: defined, never read (the orders live in `LZ_COMBOS`, the modes in the header) |

About 400 KB and ninety files of scratch, none of it referenced by this report, the README or any
script. What was kept is the evidence: the `runs/cm/` binaries and their sources, `runs/env.txt`, the
three `codec_compare` run artifacts behind Part 27's drift table, the two gate benches
(`lz_pregate.txt`, `lz_gatev1.txt`) with the engine snapshot that produced them, and this part's
`lz_after.log`.

Net source change: `moc5_rc.py` 1 545 → 1 576 lines (25 lines of shared-template helper and comments
in, 16 lines of duplicated table build and one dead constant out), `moc5_volume.py` 647 → 638.

# Part 29 — literal model 3: nine contexts, two mixer layers, the match model inside the CM

Straight answer first. Text, tables and volumes got smaller; the raster did not, and the reason is a
measurement, not an excuse. Nothing in this part is in the shipped grid yet, so every number in Parts
26–28 and in `results/` still describes the code as it stands: literal model 3 is opt-in through
`combos`, exactly as mode 2 was when it landed.

*Superseded by Part 30.* Mode 3 now ships in both grids, the model has a tenth input, and the literal
core runs in C. The sizes below are the nine-input model's, before either change.

## What was added

`LiteralModel3` is literal mode 3 — mode 2 is untouched and still decodable, because silently changing
the meaning of a stored mode is how a format becomes undecodable. Nine inputs, all counters in the
same 11-bit tables the older models use:

| # | context | why |
|---|---|---|
| 0 | order 0 | the base rate |
| 1 | order 1 | exact, 65 536 cells |
| 2, 3, 4 | order 2, 4, 6 | the old pair, plus a long one for text runs |
| 5 | sparse: bytes 2 and 4 back | skip-gram; survives a byte that moves |
| 6 | word: trailing run of letters, hashed with its length | text and CSV field values |
| 7 | 2D: left, up, up-left, up-right residual bytes, hashed | rasters and volumes |
| 8 | LZP: the byte after the most recent occurrence of the current order-N history, confidence learned per (tree node, predicted byte) | the match model ROLZ already finds, finally in the CM |

Input 8 is the "match model inside the CM" ask. The slot table stores, for every order-N history, the
positions that had it; the most recent one is `slots[h*nslots + (ptr[h]-1) % nslots] - 1`, and the byte
that followed it is the prediction. Both directions can compute it with no extra scan and no extra
bits, and the decoder is reading a slot table it maintains itself, so there is nothing to transmit.

Layer 1 is three mixers over those nine inputs: selected by the bit-tree node, by the previous byte,
and by the top bits of the node. Layer 2 mixes their three outputs, then the same two APM stages as
mode 2 (`((prev << 4) | node >> 4)` and a hashed order-2 context). Initial weights are 28 at layer 1
and 85 at layer 2 so both layers start as averages of their inputs rather than as sums that clamp; the
previous single-layer model started every weight at 64, which with nine inputs would start saturated.

Encoder and decoder share one body, `_lit3_code`, with an `enc` flag. That is deliberate: this project
has already shipped an encoder and a decoder that disagreed, and two hand-mirrored 200-line loops are
how that happens. The cost is one branch per bit.

## Format

Nothing new to transmit. `packed = ctrl + lit_mode * 16 + min_match` already had room: the decoder
reads `lit_mode = packed // 16` after clearing `SHIFT_FLAG` (0x80), so 3 fits with no change. Two
predicates widened from `== 2` to `>= 2` (the shift block and its flag), since mode 3 searches shifts
too — it needs them, see below.

## The bug the 2D test caught

The first 2D round-trip failed with `corrupt match reference`. The neighbour context used positions
`i-1, i-nx, i-nx-1, i-nx+1` behind `i >= nx`, and at exactly `i == nx` the up-left index is `-1`:
Python reads the *last* byte of the residual array, the encoder's array is complete and the decoder's
is a zero. One byte of divergence, and every bit after it is garbage. The guard is `i > nx` now, and
that is the whole reason the 2D test exists — a 1D test cannot see this class of bug.

## Sizes

Same geometry, same combo shape, only the literal model swapped, so the difference is the model:

| file | shipped (lit 2) | lit 3 | delta | |
|---|---|---|---|---|
| `text.bin` | 43 487 | 41 571 | −1 916 | −4.41 % |
| `table.csv` | 27 534 | 20 502 | −7 032 | −25.54 % |
| `raster.bin` | 113 643 | 112 953 | −690 | −0.61 % |
| `volume3d.bin` | 9 832 | 9 449 | −383 | −3.90 % |
| total | 194 496 | 184 475 | −10 021 | −5.15 % |

`volume3d.bin` ships without a literal model at all (combo 8/16/0/3), so its row is the size-grid combo
`(8, 4, 2, 6)` measured on both models rather than against its shipped size. `table.csv` is measured at
its own best shifts, `(2, 5, 4, 17)`; at the shipped `(1, 5, 4, 17)` it is 20 937 (−23.96 %).

The CSV result is the largest single size win recorded in this report. It is not mysterious: the corpus
table is mostly repeated field values, which is exactly what the word context and the order-6 context
are for, and ROLZ was already finding those repeats as matches — the literal coder now predicts them
instead of spending 8 bits on each one that ROLZ missed.

## Why the raster did not move

The premise for raster was 3.53 → 3.1 bits per literal, about 13 KB. That needs 0.43 bits per literal
of conditional structure in the residual, so I measured what is there, with sequential 8-bit counters at
the codec's own adaptation rate, on the exact residual the raster config produces (axis `avg`,
512×512):

| context | bits per byte |
|---|---|
| none | 3.508 |
| left | 3.436 |
| left, up | 3.494 |
| left, up, up-left (hashed 20 bits) | 4.283 |

Static order-0 entropy of the same residual: 3.392 bits.

The residual is memoryless. The best 2D context buys 0.07 bits, and only 0.05 over a static order-0
coder; adding the up-neighbour makes it *worse*, which is the classic context-dilution signature —
65 536 contexts over 262 144 samples learns nothing and pays for the attempts. The ceiling for
neighbour contexts on this file is about 257 717 × 0.07 / 8 ≈ 2.3 KB, and mode 3 collected 0.7 KB of
it. The missing 0.43 bits are not in the literal model's reach on this corpus; they would have to come
from the predictor or from longer matches, i.e. from a different part of the pipeline. Reporting a
13 KB projection as a miss would be wrong — the projection does not hold for this data.

## Learning rates

Mode 3 ran first with mode 2's shipped shift tuple. Six tuples per file, same combo:

| shifts (counter, APM1, APM2, mixer) | `text.bin` | `table.csv` | `raster.bin` |
|---|---|---|---|
| (1, 5, 4, 17) | **41 571** | 20 937 | 113 994 |
| (1, 5, 4, 15) | 49 997 | 25 233 | 118 403 |
| (2, 5, 4, 17) | 41 631 | **20 502** | 114 054 |
| (1, 5, 4, 19) | 51 688 | 24 288 | 132 572 |
| (1, 4, 5, 17) | 41 750 | 21 125 | **112 953** |
| (2, 6, 4, 16) | 43 128 | 20 831 | 113 851 |

The mixer rate is the sensitive one: 1/2¹⁵ and 1/2¹⁹ cost 17–24 %, so a wider model does not want a
faster mixer. The shipped tuple is already right for text and raster; only the CSV's counter rate
wants halving, from 1 to 2.

## Cost

| file | encode, lit 2 → lit 3 | decode |
|---|---|---|
| `text.bin` | 1.65 → 5.19 s | 1.59 → 4.83 s |
| `table.csv` | 2.48 → 8.59 s | 2.39 → 7.32 s |
| `raster.bin` | 7.67 → 24.33 s | 8.16 → 22.76 s |
| `volume3d.bin` | 0.41 → 0.65 s | 0.31 → 0.60 s |

3.1–3.5× on literal-heavy files, 1.6× where matches dominate, which follows from nine inputs and
three mixers against four and one. With the grid untouched the bench is unaffected; putting mode 3
into `LZ_COMBOS` would multiply the literal part of a 12-candidate search by three, so it belongs in
the size grid only, after the C port.

## The five asks, item by item

| ask | state |
|---|---|
| a real context set (raster W/N/NW/NE + gradient, text word/position/skip-gram, CSV column/field) | **done** as one nine-input set; −4.4 % text, −25.5 % CSV, −3.9 % volume. The raster half of the premise is refuted by the entropy probe above, and the gradient/median predictor is not a separate input — the neighbour bytes enter as one hashed context |
| second mixer layer + SSE | **done**: three layer-1 mixers, a layer-2 mixer, the two APM stages kept |
| a match model inside the CM | **done**: LZP from the ROLZ slot table, confidence learned per (node, predicted byte), no bits transmitted |
| the 3D predictors in the CM | **not done as specified**. The four neighbour *residuals* enter as a context; the six predictor axis values themselves (x/y/z/avg/med/adapt) are still outside the model. Isolating that contribution needs a run per axis with the neighbour input disabled, which is the next experiment, not this one |
| port the literal core to C | **not done**. See below |

## Why the C port is not in this part

It is the right move — 0.064 MB/s over a 160 KB file with three more contexts per iteration is why this
part took an afternoon of waiting — but it is not a translation exercise, and a half-wired version
would be worse than none:

1. The literal bits and the structure bits share one arithmetic stream, so a C literal coder has to
   either own the whole range coder (and then every adaptive model in the loop, including
   `ResidualModel`'s array-indexed tables, moves too) or the format splits into two streams.
2. Splitting is the cheaper design: C owns the literal stream with its own coder state, Python owns the
   structural stream, and the container carries the split point. That is a new container layout for
   mode 3, which is fine while mode 3 is new — but
3. sizes must stay reproducible, so a C build and a no-C build have to produce *identical* bytes. That
   makes the Python fallback a second implementation of the same integer arithmetic and the same
   LZMA-style coder, verified byte-for-byte against the C one on the corpus, plus a test that skips
   when the library is absent.

That is a day of careful work with its own verification, not a patch appended to this one. The measured
3.1–3.5× cost above is the argument for doing it next.

## Verification

`python3 tests.py` — 23 tests, all pass, including three new ones: two literal models share no tables,
a 1D round-trip carrying lit mode 3 in the packed header field, and a 2D round-trip that exercises the
neighbour context. Every size in this part round-trips byte for byte through `decompress_lz`, and the
numbers come from `runs/lit3_measure.py` and `runs/lit3_shifts.py` with their logs beside them.

# Part 30 — shipping mode 3, the gradient input, and the literal core in C

Part 29 ended with mode 3 measured but opt-in and a C port described as "not in this part". Both are
done now, plus the tenth input, and a review pass that found two real defects in what had just been
written. The shipped corpus moved **395 272 → 384 843** bytes (default grid) and **390 483 → 381 722**
(size grid).

## 1. The gradient input

The tenth CM input is the 2D gradient predictor, `clamp(W + N − NW)` on the residual neighbours,
learned per (tree node, prediction) in its own small table. Sampled with the ninth input present:

| file | nine inputs | ten inputs | |
|---|---|---|---|
| `text.bin` | 41 571 | 41 647 | +76 |
| `table.csv` | 20 502 | 20 478 | −24 |
| `raster.bin` | 112 953 | 112 853 | −100 |
| `volume3d.bin` | 9 449 | 9 325 | −124 |

Net −172 bytes, and text pays 76 of them. Kept because the sum is positive and because it is the input
the plan called for, but this is a 0.2 % story, not a 1 % one — the neighbour *bytes* were already in
the model as one hashed context, so the gradient adds only what that context could not separate.

## 2. Shipping it

`LZ_COMBOS` gained `(3, 2, 3, 3)` and `(3, 2, 3, 6)`; `LZ_COMBOS_SIZE` gained `(8, 4, 3, 3)` and
`(8, 4, 3, 6)`. That is 8 and 12 candidates, and the size grid no longer means "order 8 with literal
model 2" but "order 8", on either mixed model.

| file | was (default) | now | chosen config |
|---|---|---|---|
| `text.bin` | 43 487 | **40 728** | 3/4/3/6, shifts 1/5/4/17 |
| `table.csv` | 27 534 | **20 654** | 3/4/3/6, shifts 2/4/4/17 |
| `raster.bin` | 113 643 | **112 853** | 3/4/3/3, shifts 1/4/5/17 |
| `volume3d.bin` | 10 513 | **10 513** | 8/16/0/3 — literal model 0 still wins here |
| **total** | 395 272 | **384 843** (−2.6 %) | |

Size mode: `table.csv` 23 433 → **18 721** (8/16/3/6), `volume3d` 9 825 → **9 325** (8/16/3/6),
total 390 483 → **381 722** (−2.2 %). Bench wall time went 424 → 377 s even with four more candidates,
because each mode-3 candidate now costs less than a mode-2 candidate did. `results/lz_results.txt` is
that run; the grids' own search seconds rose (219 → 227, 336 → 347) since there are more of them.

Against the field, recomputing with the same competitor totals from `results/codec_compare.txt`
(381 893 lpaq1, 330 585 paq8px, 427 072 xz, 431 661 brotli, 413 963 bzip2, 465 138 zstd, 541 605
zlib): MOC5 is now 28.9 % under zlib, 17.3 % under zstd, 7.0 % under bzip2, 9.9 % under xz, 10.8 %
under brotli, **0.8 % behind lpaq1** and 16.4 % behind paq8px. Size mode's 381 722 is 171 bytes ahead
of lpaq1 — a tie with a decimal point, not a win. The comparison artifact's per-codec rows are one
revision behind (its MOC5 column is the only cell that moved); the deltas above are arithmetic on
published totals, not a re-run.

## 3. The literal core in C

`moc5_lit.c` owns the arithmetic coder for the whole stream and the literal model; the Python loop
hands it one call per literal byte (eight bits, ten contexts, three mixers, layer 2, two APMs) and one
call per structure bit, against a probability Python still owns and adapts. Keeping
`bit(probs, idx, bit)` as the interface is what let the ROLZ loop stay untouched: the C coder is a
drop-in for `RangeEncoder`, not a second encoder.

Single configured candidate, encode / decode:

| file | pure Python mode 3 | C mode 3 | |
|---|---|---|---|
| `text.bin` | 6.32 / 5.25 s | 0.61 / 0.36 s | 10× / 15× |
| `table.csv` | 8.1 / 7.7 s | 0.6 / 0.4 s | |
| `raster.bin` | 22.6 / 22.8 s | 1.4 / 1.1 s | 16× / 20× |
| `volume3d.bin` | 0.9 / 0.8 s | 0.3 / 0.2 s | |

Mode 2 in pure Python took 1.65 s on `text.bin` and 7.67 s on `raster.bin`, so mode 3 *with* C is
2.7× and 5.5× faster than the code it replaced while being smaller. The corpus decode figure in the
bench goes 0.064 → 0.45 MB/s. The C library is optional; without it the model falls back to Python and
produces **the same bytes**, which is the only reason the sizes can be published as sizes rather than
as "sizes on a host with a compiler".

### What the port got wrong, and what caught it

1. **The carry.** The first build widened `low` to `uint64_t` only after a warning showed
   `low >> 32` on a 32-bit type is always zero; with the carry lost, the stream diverged from Python
   at byte 69. Caught by encoding the same file through both paths and comparing bytes.
2. **The sign of `cx2`.** `cx2` is a 32-bit hash, and about half of all values have the top bit set;
   passed as `c_int` they arrived negative and C read them as "no 2D context". 13 bytes of difference,
   every round-trip still passing. Caught by the same byte comparison.
3. **The sentinel was a legal value.** Fixing (2) by passing `cx2 & 0xFFFFFFFF` with `0xFFFFFFFF` as
   the "none" marker left a collision: the hash is four bytes times an odd constant, i.e. a bijection
   on 32 bits, so exactly one neighbour pattern produces `0xFFFFFFFF` and C would drop a context Python
   used. Reachable about once per 4 billion literals — the sort of bug that ships. "No 2D geometry" is
   now its own flag, and `test_c_matches_python_when_cx2_is_all_ones` pins it.
4. **A 14.3 MB leak per failed decode.** `dec.close()` only ran on the success path, so a container
   that raises `corrupt match reference` leaked the whole model; thirty corrupt decodes took RSS from
   46 MB to 476 MB. Both coder classes now free in `__del__` as well as in `finish`/`close`.
5. **Stale claims.** The review also found the README asserting that `holdout/csv2.csv` was still a
   loss (it is now 12.8 % ahead of zlib) and that text's second half still lost (it is 3.0 % ahead).
   Both were true of literal model 2 and false of what now ships; re-measured and rewritten.

## 4. What the review left standing

Named here rather than fixed, because each is a design decision and not a bug:

* **One model, two implementations.** `_lit3_code` and `moc5_lit3` duplicate every constant, and the
  only guard is a sampled equality test. A change to one file that misses the other produces two
  codecs that both round-trip and disagree across hosts. The cheap version of a fix is an exported
  shape check (`N_IN`, table sizes, shift ranges) that the Python side asserts at load.
* **The ctypes glue lives in `moc5_rc.py`.** ~150 lines of binding in a module that already owns the
  range coder, three literal models and ROLZ. It wants its own file once something else needs it.

## 5. The CLI ships the engine

The review's largest gap was that `python3 moc5_rc.py compress` never touched any of this: it called
`compress_rc` (predictor + range coder, literal model 0), so the grid the benchmarks measure was
reachable only from Python. `compress` now runs the same path `lzbench` does — `lz_best_file` over the
default grid (`--grid size` for the twelve), the top-ranked geometry followed by the raw bytes — and
keeps the ROLZ container unless the deflate fallback is smaller. `decompress` moved to
`decompress_lz`: the old `decompress_rc` read modes 2 and 3 only, so the CLI could not have read its
own engine's output even once `compress` changed. `compress_rc` and `decompress_rc` stay, because
`selfcheck` and the tests use them for the mode-3 path.

The old flags (`--axis`, `--nx`, `--ny`, `--no-order4`) are gone with the engine that used them — the
geometry is chosen per file now — and `--top N` replaces them for the one choice still worth exposing.

The check that matters is that the CLI reproduces a published row:

```
$ python3 moc5_rc.py compress corpus/table.csv /tmp/t.csv.moc5r
157372 -> 20654 bytes (86.9% smaller) [rolz order 3 slots 4 literal 3 min 6 z 32x4918 shifts 2/4/4/17]
$ python3 moc5_rc.py decompress /tmp/t.csv.moc5r /tmp/t.csv.back && cmp corpus/table.csv /tmp/t.csv.back
20654 -> 157372 bytes            # identical files
```

20 654 bytes is `results/lz_results.txt`'s `table.csv` row, and the configuration printed is that row's
3/4/3/6 with shifts 2/4/4/17 — so the CLI and the benchmark are now the same code, not merely the same
kind of code. The price is time: 42 s on 157 KB, most of it the eight-candidate search over two
geometries, against instant for the deflate call it replaced. A 20 KB slice of `text.bin` still loses
to deflate and says so (`[deflate]`), which is the fallback doing its job.

## Verification

`python3 tests.py` — 27 tests (25 here plus the two refinement tests of Part 31), all pass, including the C/Python byte-equality test over 1D and 2D
geometries, the `cx2` sentinel test, and the three from Part 29. Every size above round-trips through
`decompress_lz`, on both the C and the pure-Python path, and
`MOC5_NO_C=1 python3 runs/c_check.py` reproduces `sha=b8db7c9426bedd80` for `text.bin` byte for byte.

# Part 31 — the grid's blind spots, and a refinement pass

## 1. Why look at the search instead of the model

Part 30 shipped literal model 3 and made the CLI use it. Sizes then: text 40 728, table.csv 20 654,
raster 112 853, volume3d 10 513, noise 200 095 — 384 843 in total, third of eight, 2 950 bytes behind
lpaq1 (2007) and 54 258 behind paq8px.

The next obvious move is another model. This part does the cheaper thing first: hold the shipped
geometry and candidate, change one parameter at a time, and see whether the *search* is leaving bytes
on the table. `runs/tune_grid.py` does that on the corpus — the shipped axis/shape, the shipped
`(order, slot_bits, literal, min_match)`, the shipped shift set, one field changed per encode.

## 2. What it found

```
file          shipped                        bytes    best single-parameter neighbour
text.bin      3/4/3/6  1/5/4/17             40 728    min_match 7            40 555   -173
                                                       shifts (1,6,4,17)     40 646    -82
table.csv     3/4/3/6  2/4/4/17             20 654    min_match 7            17 186  -3 468
                                                       order 4                18 129  -2 525
                                                       order 5                19 741    -913
raster.bin    3/4/3/3  1/4/5/17            112 853    order 2               112 852      -1
volume3d.bin  8/16/0/3  -                   10 513    min_match 4            10 508      -5
```

`table.csv` is the finding: a minimum match of 7 instead of the grid's 6 saves 3 468 bytes — 16.8 % —
with the same four candidates, the same literal model and the same geometry. Order 4 helps the same
file in the same way. Text gets 173 bytes from `min_match 7`. Raster has nothing: its residual is
memoryless (Part 29), so every parameter around the winner is within 40 bytes.

The mechanism is what makes it worth writing down. On this CSV the literal model is cheap — an
incrementing id, a five-digit name suffix, a cycling city index and a linear timestamp are all
predicted almost for free — while a match token costs a flag, a length and a candidate index. So a
six-byte match can be a *loss* against six predicted literals, and the encoder has no way to discover
that because no candidate in the grid carries `min_match 7` or 8. The parameter that was supposed to
protect the literal path (raising 3 to 6) was itself the thing costing bytes.

## 3. The change: a local search after the grid

`_refine` runs once per grid, on the grid's winner, after `_lz_search` has chosen it:

* candidates are the `min_match` values the winner did not carry (2, 4, 5, 7, 8) and its order
  neighbours (-1, +1);
* they are screened on the first 64 KiB of the residual — the prefix every match looks back into, so
  the prefix answer is the real answer for that span — and only the variant that wins the prefix is
  full-encoded;
* it is kept only if the full stream is smaller, so refinement can never grow the output;
* at most two rounds, and a round that wins nothing ends the search;
* a containing grid (size mode) starts from whichever candidate is already smaller, so it does not pay
  to refine a loser (it did: 89 s on `table.csv` to rediscover 17 087 from a worse start).

Nothing in the container changes. The header already carries order, candidate count, literal model,
minimum match and the shift set, so the decoder is untouched and every old file still decodes.

The measured cost is one full encode per round per grid, not six: the prefix screen is ~6 % of a full
pass. On the corpus the default grid went from 227 s of candidate encoding to 289 s (+27 %).

## 4. Measured result

`python3 moc5_rc.py lzbench --grid both`, `results/lz_results.txt`:

```
file              grid     before     after    delta
text.bin       default     40 728    40 473     -255   (-0.6 %)   3/4/3/8  shifts 1/5/4/17
table.csv      default     20 654    17 087   -3 567  (-17.3 %)   3/4/3/8  shifts 2/4/4/17
raster.bin     default    112 853   112 853        0
volume3d.bin   default     10 513    10 513        0
noise.bin      default    200 095   200 095        0
TOTAL          default    384 843   381 021   -3 822   (-1.0 %)
TOTAL             size    381 722   379 833   -1 889   (-0.5 %)
```

Search time 227 s → 289 s for the default grid, 347 s → 402 s for size mode (+39 % over the default).
Every round trip verified in the same run.

Decode moves the other way on the two files that changed: `text.bin` 0.37 → 0.26 MB/s, `table.csv`
0.37 → 0.22, corpus-wide 0.45 → 0.35. A longer minimum match means more literals and fewer copied
runs, and literals go through the C model one byte at a time. Part of that is host noise — the two
containers that did not change also read 15 % slower in this run (`raster.bin` 0.21 → 0.18,
`volume3d.bin` 1.55 → 1.49) — but the direction is real, and it is the price of the 3 822 bytes.

Size mode's whole case collapses to one file. Before refinement it bought 3 121 bytes (table.csv
1 933 + volume3d 1 188); now it buys volume3d's 1 188 and nothing else, because the default grid plus
refinement reproduces its table.csv container exactly. That is now the honest description: size mode
is a 0.3 % win on smooth volumetric data for +39 % of the search.

## 5. Where that leaves the field

Against the eight codecs of Part 27, with these containers:

```
                          total     vs MOC5
paq8px -8               330 585      -15.3 %
MOC5                    381 021            —
lpaq1 -8                381 893       +0.2 %   (MOC5 is 872 bytes smaller)
bzip2 -9                413 963       +8.6 %
xz -9e                  427 072      +12.1 %
brotli -11              431 661      +13.3 %
zstd -19                465 138      +22.1 %
zlib -9                 541 605      +42.1 %
```

So the default grid is now ahead of every codec measured except paq8px, and ahead of the deflate
pipeline by 10.0 % and of `lzma` by 10.7 %. It still wins **no class**: paq8px takes four of five
(text 62.2 % smaller than MOC5, table.csv 37×, raster +14.5 %, volume3d +59.8 %) and brotli takes the
incompressible one by 26 bytes of header.

This part closes the lpaq1 gap and does not touch paq8px, and it is worth being blunt about why: the
remaining 50 436 bytes are not a parameter-search problem. `table.csv` needs a column/record model
that predicts `id`, `name`, `city` and `ts` from their own previous values — paq8px reads 157 372
bytes down to 462, which is what "the file is a function" looks like; text needs a PPM/CM model of the
size lpaq1 has, not a residual model; raster needs an image model; volume3d needs a 3D context. Each
of those is a new model class, not a better search over this one.

## 6. Rejected alternatives

* **Put `min_match 7` and 8 in `LZ_COMBOS`.** It works, and it is the wrong shape: eight more full
  encodes per geometry for what the prefix screen finds with one, and it would not cover the order
  neighbours that also win on the CSV.
* **Search slot_bits and order exhaustively.** The sweep tried them; they are worth 0.1 % at three to
  four times the search cost.
* **Refine every candidate instead of the winner.** 24 candidates × 6 variants is the whole grid
  again, for at most the same answer.
* **Ship size mode by default.** It is +39 % search for 1 188 bytes on one file now.

## 7. Part 27 re-read with these containers (run 7)

Part 27's MOC5 column is the pre-refinement engine. Only that column and the deltas derived from it
change: the other seven codecs' 42 cells have been byte-identical in all six runs. `results/codec_compare.txt`
is run 7 (`runs/cc_run7.txt` is its log).

| class | file | MOC5 run 6 | MOC5 run 7 |
|---|---|---|---|
| text | text.bin (162 KB) | 40 728 | **40 473** |
| tabular | table.csv (157 KB) | 20 654 | **17 087** |
| raster | raster.bin (262 KB) | 112 853 | 112 853 |
| volumetric | volume3d.bin (262 KB) | 10 513 | 10 513 |
| incompressible | noise.bin (200 KB) | 200 095 | 200 095 |
| **TOTAL** | 1 043 412 B | 384 843 | **381 021** |

MOC5 is now **0.2 % smaller than lpaq1** (872 bytes), **15.3 % larger than paq8px**, and smaller than
the other five: bzip2 −8.0 %, xz −10.8 %, brotli −11.7 %, zstd −18.1 %, zlib −29.6 %. That is one
place higher than Part 27 recorded, and still no class won: paq8px takes four of five (text +62.2 %,
table.csv 37.0×, raster +14.6 %, volumetric +59.8 %) and brotli the incompressible one by 26 bytes.
The 50 436-byte deficit to paq8px is 30.8 % text (15 516 B), 33.0 % CSV (16 625), 28.4 % raster
(14 335), 7.8 % volumetric (3 934) and 26 bytes of header.

Speeds in run 7 (median of three passes; corrected by the same per-codec window ratio as Part 27):

| codec | measured enc | measured dec | corrected enc | corrected dec |
|---|---|---|---|---|
| bzip2 −9 | 19.84 | 37.18 | 20.11 | 37.68 |
| zlib −9 | 21.32 | 373.3 | 21.36 | 373.9 |
| zstd −19 | 5.722 | 1 037 | 5.615 | 1 018 |
| xz −9e | 3.122 | 85.69 | 3.139 | 86.14 |
| brotli −11 | 0.9359 | 351.7 | 0.9251 | 347.7 |
| lpaq1 −8 | 0.3661 | 0.3594 | 0.3683 | 0.3616 |
| **MOC5** | **0.2959** | **0.3738** | **0.2870** | **0.3626** |
| paq8px −8 | 0.004345 | 0.004612 | 0.004337 | 0.004604 |

MOC5 is **1.28× slower to encode than lpaq1 and at parity on decode** (1.28× / 1.00× from the corrected
columns, 1.24× / 0.96× measured), **66× faster to encode and 79× faster to decode than paq8px**, and
74× / 1 030× slower than zlib. Compared with run 6 it gained on both axes: 1.5× / 1.2× against lpaq1
became 1.28× / 1.00×, and 65× / 83× against paq8px became 66× / 79×. Decode parity is the honest
reading rather than a win — lpaq1's own row has moved 56 % across the six runs, and run 7's per-pass
spread for MOC5 was 1.4 % encode (0.2959 / 0.2923 / 0.2963) and 0.9 % decode (0.3739 / 0.3738 / 0.3706).

The run's calibration was 21.00 MB/s (zlib) and 14.74 Mops/s (Python), windows 20.42–21.66 and
13.63–15.33; MOC5's own window (21.65 / 14.84) was the calmest in the table, so its correction is
−3.0 %: 0.2959 → 0.2870 encode, 0.3738 → 0.3626 decode. The slower decode Part 31 §4 reports per file
is real for the two files whose configuration changed, and it does not survive in the corpus median,
because `raster.bin` and `volume3d.bin` are 524 KB of the 843 KB timed and neither changed.

## Verification

`python3 tests.py` — 27 tests, all pass. Two are new: refinement may only keep a smaller container and
keeps the grid's literal model (`test_refinement_never_grows_the_grid_winner`), and below `PROBE_BYTES`
there is no prefix to screen with, so the grid's answer stands
(`test_refinement_is_skipped_on_short_input`). The nested-grid invariant is still checked by
`test_size_grid_is_opt_in`, which now also asserts the size grid never ships worse than the default.

Every size in this part round-trips through `decompress_lz` on both the C and the pure-Python path
(`MOC5_NO_C=1`), and the C/Python byte-equality test over 1D and 2D geometries still passes, so the
refinement changed which configuration ships, never how a configuration is coded.

# Part 32 — the speed pass: profile, one candidate dropped, same bytes

## 1. What the profile said

`python3 -m cProfile -o /tmp/prof.out moc5_rc.py compress corpus/table.csv /tmp/t.moc5` — 79 635 191
calls in 67.2 s of profiled time (about 65 s wall on this host). The largest single entry was not the
range coder and not the ROLZ loop:

| tottime | calls | function |
| ---: | ---: | :--- |
| 23.8 s | 923 844 | `_lit2_encode` — the pure-Python literal model 2 |
| 13.4 s | 64 | `encode_lz`, its own body (the ROLZ loop) |
| 5.2 s | 2 425 154 | `_CLitEncoder.literal` — one ctypes call per literal |
| 3.6 s | 16 850 198 | `_match_len` |
| 2.9 s | 307 948 | `_lit_encode` (model 1) |
| 2.8 s | 4 272 430 | `_CLitEncoder.bit` |
| 2.2 s | 4 568 170 | `context_of` |
| 2.0 s | 8 790 326 | `RangeEncoder.bit` |
| 1.8 s | 9 854 336 | `RangeEncoder.bit_p` |
| 1.6 s | 12 | `moc5_volume.adaptive_encode` (predictor ranking) |
| 1.4 s | 7 811 466 | `_lz_hash` |

923 844 calls to `_lit2_encode` is six of the sixteen full encodes the grid was running (two literal-2
candidates × three shift sets), on a file whose winner is literal model 3. The most expensive thing in
the encoder was work whose output was thrown away.

## 2. Where the time goes

With the `spend` dict the search already carries, on the optimized tree:

| file | wall | grid candidates | refinement | probe | ranking + other |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `text.bin` | 19.2 s | 9.8 s (51 %) | 6.1 s (32 %) | 0.0 s | 3.2 s (17 %) |
| `table.csv` | 22.3 s | 11.0 s (49 %) | 8.0 s (36 %) | 0.0 s | 3.3 s (15 %) |
| `raster.bin` | 41.5 s | 29.8 s (72 %) | 7.2 s (17 %) | 0.0 s | 4.5 s (11 %) |

The six-candidate grid is ten full encodes: two with literal model 0, two with model 1, and two with
model 3 across the three shift sets. Refinement is up to two rounds of eight 64 KiB prefix encodes.
One full encode of the winning configuration is 0.84 s on `text.bin`, so the 360° sweep — the grid plus
its refinement — costs 23× a single fixed encode. Before this part it cost 54× (45.4 s).

## 3. The one candidate the grid should not have carried

Literal model 2 lost to model 3 at the same combo on every file it was ever measured on (the Part 30
table: text −4.4 %, `table.csv` −25.5 %, `volume3d` −3.9 %, `raster` −0.6 %), and the profile puts it
at 38 % of the encode. So it was measured end to end, both grids, all seven files, one run each:

| file | 8 candidates | 6 candidates | Δ bytes | time, 8 | time, 6 |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `text.bin` | 40 473 | 40 473 | 0 | 45.4 s | 19.3 s |
| `table.csv` | 17 087 | 17 087 | 0 | 48.7 s | 24.6 s |
| `raster.bin` | 112 853 | 112 853 | 0 | 154.2 s | 46.9 s |
| `volume3d.bin` | 10 513 | 10 513 | 0 | 39.1 s | 17.8 s |
| `noise.bin` | 200 095 (deflate) | same | 0 | 0.0 s | 0.0 s |
| `holdout/text2.bin` | 37 269 | 37 269 | 0 | 46.7 s | 19.0 s |
| `holdout/csv2.csv` | 34 696 | 34 696 | 0 | 42.9 s | 20.0 s |
| **total** | | | **0 bytes** | **377.0 s** | **147.6 s** (−61 %) |

`LZ_COMBOS` is now those six; `LZ_COMBOS_SIZE` still contains all twelve, so `lzbench --grid size` and
`compress --grid size` still explore literal model 2, and every container that records it still decodes.
This is a search-space cut, not a coder change: the decoder never sees the grid. It is a demotion and
not a deletion, because seven files are evidence and not proof: `LZ_COMBOS_FULL` is the original eight
with model 2 in it, `--grid full` runs it, and on `table.csv` it costs 70.8 s against 29.2 s for the
default six to ship the same 17 087-byte container. That is the same move the code already makes for
order 8, which lives only in `--grid size`. Section 8 has the prefix-screening alternative that was
measured and rejected, and the one claim in this part that was wrong.

## 4. Byte-identical fixes

Four smaller items, all of which leave the container unchanged by construction:

- **The context sweep was per candidate.** `context_of` depends only on the residual, and every
  candidate encoded that residual again — 4.6 M calls on `table.csv` to compute one file's worth of
  values. `_contexts` now fills a bytearray once per file and the encoder indexes it.
- **ctypes symbols were re-resolved per call.** `self.lib.moc5_bit` and `self.lib.moc5_lit3` are now
  bound once per coder (11 M lookups on `table.csv`).
- **`_lz_hash` was a function call per byte** (7.8 M) — inlined; it was already a single multiply.
- **The decoder** got the same two hoists and both were reverted after review (section 8); the shipped
decoder is the baseline one.

Measured alone, these are inside the noise: one full `text.bin` encode at literal 3 read 0.826 / 0.838
/ 0.911 s on the baseline and 0.817 / 0.854 / 1.005 s on the optimized tree. They are kept because they
are free and because the profile says where the calls were, not because they are a speedup.

## 5. Memory: measured, then left alone

| what | cost |
| :--- | ---: |
| slot table, `LZ_HASH_SIZE × nslots` = 1 048 576 entries | 2.2 ms per encode (0.11 %) |
| `LiteralModel3` in pure Python (only when the C core is missing) | 166 ms per encode |
| C model: `moc5_new` plus the table copy | 72 ms per encode (3.4 %) |
| RSS after import → with the slot table → with the C model | 16 → 24 → 47 MB |

The slot table is a million-entry Python list, which looks like the obvious thing to convert to
`array('i')`; at 2.2 ms against a 2.11 s encode it would buy 0.11 %, and nothing else here is large
enough to matter. The allocation that did matter was the one being repeated: the context array, per
candidate (section 4). A literal model cannot be pooled across candidates — every candidate must start
from the same counters — so that 72 ms stays.

## 6. Decode: a negative result

The same hoists were applied to `decode_lz` and they did not move it. A profile of the `raster.bin`
container: 39 % `_CLitDecoder.literal` (ctypes, one call per literal), 34 % the loop body, 11 %
`bit`. The container bytes are unchanged, so the decode A/B compares identical work:

| file | old dec | new dec | ratio |
| :--- | ---: | ---: | ---: |
| `text.bin` | 0.667 s | 0.491 s | 1.36× |
| `table.csv` | 0.813 s | 0.936 s | 0.87× |
| `raster.bin` | 1.939 s | 1.442 s | 1.34× |
| `volume3d.bin` | 0.304 s | 0.188 s | 1.62× |
| `holdout/text2.bin` | 0.690 s | 0.509 s | 1.35× |
| `holdout/csv2.csv` | 0.601 s | 0.497 s | 1.21× |
| **total** | **5.014 s** | **4.064 s** | **1.23×** |

`table.csv` getting slower on the same bytes is the tell: this is host noise on a shared 2-vCPU box, not
a decode speedup, and it is not claimed as one. Cutting decode further means moving the ROLZ structure
bits into C — the boundary crossing is what is left to win, and that is a different part.

## 7. Baseline against optimized

`python3 opt_bench.py --dir . --compare runs/baseline --repeat 1` — shipped default grid, the container
that would actually ship, decoded and compared with the input:

| file | old B | new B | Δ | old enc | new enc | speed |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `text.bin` | 40 473 | 40 473 | 0 | 59.8 s | 21.7 s | 2.75× |
| `table.csv` | 17 087 | 17 087 | 0 | 66.7 s | 37.3 s | 1.79× |
| `raster.bin` | 112 853 | 112 853 | 0 | 189.6 s | 55.9 s | 3.39× |
| `volume3d.bin` | 10 513 | 10 513 | 0 | 57.6 s | 21.0 s | 2.74× |
| `noise.bin` | 200 095 | 200 095 | 0 | 0.0 s | 0.0 s | — |
| `holdout/text2.bin` | 37 269 | 37 269 | 0 | 61.5 s | 23.3 s | 2.64× |
| `holdout/csv2.csv` | 34 696 | 34 696 | 0 | 98.9 s | 27.8 s | 3.55× |
| **total** | **452 986** | **452 986** | **0** | **534.2 s** | **187.1 s** | **2.86×** |

One repeat per file on a shared host, so per-file ratios are good to a few percent, and the baseline
column is slower than Part 31's run 7 (289 s for the five corpus files) because that run was quieter;
the same five files are 373.7 s here and 135.9 s optimized. The pair, measured back to back, is the
number this part stands behind: **2.86× faster encoding for the identical 452 986 bytes.**

## 8. Right of reply: two things this part got wrong

**The cut was not reversible in the shipped code, and it should have been.** Removing literal model 2
from `LZ_COMBOS` changed what the tool can do, on the strength of seven files. It is now demoted
rather than deleted: `LZ_COMBOS_FULL` holds the original eight, `LZ_COMBOS_SIZE` is unchanged, and
`--grid full` runs the old default end to end.

The suggested alternative was to screen model 2 on the same 64 KiB prefix `_probe_extra` and `_refine`
already use, which keeps the candidate reachable. It was measured before deciding:

| file | lit-2 prefix | lit-3 prefix | lit-2 full | lit-3 full |
| :--- | ---: | ---: | ---: | ---: |
| `text.bin` | 58 223 B (1.88 s) | 53 306 B (0.52 s) | 138 252 B (4.99 s) | 130 613 B (1.04 s) |
| `table.csv` | 33 529 B (2.06 s) | 25 726 B (0.41 s) | 73 646 B (4.95 s) | 56 706 B (1.03 s) |
| `raster.bin` | 29 563 B (2.13 s) | 29 099 B (0.47 s) | 117 443 B (8.37 s) | 116 410 B (1.64 s) |

Model 2 loses its own prefix by 1.6–8 %, so screening would skip it here anyway — but screening is
not free: there are six model-2 candidates (two combos × three shift sets), and model 2 is 4–9× slower
per byte than the C model, so six prefix encodes cost 12–13 s per file against 30–50 s for the six full
encodes they would replace. That keeps 55–72 % of the saving, not the ~95 % that was assumed when the
suggestion was first put in terms of two prefix encodes. Screening was therefore rejected on cost, and
replaced by the cheaper answer: keep the candidate in a documented opt-in grid. Both are defensible;
this one keeps the speed and removes nothing.

**The two decoder edits did not earn their code.** They measured as noise (section 6 — the corpus-wide
1.23× is `table.csv` getting *slower* on identical bytes), and the `context_of` inline was worse than
useless: it put a second copy of the context formula in the file, one that encoder and decoder have to
keep in agreement for the stream to round-trip. Both are reverted. `_contexts` now calls `context_of`
in a loop instead of restating it, which keeps the single definition and still removes the 15/16 of the
calls that made the win: a per-file sweep costs 0.04 s on a 157 KB residual (measured), against 2.5 M
calls spread over sixteen candidate encodes.

The measured lesson, for the next pass: profile-driven call removal is worth doing only where the
calls are *redundant* (the same value recomputed sixteen times), not where they are merely frequent.

---

## Part 33. Parallel search, and a front end you can point at your own file

### 1. The only part that can move to another core

After Part 32 the encode splits roughly 51 % candidate grid, 32 % refinement, 17 % predictor ranking.
The grid is the one phase that is a *batch of independent encodes*: every candidate takes the same
residual in and returns a byte string, and none reads another's result.  So that is the phase worth
parallelising, and it has to be processes rather than threads: the pure-Python coder holds the GIL, and
the C literal core takes it back for every symbol it emits, so a thread pool would schedule one core.

`_lz_search` now collects the candidates it does not already have in its cache, hands those encodes to
a `ProcessPoolExecutor`, and then runs the *unchanged* selection loop over the results in the original
order.  Only the encode moves; the winner is chosen by the same comparisons on the same blobs, so a
parallel grid returns the same container byte for byte - verified, not assumed, on `text.bin`,
`table.csv` and a 60 KB slice, sequential against `--jobs 2`.

Below `PARALLEL_MIN` the pool is skipped.  That threshold is measured, not guessed: at 70 KB two
workers came out *slower* than one (2.89 s against 2.39 s) because the hand-off and the per-child set-up
cost more than the grid saves, and at 120 KB it was already ahead.  It is set to 128 KiB.

### 2. What it buys

Shipped harness, nothing else running, one repeat per file:

| | jobs 1 | jobs 2 | speedup |
| :--- | ---: | ---: | ---: |
| `corpus/text.bin` | 33.3 s | 20.6 s | 1.62× |
| `corpus/table.csv` | 26.9 s | 21.6 s | 1.25× |
| **total** | **60.2 s** | **42.2 s** | **1.43×** |

An earlier pair taken back to back on a busier host read 1.25× (text) and 1.32× (table).  The spread
between those two runs is the honest error bar on a shared 2-vCPU box; the pair, not any single row, is
the number to trust.

Amdahl sets the ceiling: with the grid at 51 % of the encode, two cores cannot beat 1.34× on the whole
job, and refinement (32 %) plus ranking (17 %) are sequential.  The measured 1.43× on this pair is on
the far side of that ceiling, which is a reminder of how noisy one repeat per file is - the shape of the
result (a quarter to a third off the search, never a doubling) is the robust part.

Files under 128 KiB are unaffected by design: a 60 KB upload took 10.0 s with `jobs 2` against 10.0 s
with `jobs 1` (9.0 s on the second reading - noise, and no pool was started).

### 3. The front end

`serve_bench.py` is a single-file stdlib server (`ThreadingHTTPServer`, no dependencies): the page takes
a dropped file, POSTs the bytes, and the process runs the same pipeline `compress` runs, decodes the
container it would ship, compares it with the upload, and answers with packed size, ratio, encode and
decode seconds and MB/s, the winning configuration and the round-trip verdict.  It is deliberately not
part of the codec and adds nothing to it: the numbers it shows are the codec's own, for a file the
corpus does not contain.

The upload cap is 4 MiB rather than something impressive-looking, because search time is roughly 30 s
per 150 KB on the default grid: a 32 MiB upload would be an hour and a half in one request thread.  A
request whose body is shorter than its `Content-Length` is refused with a 400 - an aborted upload must
never be reported as a byte-identical round trip of a file nobody sent.

### 4. Code review of this pass, and what it caught

The audit of the two changes found nine things; all nine are fixed in the same commit:

| finding | consequence | fix |
| :--- | :--- | :--- |
| truncated upload accepted | half a file certified "byte-identical" | 400 when `len(data) != Content-Length` (verified: a client claiming 50 000 bytes and sending 5 000 gets 400) |
| `PAR_KEY` charged to every grid row | `--grid both --jobs 2` roughly doubled `enc` | per-grid bucket `(PAR_KEY, gi)`, filled through `lz_best`; measured 23 s default against 124 s size on `table.csv`, not two identical numbers |
| `search_s` filtered on `len(key) == 4` | page printed "0.00 s of candidate encodings" under `jobs 2` | counts combo, refine, probe and pool buckets: 8.82 s of a 10.73 s encode |
| `PARALLEL_MIN` at 64 KiB | just-over-threshold files got slower | 128 KiB, the measured break-even |
| `M.JOBS` mutated per request | race between request threads | `jobs` threaded as a real argument through `lz_best_file`/`lz_best`/`_lz_search` |
| pool size from an overestimate | could ask for more workers than tasks | computed from `specs`, after the cache is consulted |
| no socket timeout | a stalled client held a thread | `Handler.timeout = 120`, daemon threads, writes tolerate a closed socket |
| harness could not A/B jobs | the only measurement lived in chat | `opt_bench.py --jobs`, passed to the child as `MOC5_JOBS` |
| double `zlib.compress`, duplicated fallback logic | wasted work, two copies of a rule | one compressed blob; the fallback *selection* is still restated in `serve_bench.run` because the page reports fields the CLI does not print - noted, not hidden |

### 5. What this does not do

Refinement and ranking are still sequential, so the search is now bounded by its serial third, not by
the grid.  Worker processes are started per grid and per geometry rather than kept in a pool across the
whole file, so `jobs 2` also pays the fork cost several times per file; a persistent pool shared across
geometries is the obvious next step and is not implemented.  Nothing here changes a size: the total for
`text.bin` + `table.csv` is 57 560 bytes with one worker and with two.

### Verification

- `python3 tests.py` - 29 tests OK, including `test_parallel_search_picks_the_same_candidate`, which
  forces a pool with `PARALLEL_MIN = 1` and asserts the parallel grid returns the sequential winner.
- `opt_bench.py --files corpus/text.bin corpus/table.csv --repeat 1 --jobs 1|2` - the table in section 2;
  all four round trips ok, all sizes identical.
- `lzbench --grid both --jobs 2 corpus/table.csv` - 23 s default against 124 s size: per-grid attribution
  is separate again.
- `serve_bench.py` on port 8000 - page 200, a 60 KB upload returns `ok: true` with 16 736 packed bytes,
  a truncated body returns 400, `search_s` reports 8.82 s rather than 0.

## Part 34. One pool per file, tried and reverted, and the page seen in a browser

### 1. The change Part 33 named, made, and taken back out

Part 33 closed with the observation that worker processes are "started per grid and per geometry rather
than kept in a pool across the whole file, so `jobs 2` also pays the fork cost several times per file".
Commit `54024a0` did it in the shape described: `lz_best_file` owned a `_Pool`, threaded it through
`lz_best` and `_lz_search`, the executor was created by the first grid that actually needed one — an
input below `PARALLEL_MIN` still never forked — and it was shut down once, in a `finally`, after the last
geometry. Section 2 below is what it was measured to be worth and why it is no longer here: the working
tree has the per-grid `ProcessPoolExecutor` back, with one docstring paragraph in `_lz_search` and one in
`lz_best_file` pointing at this part.

The first thing worth measuring was how much there was to win. A two-worker executor plus one 4 KB
encode costs 0.141 s cold and 0.019 s, 0.009 s warm on this host. One grid over two geometries went from
two pools to one, so the redundant work removed is one warm pool, about 0.02 s; `--grid both` (two grids,
two geometries) went from four to one, so three, about 0.06 s warm. Against a 20–30 s file that is under
a quarter of a percent at best, before any noise is considered.

### 2. Interleaved A/B: the honest answer is a wash

`opt_bench.py --jobs 2` against a copy of the tree from `6dc8df8` (`runs/poolbase`), old and new
alternated so that host drift cannot be read as a result. `enc s` per run:

| file | per-grid pools (before) | one pool (tried) |
| :--- | :--- | :--- |
| `text.bin` | 22.7, 20.5 | 20.4, 20.5 |
| `table.csv`, old run first | 25.1, 23.3 | 26.4, 26.3 |
| `table.csv`, new run first | 26.7, 31.5 | 25.2, 31.6 |

The two `table.csv` blocks disagree in sign until the order is swapped, and that is the whole finding:
the effect is smaller than this host's drift between two runs of one build (23.3 s to 31.6 s on identical
bytes). Containers are identical byte for byte in every run; nothing here changes a size.

The first, naive A/B is worth recording, because the wrong answer is one run away: with the new build
timed first, `text.bin` read 27.4 s against the old build's 24.2 s and `table.csv` 30.0 against 27.2 — a
10 % "regression" that the interleaved runs dissolve. The build that is timed first in a back-to-back
pair is the one that pays, whatever the cause is on a shared box; the alternation is what removes it
from the question.

The shared pool was reverted. At about 0.02 s per warm pool and at most three pools fewer per file, it
saved a few hundredths of a second on a twenty-second search — below what the A/B above can resolve. The
plumbing to carry it cost roughly 60 lines in `moc5_rc.py`: a `_Pool` wrapper, a `pool` argument
threaded through `_lz_search` and `lz_best`, and a `try/finally` in `lz_best_file`. It also added a
parameter whose omission silently fell back to one pool per grid — a failure mode the five-line per-grid
executor does not have. The test that counted pools went with the code.

On a host with more cores than this one a file would be split further and the fork count would matter
more, so the idea is not refuted; it is unmeasured here. Acting on an unmeasured hypothesis at three
times the line count, in a compressor whose sizes come out identical either way, is the wrong trade.
Part 33's "NOT DONE" item is where to pick it up again if a many-core host ever shows the fork cost.

### 3. The upload page, clicked through

Part 33 shipped `serve_bench.py` and said plainly that the page itself had never been opened. It has
now, in a real browser on this chat's preview origin, both ways of giving it a file:

| path | upload | packed | ratio | encode | decode | round trip |
| :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| file chooser | 60 000 B of text | 16 736 B | 72.1 % | 8.89 s (7.28 s searching) | 0.312 s | byte-identical |
| drag and drop | 176 000 B of text | 67 B | 100.0 % | 7.20 s (3.43 s searching) | 0.133 s | byte-identical |

The 60 KB upload reproduces Part 33's figure exactly (16 736 B), through the sequential path, because
that input is below `PARALLEL_MIN`. The 176 KB drop ran with workers set to 2 and went through the
pool. Both round-trip verdicts are the codec's own. The page's `deflate -9` comparison read 16 940 B on
the first file — 1.2 % larger than the codec's container — and 502 B on the second, where the codec is
7.5× smaller than deflate on the same bytes.

One rough edge that the screenshot shows: the drop zone's estimate is a size heuristic (30 s per
150 KB) and it announced "about 34 s" for a 176 KB file that took 8.3 s, because that file is 140 KB of
one repeated line. It is labelled "about" and is not a prediction; a content-aware estimate would be a
better lie-detector than a better estimate, and is not worth the code.

### 4. `results/lz_results.txt` regenerated

That file was still run 7, taken on `6021ce9`. Its sizes were exact — Part 32 removed only candidates
that never won, so every container was byte-identical — but its `enc s` column predated the cut and its
header named the old eight-candidate default grid. It is now this run of `python3 moc5_rc.py lzbench`,
level 9, both grids, one repeat, nothing else on the host:

| | run 7 (`6021ce9`) | this run |
| :--- | ---: | ---: |
| search, default grid | 289 s | 120 s |
| search, size grid | 402 s | 317 s |
| total bench | 466.6 s | 390.8 s |

Every size in it is byte-identical to the previous file: all ten rows agree on bytes, zlib, lzma,
pred+deflate and rolz, and on the configuration, shift set, axis and shape each one chose, and all ten
round-tripped. The decode column reads about 15 % lower across the board, `raster.bin` and
`volume3d.bin` included even though this pass never touched their containers — that is the host, not a
change, and it is why the file's own note says the sizes are the part to trust.

That bench ran with one worker — the header carries no worker line, which `lzbench` prints only when
`JOBS > 1` — so the worker-pool change never applied to it and the revert cannot move a number in the
file.

### Verification

- `python3 tests.py` — 29 tests OK (11–14 s across runs here). `MOC5_NO_C=1 python3 tests.py` — 29 run,
  2 skipped, OK (15–19 s), so the pure-Python path is covered as well. The pool test of `54024a0` went
  with the code; `test_parallel_search_picks_the_same_candidate` still forces a pool with
  `PARALLEL_MIN = 1` and asserts the parallel grid returns the sequential winner byte for byte.
- `git diff 6dc8df8 -- moc5_rc.py` — two docstring paragraphs and nothing else; `git diff 6dc8df8 --
  tests.py` is empty. The working tree is the pre-`54024a0` code plus those two paragraphs.
- `opt_bench.py --jobs 2` against `runs/poolbase` (the `6dc8df8` tree), old and new alternated — the
  table in section 2; `sizes identical on every file: True`, all round trips ok.
- The upload page in a real browser on this chat's preview origin — section 3; both the file chooser and
  a synthetic `drop` event produced `byte-identical` results, and the screenshot is `runs/upload_page.png`.
- `python3 moc5_rc.py lzbench` over the corpus — section 4; 390.8 s, ten rows, ten `roundtrip=ok`.

## Part 35. Where the rest of the time goes, and refinement under a pool

### 1. The two phases Part 33 called serial, measured

Part 33 closed with "refinement and ranking stay serial (the serial third now bounds the search)". That
was true and unquantified. `runs/phase_probe.py` times `rank_predictors` by itself, then runs
`lz_best_file` with a `spend` dict: grid, refinement and probe come from buckets the codec already
fills, and the remainder is the caller's own work. Both grids, one repeat, one run per cell. This host
has two vCPU and moves by seconds between identical runs (Part 34), so read the shares, not the decimals.

| file | jobs | ranking | grid | refine | probe | total | refine | ranking |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `text.bin` | 1 | 3.3 | 11.8 | 7.9 | 17.3 | 40.3 | 19.5 % | 8.1 % |
| `table.csv` | 1 | 3.3 | 129.3 | 12.8 | 20.7 | 166.1 | 7.7 % | 2.0 % |
| `raster.bin` | 1 | 4.7 | 35.0 | 8.7 | 25.3 | 73.8 | 11.8 % | 6.4 % |
| `volume3d.bin` | 1 | 5.8 | 54.6 | 5.5 | 2.8 | 68.8 | 8.0 % | 8.4 % |
| `text.bin` | 2 | 3.7 | 9.5 | 9.2 | 17.8 | 40.5 | 22.7 % | 9.1 % |
| `table.csv` | 2 | 3.8 | 90.9 | 10.8 | 21.5 | 127.1 | 8.5 % | 3.0 % |

Refinement is the bigger of the two phases Part 33 named: 7.7–19.5 % of a file at `--jobs 1`, and its
share grows at `--jobs 2` because the grid is the part that parallelises. Ranking is 2–9 %. But the
largest serial phase in every row except `volume3d.bin` is neither of them: the 64 KiB prefix probe that
decides whether the size grid's six extra candidates are worth running costs 17–25 s, 14–17 % of
`text.bin`, `table.csv` and `raster.bin`. On `volume3d.bin` the probe rejects those extras outright
(2.8 s) and the grid is 80 % of the file.

The grid itself improves only 1.2× on `table.csv` at `--jobs 2` (129.3 to 90.9 s) and 1.4× on `text.bin`:
that is the two-core ceiling with the parent idle (the README's 1.43×), not a regression. Ranking was left
alone — twelve `deflate_pipeline` sweeps over shapes × axes, 2–9 % of a file, and halving it would need a
pool start plus pickling for at most 1.7 s here.

### 2. Refinement's screening encodes, moved into a pool

Each refinement round encodes the current winner and up to six variants on the same 64 KiB prefix, then
full-encodes only the winner. Those seven prefix encodes are independent and each costs far more than
the 0.02 s a warm pool takes to start, so `_refine` now takes the `jobs` that `lz_best` already has and
maps the round's combos through `_screen_task` over a pool of its own — one per round, not one per file,
so Part 34's verdict on a file-wide pool is not overturned. Only the prefix's contexts are pickled, not
the whole file's, and the winner's full encode stays in this process. `map` preserves submission order,
so the candidates are compared in the original order and the container is the sequential one byte for
byte.

Two rounds and four refine calls per file (two grids, two geometries) mean eight pool starts, about
0.16 s, inside the numbers below.

### 3. A/B: the phase first, then the whole file

`runs/refine_ab.py` calls `_refine` directly on the same entry, alternating serial and pool, three runs
each:

| file | serial | pool | speedup | container |
| :--- | :--- | :--- | ---: | :--- |
| `text.bin` | 3.66, 3.83, 4.00 | 2.65, 2.54, 2.90 | 1.42× | identical, 42 145 B |
| `table.csv` | 5.18, 4.55, 4.79 | 3.61, 3.06, 3.37 | 1.45× | identical, 19 019 B |

End to end, `text.bin` at `--jobs 2` from the tree before this part (`runs/refinebase`) against the new
one, alternated:

| order | before | after |
| :--- | ---: | ---: |
| old first | 51.07 s (refine 11.81 s) | 44.77 s (7.76 s) |
| new first | 37.90 s (8.80 s) | 34.88 s (5.15 s) |

All four runs ship the same two 40 473 B containers and both round-trip. The refinement bucket averages
10.3 s before and 6.5 s after; the wall averages 44.5 against 39.8 s. That wall difference is smaller than
this host's spread between identical runs (34.9 to 51.1 s), so the phase measurement is the result and the
wall is consistent with it: about 3.5 s off a 40 s `text.bin` at `--jobs 2` (8–9 %), and roughly 1.5 s off
`table.csv`, where the grid and the probe dominate.

### 4. What was kept, and what is next

The refinement pool is kept: 1.4–1.6× on the phase for about fifteen lines, one new test, and no new
parameter in the public calls (`lz_best` already carried `jobs`). It does nothing at `--jobs 1`, which is
still the default.

The prefix probe is now the largest serial phase on three of the four files, and it has the same shape
that made refinement worth parallelising — up to nineteen independent full-length encodes. This part does
not attempt it; the table here is the case for doing so next.

### Verification

- `python3 tests.py` — 30 tests OK (13.4 s), including `test_parallel_refine_picks_the_same_candidate`,
  which forces `PARALLEL_MIN = 1` and compares `lz_best` at `jobs=1` with `jobs=2` byte for byte.
- `MOC5_NO_C=1 python3 tests.py` — 30 run, 2 skipped, OK (16.6 s), so the pure-Python path covers the new
  pool too.
- `runs/phase_probe.py` — section 1; every grid in every row decoded back to its input.
- `runs/refine_ab.py` — section 3; the pooled container is identical to the serial one on both files.
- `runs/e2e_one.py` — section 3; the four whole-file runs produced identical sizes and round-tripped.

## Part 36. The lab page, connected to the engine

### 1. What was missing

The 3D lab page was static: a canvas preview of the sampled bytes, a comparison table whose MOC row
read "Waiting for actual engine integration", and GZIP/Deflate run in the browser through
`CompressionStream`. The codec is Python, so the browser cannot run it; the page needs an HTTP
endpoint, and `serve_bench.py` already had one — `POST /api/run` returns packed and unpacked size,
encode and decode seconds, the winning configuration and a round-trip verdict, from the same pipeline
`compress` ships.

Two additions made the page's own design possible:

- `GET /api/engine` returns what the engine is — name, Python version, default workers, candidate
  count per grid, whether the C literal core is loaded, the upload cap. The status pill asks it on
  load: "ENGINE CONNECTED · MOC 5.0" when it answers, "ENGINE OFFLINE" plus the reason when it does not.
- `POST /api/run?...&raw=1` returns the container itself as the body, with the measurements in
  `X-MOC-*` headers. A page that offers the compressed file as a download would otherwise have to run
  the search twice, once for the numbers and once for the bytes. `raw` absent keeps the JSON answer,
  and the container is stripped from it either way, because bytes are not JSON.

`/` now serves `lab/index.html`; `/simple` keeps the single-file card page from Part 33, and `/lab` is
an alias for `/`.

### 2. The page

The layout, CSS, drop zone, canvas and drag-and-drop are as written. The wiring: the pill and note come
from `/api/engine`; Run asks the engine first (2 workers), then runs GZIP and Deflate locally; the table
is rebuilt from all three rows; the download is the smallest container, named `.moc5` when the engine
wins; "Reconstruction" is PASS only when every codec that ran round-tripped.

One bug in the page as written: throughput divided bytes-by-milliseconds by 1048576, which is a
thousand times too small — GZIP's 60 KB in 1.2 ms would have read 0.03 MB/s instead of 49 MB/s. It is
now bytes/ms, reported as KB/s below 1 MB/s, which is where this engine lives.

### 3. Checked in a browser

Cloud browser on this chat's preview origin, `lab/index.html` served by `serve_bench.py --port 3000`,
60 000 B of `table.csv` through the file chooser:

| codec | compressed | encode | round trip |
| :--- | ---: | ---: | :--- |
| MOC 5.0 (engine, 2 workers) | 8 017 B (7.83 KB) | 7 987 ms | PASS |
| GZIP (browser) | 18 062 B (17.64 KB) | 1.20 ms | PASS |
| Deflate (browser) | 18 052 B (17.63 KB) | 1.10 ms | PASS |

The container the page offered, `sample60k.csv.moc5`, is 8 017 B and `moc5_rc.decompress_lz` returns
the 60 000 input bytes exactly. So the page's MOC row is the engine's own container, not a size
estimate: 2.2× smaller than either browser codec on this file, and about 7.5 KB/s against gzip's
~49 MB/s. Both directions belong in the record; the search is six candidate encodes plus refinement,
not a streaming coder.

### Verification

- `python3 tests.py` — 30 tests OK; no codec code changed in this part, only `serve_bench.py` and the
  page. `python3 -m py_compile serve_bench.py` is clean.
- `curl` against the running server: `/`, `/simple` and `/api/engine` 200; `POST /api/run?raw=1`
  returns 8 017 B with `X-MOC-Packed: 8017`, `X-MOC-Ok: 1`, and the body decodes to the input; the JSON
  mode returns the same numbers with no `container` key.
- The browser run above, with the browser console empty and both fetches 200. The page's 3D preview and
the validation of `moc5_lab.html` are unchanged by this part.

## Part 37. Shapes other than the sphere, measured

### 1. What the sphere is, and what it is not

The sweep lives in `moc5_volume.py`: `scan_order` lays the bytes on a grid and emits them sorted by
their projection onto an integer direction, and `candidate_directions` walks a 30° lattice of
azimuth and elevation — the sphere. Mode 0 (`perm` + deflate) ships that permutation. It is worth
saying plainly what this part confirmed: **the shipped codec is not mode 0**. `moc5_rc`'s mode 4
residualises with neighbour predictors and codes with ROLZ + literal models, and it never calls
`scan_order`.

So "try other shapes" has two possible meanings, and both were measured: the traversal curve, and
the grid the sweep runs on.

### 2. Other curves, same bytes, same deflate

`runs/shapes_probe.py` tries Morton, tiled Morton (8³ bricks), a serpentine, radial shells, a
cylindrical order and column-major against the 62-direction sphere and against plain deflate. Every
order is inverted and compared with the input, so a shape that could not round-trip would be
reported rather than measured; none failed. Sizes are exact, so one run per cell is enough.

| file | identity (deflate) | best curve | sphere best |
| :--- | ---: | ---: | ---: |
| `text.bin` | 43 920 | 56 551 (snake) | 43 920 |
| `table.csv` | 42 894 | 50 874 (snake) | 42 894 |
| `raster.bin` | 180 503 | 183 485 (snake) | 180 503 |
| `volume3d.bin` | 74 217 | 66 513 (column-major) | **63 303** (−14.7 %) |

No family beats the sphere anywhere. On `volume3d` the sphere is the only one that wins at all; on
the other three files its best direction `(0, 90)` is an axis-aligned order — the identity
permutation — which is why those rows differ by exactly zero. Morton, tiled Morton, radial and
cylindrical are worse everywhere, by 2× and more on the text files.

### 3. The grid shape the sweep runs on

The engine always lays the bytes on a cube. `runs/shapegrid_probe.py` tries all eleven
`candidate_shapes` with a coarse 14-direction sweep: the cube is best on `volume3d.bin` (63 303 B),
and on `raster.bin` its natural 512×512 image shape is the only thing that beats identity —
178 665 B against 180 503, 1.0 %. That 1 % is (a) on the only file where the sweep does not tie
identity, (b) in the mode nothing ships, and (c) unreachable without teaching `perm` a shape
parameter, since `compress` ignores `nx`/`ny` there. It is not worth a header change.

### 4. Why no shape change shipped

The decisive number is the gap to the codec. On the same four files, mode 4 ships 40 473, 17 087,
112 853 and 10 513 B — 1.09×, 2.51×, 1.58× and **6.02×** smaller than the best permutation found
here. A traversal can only help a coder that was going to compress these bytes anyway; deflate on a
reordering of them is not that coder. The sweep was already judged unproductive in Part 2 except on
genuinely volumetric data, and this part finds nothing that changes that judgement.

What would be a real shape experiment is a predictor that runs *along* a curve — a Hilbert-ordered
neighbour, say — inside mode 4, so the ROLZ path sees the curve's locality. That is a new axis type
and a new decoder path, not a reordering, and it is not attempted here.

### Verification

- `runs/shapes_probe.py` over the four corpus files — the table in section 2; every order inverted
  exactly (`ok` on every row), and the 512×512 winner re-checked separately (`inverts: True`).
- `runs/shapegrid_probe.py` over `volume3d.bin` and `raster.bin` — section 3, 11 shapes each.
- Sizes are `zlib.compress(..., 9)` on exact byte permutations, deterministic, so no repeats; the
  shipped sizes in section 4 are the ones already recorded in `results/lz_results.txt`.
- No engine code changed in this part, so `python3 tests.py` was not re-run for it; the working tree
  is the Part 35/36 tree plus this record. Raw output is `results/shapes_results.txt`.

## Part 38. Choosing a file with no native dialog, inside a sandboxed frame

### 1. The problem

The page's picker is the OS file dialog. An `<iframe sandbox>` can suppress it, and a preview panel embeds
the page that way. Measured here in Chromium: in `sandbox="allow-scripts"` a click on the drop zone
produces no chooser at all, so the page had exactly one way in — drag and drop.

### 2. The path that needs no dialog

`GET /api/samples` lists the files in `corpus/` and `holdout/`; `GET /api/samples/corpus/table.csv`
returns one of them, the first 60 000 bytes by default with `X-Sample-Total` giving the full size. The
page builds a `File` from those bytes and hands it to the same `selectFile` the picker uses, so the
canvas preview, the metrics and the benchmark are the same code. Names resolve inside those two folders
only: `corpus/../moc5_rc.py` is a 404, checked. The engine already had these files and the page could
already ask it to compress them, so this adds reach, not access.

### 3. CORS, because a sandboxed frame may have an opaque origin

`sandbox="allow-scripts"` without `allow-same-origin` gives the frame an opaque origin: even a request
to the URL that served it counts as cross-origin, and Chromium blocks the response. The API now sends
`Access-Control-Allow-Origin: *` and answers the `OPTIONS` preflight (a `Blob` body carries a
content-type that is not safelisted, so the browser asks first). Before this, the strict frame showed
`ENGINE OFFLINE` and zero samples; after it, both frames work.

### 4. Verified in both sandboxes

Headless Chromium in this VM, because the browser panel was not available in this session: Playwright in
a throwaway venv, plus the browser's shared libraries resolved from the Ubuntu index into a local prefix
(no root on this host). A host page embeds `http://127.0.0.1:3000/` in an iframe with the sandbox below,
clicks a sample chip, and runs the benchmark.

| sandbox | pill | samples | chosen | result | native picker |
| :--- | :--- | ---: | :--- | :--- | :--- |
| `allow-scripts allow-same-origin` | connected | 7 | `table.csv`, first 58.59 KB of 153.68 KB | MOC 7.83 KB PASS · GZIP 17.64 KB · DEFLATE 17.63 KB | opened |
| `allow-scripts` (opaque origin) | connected | 7 | same | MOC 7.83 KB PASS · GZIP 17.64 KB · DEFLATE 17.63 KB | **did not open** |

The second row is the case that was reported: no dialog, and the chip still loads a file and runs it.
The drop zone and the native dialog remain the first path where they work.

### Verification

- `runs/iframe_check.py` with both sandbox strings — the table above; the host page is
  `runs/embed_host.html`, both gitignored harnesses.
- `curl`: `/api/samples` lists 7 files; the 60 000-byte prefix of `corpus/table.csv` matches the file
  byte for byte (`cmp`); `corpus/../moc5_rc.py` and a missing name are 404; `/` is 200.
- This container has no system fonts, so the check reads `textContent`; `innerText` collapses to
  whitespace even though the DOM is correct. Nothing in the page depends on that.
- No codec code changed, so `python3 tests.py` was not re-run for this part.

## Part 39. The size-grid prefix probe, under a pool

### 1. What was left

Part 35 measured the phases and left the probe as the biggest serial one: 17.8 s of `text.bin`'s 40.5 s
and 21.5 s of `table.csv`'s 127.1 s at `--jobs 2` (44 % and 17 %). `_probe_extra` answers one question —
do the size grid's six extra candidates beat the default grid's winner on the first 64 KiB? — with one
encode of the base candidate and one per (extra, shift) pair: nineteen encodes of the same prefix, all
independent.

### 2. The change

`_probe_extra` now takes the `jobs` that `lz_best` already carries and maps the whole batch through
`_screen_task`, the same helper refinement uses (its docstring now says so). One pool for the probe, only
the prefix's contexts pickled, and the same single `best_extra < best_base` comparison on the same
lengths, so the verdict is the serial one. The gate is the one refinement and the grid use: `jobs` > 1
and the residual at least `PARALLEL_MIN` (128 KiB). A file below that still probes sequentially.

### 3. A/B of the phase only

`runs/probe_ab.py`, serial and pool alternated on the same input, two runs each. The probe is paid once
per file, so one call here is the whole phase.

| file | serial | pool | speedup | size grid kept |
| :--- | :--- | :--- | ---: | :--- |
| `text.bin` | 13.66, 14.17 (13.92) | 7.40, 7.30 (7.35) | 1.89× | no, both |
| `table.csv` | 18.95, 20.87 (19.91) | 9.75, 10.32 (10.04) | 1.98× | yes, both |

Same verdict in every run. That is the property that matters: the probe decides whether a 12-candidate
grid is searched at all, and a parallel version that changed the decision would change the container.

### 4. The whole file

`text.bin` at `--jobs 2`, the tree before this part (`runs/probebase`) against the new one, alternated:

| order | before | after |
| :--- | ---: | ---: |
| old first | 29.24 s (probe 14.72 s) | 24.30 s (8.27 s) |
| new first | 32.29 s (15.88 s) | 32.71 s (12.56 s) |

All four runs ship the same two 40 473 B containers and round-trip. The probe bucket averages 15.3 s
before and 10.4 s after; the wall averages 30.8 against 28.5 s, inside this host's 24–33 s spread, so the
bucket is the result: about 5 s off a 30 s `text.bin` at `--jobs 2`, where the probe is paid once.

### 5. What the phase split looks like now

`runs/phase_probe.py --jobs 2`, one run each. The host is faster today than it was for Part 35 (the grid
alone halved on `table.csv`), so compare the shares, not the totals against that part.

| file | total | grid | refine | probe | ranking | probe share |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `text.bin` | 27.0 | 7.9 | 6.4 | 8.9 | 3.7 | 33 % (was 44 %) |
| `table.csv` | 74.1 | 53.8 | 5.6 | 11.1 | 3.6 | 15 % (was 17 %) |

The probe is no longer the largest serial phase on either file: the grid is, and it is the part that is
already parallel. On `table.csv` the size grid is 53.8 s of 74.1 s, which is the Part 32 trade — twelve
candidates, literal model 2 among them — and not something this part changes.

### Verification

- `python3 tests.py` — 31 tests OK (13.0 s), including `test_parallel_probe_picks_the_same_verdict`,
  which forces `PARALLEL_MIN = 1` and compares `_probe_extra` at `jobs=1` and `jobs=2` on a two-extra
  batch.
- `MOC5_NO_C=1 python3 tests.py` — 31 run, 2 skipped, OK (16.2 s).
- `runs/probe_ab.py` — section 3; identical verdicts, containers unchanged by construction.
- `runs/e2e_one.py` / the same measurement inline (`runs/probebase`) — section 4; identical sizes and
  round trips.

## Part 40. Any file type: a fast path for packed formats

### 1. What already held

The container is exact for any bytes. The search only proposes a candidate, and the caller ships the
deflate fallback when the search loses, so a file of any type round-trips. Two gates already end the
search early: a file `incompressible` (deflate level 1 takes not one byte) runs no candidate at all
(Part 24). With real files of each kind that covers ZIP, GZIP and random bytes: 0.0 s of search, the same
fallback container.

### 2. What did not: files deflate can only shave

A PNG is already deflated, so the whole file barely shrinks. But "barely" is not "nothing": level 1 took
5.6 % of a 179 773-byte PNG, the gate let the search through, and the search spent 52.8 s to finish 1.2 %
under deflate -9. On the page that is the minutes-long wait with no result.

Ten types, one run each, `--jobs 2`, every container round-tripped:

| type | bytes | deflate -1 gain | deflate -9 + header | MOC5 | vs deflate -9 | search |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| PNG | 179 773 | 5.60 % | 172 201 | 170 050 | 1.2 % | 52.8 s |
| ZIP | 26 553 | -0.02 % | 26 569 | — | skipped | 0.0 s |
| GZIP | 25 423 | -0.06 % | 25 463 | — | skipped | 0.0 s |
| random | 200 000 | -0.04 % | 200 095 | — | skipped | 0.0 s |
| PDF (text streams) | 33 427 | 84.44 % | 4 561 | 3 440 | 24.6 % | 11.1 s |
| JSON | 125 490 | 86.00 % | 12 528 | 10 194 | 18.6 % | 39.4 s |
| text | 161 752 | 67.09 % | 43 944 | 40 473 | 7.9 % | 20.8 s |
| CSV | 157 372 | 69.92 % | 42 918 | 17 087 | 60.2 % | 70.7 s |
| raster | 262 144 | 32.81 % | 180 527 | 112 853 | 37.5 % | 39.8 s |
| volume | 262 144 | 63.51 % | 74 241 | 9 325 | 87.4 % | 35.8 s |

### 3. The change

`not_worth_searching(data)` is one zlib pass at level 1, about 30 ms on a 4 MiB file. It is true when that
pass takes less than `FAST_GAIN` (10 %) of the file. `lz_best_file(..., fast=True)` adds it to the old gate;
the default path does not call it, so no default container changes. Fast mode is `--fast` on
`moc5_rc.py compress`, `?fast=1` on `/api/run` (the reply carries `X-MOC-Skip: 1`), and a "fast mode" box on
the lab page, on by default.

### 4. What it costs and saves

The 179 773-byte PNG: 52.8 s and 170 050 B exact, against 0.03 s and 172 201 B in fast mode, which is
1.25 % larger and still 4.2 % under the PNG itself. `records.json` (86 % gain) and `text.bin` (67 %) are
unchanged: they are far above the gate, search as before, and return the same 10 194 and 40 473 bytes. No
file that compresses well takes the fast path.

### 5. What is not here

No format-specific transform. The gate reads bytes, not names: no JPEG re-coding, no PDF stream splitting,
no archive re-entry, no extension table. The roadmap in the request (media, archives, 3D, models) is one
part per row, and each part needs the measurement this one has.

### Verification

- `python3 tests.py` — 32 tests OK (16.2 s), including
  `test_fast_mode_skips_a_packed_file_and_the_default_does_not`, which forces the gate on for a 24 000-byte
  buffer with two repeats and checks that the default still searches it.
- `MOC5_NO_C=1 python3 tests.py` — 32 run, 2 skipped, OK.
- `/api/run?fast=1` with a 179 773-byte PNG — 0.03 s wall, 172 201 B, `X-MOC-Skip: 1`, decoded equal.
- Headless page, `noise.bin` sample — box on, row `MOC 5.0 (fast, search skipped)`, 58.64 KB, PASS.

## Part 41. Any size: the block stream

### 1. Why a second container

`moc5_rc.py` keeps the whole file in RAM: the page caps an upload at 4 MiB, and the search runs at about
7.5 KB/s, so 500 GB would take years. Neither limit is about the codec. `moc5_stream.py` puts the same
payloads in independent 1 MiB blocks:

    magic b"MOC5S1\n", block size, then records of (u8 tag, u32 length, body),
    then a trailer with the total byte count and the sha256 of the input

tag 0 is stored, 1 is deflate, 2 is a whole MOC 5.0 container. The writer holds one block, the reader holds
one block, and the trailer makes a truncated or damaged file fail instead of decoding half of it.

### 2. Measured here

Host: 7.8 GB disk, 3.9 GB RAM, 2 vCPU. Both files rebuilt byte-identical (`cmp`), checksum verified.

| input | packed | ratio | compress | decompress | peak RSS |
| :--- | ---: | ---: | ---: | ---: | ---: |
| 1 075 003 792 B, `corpus/text.bin` x6646 | 289 043 640 | 73.1 % | 33.3 s, 32.3 MB/s | 4.6 s, 232 MB/s | 22–25 MiB |
| 536 870 912 B, `/dev/urandom` | 536 873 532 | -0.0 % | 11.6 s, 46.4 MB/s | 0.6 s, 951 MB/s | 24 MiB |

The random file is stored, so its 46.4 MB/s is the disk and memcpy path; the text file is deflate level 6.
The search is not in either number: `--codec moc5` is available for blocks up to 256 KiB and is off by
default, because a search per block would put a 500 GB file out of reach.

### 3. What 500 GB costs, extrapolated

At these rates: text-like data 500 GB -> about 135 GB out, 4.3 h to compress and 36 min to rebuild at
232 MB/s; random data 3.0 h to compress. This is arithmetic from the two rows above, not a measurement: the
file would need 500 GB of disk and no disk here has it, so 1 GiB is the largest size actually run.

### 4. What is not here yet

- ~~The lab page still caps at 4 MiB.~~ Done in Part 44: above 4 MiB the page now sends 4 MiB slices to
  `/api/upload`, compresses the upload block by block, and streams the container back from `/api/download`.
- No parallel block workers. On two vCPUs with deflate at 32 MB/s the disk and one core are the limit, so
  a pool would need measuring before it ships.
- Sizes past 4 GiB are handled by construction (u64 counters, sequential reads) but not measured.

### 5. Against ZIP, GZIP and Brotli

Same files, same machine. ZIP is deflate level 9 in a single-member archive, GZIP is zlib level 9, Brotli
is quality 11 (module 1.2.1), MOC5 is the whole-file container with the search at `--jobs 2`. Percentages
are of the original size.

| file | bytes | GZIP 9 | ZIP 9 | Brotli 11 | MOC5 | winner |
| :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| volume3d | 262 144 | 74 229 (71.7 %) | 74 317 (71.6 %) | 31 747 (87.9 %) | 10 513 (96.0 %) | MOC5, 66.9 % under Brotli |
| raster | 262 144 | 180 515 (31.1 %) | 180 603 (31.1 %) | 148 342 (43.4 %) | 112 853 (56.9 %) | MOC5, 23.9 % under Brotli |
| table.csv | 157 372 | 42 906 (72.7 %) | 42 994 (72.7 %) | 14 599 (90.7 %) | 17 087 (89.1 %) | Brotli, 14.6 % under MOC5 |
| text | 161 752 | 43 932 (72.8 %) | 44 020 (72.8 %) | 36 968 (77.1 %) | 40 473 (75.0 %) | Brotli, 8.7 % |
| JSON | 125 490 | 12 516 (90.0 %) | 12 604 (90.0 %) | 8 356 (93.3 %) | 10 194 (91.9 %) | Brotli, 18.0 % |
| PDF (text) | 33 427 | 4 549 (86.4 %) | 4 637 (86.1 %) | 2 340 (93.0 %) | 3 440 (89.7 %) | Brotli, 32.0 % |
| PNG | 179 773 | 172 189 (4.2 %) | 172 277 (4.2 %) | 166 167 (7.6 %) | 170 050 (5.4 %) | Brotli, 2.3 % |
| ZIP | 26 553 | 26 557 | 26 645 | 26 479 | 26 569 | all within 0.3 % |
| GZIP | 25 423 | 25 451 | 25 539 | 25 427 | 25 463 | all within 0.2 % |
| random | 200 000 | 200 083 | 200 171 | 200 005 | 200 095 | nothing compresses |

MOC5 wins where its geometry, residual and literal model are aimed: volume data (96.0 % against 87.9 %)
and the photo-like raster (56.9 % against 43.4 %). Brotli's static dictionary and long-range match finder
beat it on text, JSON and PDF, where MOC5 gets 75.0, 91.9 and 89.7 %. ZIP and GZIP are the same deflate
codec with different framing, so the two columns differ only by the archive overhead. On data that is
already packed, all four are within a few hundred bytes.

Speed, measured for the same two files (`text.bin`, `volume3d.bin`): GZIP 9 runs at 7.2 and 42.9 MB/s,
Brotli 11 at 0.71 and 0.78 MB/s, the MOC5 stream (deflate 6, 1 MiB blocks) at 32.3 MB/s on the 1 GiB text
file, and the MOC5 search at about 7.5 KB/s. Brotli quality 11 buys its size with time, the same trade the
MOC5 search makes.

### Verification

- `python3 tests.py` — 36 tests OK (16.6 s), including four stream tests: block-boundary sizes 0, 1, B-1,
  B, B+1, 3B+7; stored blocks for random data; `--codec moc5` never larger than deflate; and a truncated
  file plus one flipped byte both rejected.
- `MOC5_NO_C=1 python3 tests.py` — 36 run, 2 skipped, OK.
- The two rows in section 2: CLI run with `cmp` and the trailer checksum.

## Part 42. The three routes to first place

### 1. Where this starts

Part 41's chart gave Brotli 19 points, MOC5 16 and GZIP 7 on seven files. Three routes were named: ship
the best of both codecs, improve MOC5's model for text, and test more 3D data. All three are done here;
two of them ship and one is a measured negative.

### 2. Route 1: Brotli as one more candidate (shipped)

Container mode 5 is a bare Brotli payload, quality 11, behind the same 24-byte header. `brotli_blob()`
builds it; `compress_lz`, the CLI and `serve_bench.run` keep the smallest of the search's winner, the
definede fallback and this blob; `decompress_lz` reads the mode and hands the payload to Brotli. The
module is optional: without it nothing changes and a mode 5 file reports that Brotli is missing.

| file | MOC5 search | Brotli 11 | container | container vs Brotli |
| :--- | ---: | ---: | ---: | ---: |
| volume3d | 10 513 | 31 747 | **10 513** | MOC5 wins by 66.9 % |
| slices.bin (uint16) | 295 857 | 349 507 | **295 857** | MOC5 wins by 15.4 % |
| voxels.bin | 12 637 | 16 575 | **12 637** | MOC5 wins by 23.8 % |
| raster | 112 853 | 148 342 | **112 853** | MOC5 wins by 23.9 % |
| text | 40 473 | 36 968 | 36 992 | +24 B (+0.07 %) |
| CSV | 17 087 | 14 599 | 14 623 | +24 B (+0.16 %) |
| JSON | 10 194 | 8 356 | 8 380 | +24 B (+0.29 %) |
| PDF (text) | 3 440 | 2 340 | 2 364 | +24 B (+1.03 %) |
| PNG | 170 050 | 166 167 | 166 191 | +24 B (+0.01 %) |
| mesh.obj | 19 075 | 18 911 | 18 935 | +24 B (+0.13 %) |
| cloud.ply | 230 682 | 227 276 | 227 300 | +24 B (+0.01 %) |
| points.las | 152 418 | 139 805 | 139 829 | +24 B (+0.02 %) |

The +24 bytes is the container header and nothing else: where Brotli wins, the container carries Brotli's
own payload. So MOC5 is no longer beaten by more than its framing on any file — four outright wins
(10.5 KB against 31.7 KB is the largest) and eight ties decided by one header. Through the server, a
60 000-byte text sample came back as 14 692 B, mode 5, decoded equal.

The cost is real: every encode that reaches the comparison now pays Brotli quality 11, about 0.7 MB/s on
this host. Fast mode still skips the search on packed files, but the Brotli pass runs on them too.

### 3. Route 3: a 3D test set (new measurements)

Five deterministic files (`corpus3d/make3d.py`, 1.84 MB total), each measured with the whole-file search at
`--jobs 2`, Brotli 11 and GZIP 9; every container round-tripped.

| file | bytes | MOC5 | Brotli 11 | GZIP 9 | winner |
| :--- | ---: | ---: | ---: | ---: | :--- |
| voxels.bin | 262 144 | **12 637** | 16 575 | 35 268 | MOC5, 23.8 % |
| slices.bin | 884 736 | **295 857** | 349 507 | 441 802 | MOC5, 15.4 % |
| points.las | 249 227 | 152 418 | **139 805** | 180 284 | Brotli, 8.3 % |
| cloud.ply (float32) | 252 119 | 230 682 | **227 276** | 232 998 | Brotli, 1.5 % |
| mesh.obj (ASCII) | 192 363 | 19 075 | **18 911** | 40 602 | Brotli, 0.9 % |

The pattern: voxel grids and uint16 volumes favour MOC5; ASCII meshes, float point clouds and integer
point records favour Brotli. GZIP wins none of the five. These are synthetic files, so they say what these
formats do, not what a real scanner produces.

### 4. Route 2: the model experiment (neutral)

Three measurements, all on `corpus/text.bin` and `records.json`, all round-tripped:

- All three shipped grids return the same 40 473 B on text; the size grid makes `table.csv` worse
  (18 706 against 17 087). More candidates are not the answer.
- Six extra arms with `slot_bits` 3 (eight candidate matches per context instead of four) at orders 3 and
  8 and literal models 0, 1, 2, 3 win nothing: text stays 40 473 and JSON stays 10 194, and the winner is
  still the shipped `(3, 2, 3, 8)` refinement. The extra encodes cost 3 s on text.
- On the raw geometry, literal model 3 beats model 2 (42 122 against 43 648 B), but both lose to the
  shipped pipeline's 40 473, so that is a fact about the arms, not a route to a smaller file.

Conclusion: the 9.5 % text gap and the 47 % PDF gap are not search effort or mixer width. Brotli's static
dictionary and its long-range match finder are the difference. That is a research project with an unknown
outcome, not a tuning change, and this part does not claim it.

### 5. The chart now

With mode 5 in the container, on the twelve files measured: four outright wins for MOC5 (volume, slices,
voxels, raster), eight files where Brotli's payload ships inside the container and the container is 24
bytes larger, and no file where any codec beats the container by more than that header. Brotli still wins
a strict size ranking on those eight by 0.01–1.03 %, so the honest summary is "level with Brotli on text-like
data, ahead on geometric data", not "first everywhere".

### Verification

- `python3 tests.py` — 38 tests OK (18.8 s), including two new ones: mode 5 round-trips, and the container
  is never larger than `Brotli + 24`.
- `MOC5_NO_C=1 python3 tests.py` — 38 run, 2 skipped, OK.
- The 12 rows in section 2: sizes from the same session as Parts 40–41, all round-tripped.
- `/api/run?fast=1` with a 60 000-byte text sample: 14 692 B, mode 5, `X-MOC-Ok: 1`.
- The 3D rows in section 3: `results/threed_results.txt`.

## Part 43. One container chooser for both CLIs

Problem: after Part 42, `moc5_rc.py compress` shipped the smallest of search, deflate and Brotli, while
`moc5_volume.py compress` still shipped the smallest of its volumetric blob and deflate. On the same file
the two commands could write different containers, and the older one never chose Brotli.

Change: the choice now lives in one function, `moc5_volume.pick_container(data, search, level)`. It
returns `(blob, tag)` with `tag` in `"search" | "deflate" | "brotli"`, and the smallest of those three
candidates wins; Brotli is a candidate only when its module is installed. Both CLIs call it, and so does
`serve_bench.run`, so the lab page makes the same choice. The Brotli builder and decoder moved to
`moc5_volume.py` with it; `moc5_rc` imports them, so there is one builder and one decoder, not two.

Measured, same session, both commands on the same file:

| file | bytes | `moc5_volume.py compress` | `moc5_rc.py compress` | mode |
| --- | --- | --- | --- | --- |
| corpus/text.bin | 161 752 | 36 992 | 36 992 | 5 (Brotli) |
| corpus/table.csv | 157 372 | 14 623 | 14 623 | 5 (Brotli) |
| corpus/volume3d.bin | 262 144 | 29 296 | 10 513 | 1 / 4 |

The two containers are byte-identical where both lose to Brotli (text, CSV). Where a volumetric or ROLZ
container is smaller, the two commands still differ, because their searches are different: that was always
true and is not a container choice. Every blob in the table round-trips.

Side effects, all intended:

- `moc5_volume.decompress` now reads mode 5, and hands modes 3 and 4 to `moc5_rc.decompress_lz`, so either
  CLI can decode what the other writes. Before this, `moc5_volume.py decompress` failed on a ROLZ file
  with a zlib error.
- Fast mode on the lab page also pays for Brotli now: a 20 000-byte text sample returns the same 5 598
  bytes with `?fast=1` and without it, mode 5, round-tripped.
- `moc5_volume.py compress` prints the container it chose: `[brotli]`, `[deflate]` or `[volumetric]`.

Tests: 40 (2 new). `test_both_cli_paths_call_the_shared_chooser` asserts that `compress` in both modules
go through `pick_container` and that the result round-trips. Cross-decode was measured too: the five corpus
files, packed by each CLI and unpacked by each CLI, are 20 of 20 byte-identical round-trips. `test_chooser_ships_the_smallest_of_three_
candidates` asserts the rule directly, with or without Brotli installed.

## Part 44. Large files in the browser: chunked upload, block stream, streamed download

Part 41 gave the engine a block stream, but the lab page still read the whole file into an
`ArrayBuffer` and posted it to `/api/run`, which refuses anything over 4 MiB. So big files worked only
from the command line. This part adds the browser path.

### 1. Three endpoints

    POST /api/upload?sid=<32 hex>&last=0|1   body: one slice, appended to <sid>.part
    POST /api/stream?sid=<32 hex>&name=...   compress that upload, reply JSON
    GET  /api/download?sid=<32 hex>&name=... stream the container to the client

The page sends 4 MiB slices and shows the uploaded count. `/api/stream` runs
`moc5_stream.compress_stream` with 1 MiB blocks and deflate level 6 per block, decodes the result with
`moc5_stream.decompress_stream` — whose trailer hash covers the input — and answers with the sizes, the
encode and verify seconds, the block counts and a download link. The download sends the file in 256 KiB
writes with `Content-Length` and `Content-Disposition`, so the browser shows its own progress and writes
straight to disk.

The 4 MiB search path is unchanged and the page keeps it for small files, where the search wins on size.
Above 4 MiB the page switches to the block stream, reads only the first MiB for the 3D preview, and
skips the browser GZIP/Deflate rows, because a tab would hold the file twice.

### 2. Limits, stated on the page

- 2 GiB per upload: this host has about 7 GB of scratch disk, so a higher cap would fail on the disk, not
  in the codec. The page prints the cap from `/api/engine`.
- One 8 MiB slice per request at most (`CHUNK_MAX`), one 1 MiB block in RAM.
- The upload id must be 32 lowercase hex characters and the download name is reduced to `[A-Za-z0-9._-]`,
  so a client cannot name a file outside `runs/uploads/`.
- Finished containers and abandoned uploads are deleted after an hour; `clean_uploads()` runs at startup
  and at the start of each upload and stream request.
- The download link stays usable for that hour, so a blocked or cancelled download can be started again.

### 3. Measured

64 MiB of `corpus/text.bin` repeated (`67 108 864 B`), 16 slices of 4 MiB, through the running server:

| step | result |
| :--- | :--- |
| chunked upload | 67 108 864 B in 16 slices, 0.1 s (loopback) |
| block stream | 18 044 002 B (73.1 % smaller), 64 blocks, all deflate, 3.8 s encode (17.7 MB/s) |
| verify | `decompress_stream` 0.5 s, trailer hash ok |
| download | HTTP 200, `Content-Length` 18 044 002, all bytes received |
| round trip | decoded file equal to the input, byte for byte |

The same path in Chromium through the preview proxy, with a 6 291 456-byte file selected in the file
input and Run clicked:

- status line: `Done: 6.00 MB → 1.61 MB in 0.2 s, round trip checked`
- table: `MOC 5.0 block stream` 1.61 MB, 213 ms, PASS; GZIP/Deflate marked not run, as designed
- the page fetched the download link: HTTP 200, 1 691 446 bytes, magic `MOC5S1\n`,
  `attachment; filename="big6.bin.moc5s"`; a second fetch of the same link also 200 with the same size
- the automatic download fired in the browser with the file name `big6.bin.moc5s`

The 4 MiB path still works through the same page and server: a 60 000-byte text sample returned 14 692 B,
`brotli q11`, `X-MOC-Ok: 1`.

### Verification

- `python3 tests.py` — 43 tests, OK (31 s here), three of them new in `UploadStreamApiTests`, which start
the real handler on port 0 and speak HTTP: a 3 MiB upload in two slices, the block stream, the download,
a decode of the downloaded bytes back to the input, a second download of the same link, bad ids refused,
and a stream request with no upload answered 404.
- The table above is one run each of the live server and the browser; sizes depend on the file, so they
  are recorded, not asserted.
- `MOC5_NO_C=1 python3 tests.py` was not re-run for this part: no codec file changed, only `serve_bench.py`,
  the lab page, the tests and the docs.

## Part 45. The public page: Omni's Core on a Cloudflare site

The lab page needs the Python engine for the search, and a Site runs Workers, not Python. So the
published page is a browser-only build: it writes the same `MOC5S1` container with the browser's own
deflate, checks the rebuilt bytes, and says on the page that the search is not there.

### 1. What is deployed

    site/worker.js            export default { fetch: (req, env) => env.ASSETS.fetch(req) }
    site/public/index.html    the page: drop zone, 3D preview, one result table
    site/public/stream.js     container writer, decoder, incremental SHA-256
    site/manifest.json        entrypoint, one esm module, assetsDirectory "public"

`stream.js` writes magic `MOC5S1\n`, a u32 block size, records of `tag | u32 length | body`
(tag 1 zlib deflate, tag 0 stored) and the `0xFF` trailer with the input length and its SHA-256, and it
reads the same layout back. The hash is computed block by block, so neither the input nor the container
is held in memory whole. `deflate` and `inflate` are `CompressionStream("deflate")`, which builds the
zlib stream `zlib.decompress` reads, so the Python CLI decodes what the page writes.

### 2. What the page does not do

- No search: no Brotli, no volume container, no `/api/run`. The page's note says so, and points at
  `python3 moc5_stream.py decompress` to check a container.
- No upload: the file never leaves the tab.
- The page stops at 512 MiB (`SOFT_MAX`): the tab holds the input, the container and the download copy.
- The deflate level is the browser's choice; `moc5_stream.py` uses zlib level 6. Sizes are close, not
  identical.

### 3. Measured

Through the production URL in Chromium, on the page's own chips:

| input | container | blocks | time | table |
| :--- | :--- | :--- | :--- | :--- |
| text, 3 145 728 B | 9 460 B (9.24 KB, 99.7 % smaller) | 4 deflate | 61-64 ms | PASS, GZIP 9.01 KB, Deflate 9.00 KB |
| random, 2 097 152 B | 2 097 222 B | 2 stored | 101 ms | PASS, GZIP and Deflate also 2.00 MB |

The text download came back as `sample.txt.moc5s`, 9 460 bytes, magic `MOC5S1\n`, last trailer byte
`0xFF`. The random container is 70 bytes over the input: 15-byte header, 5 bytes per record, 45-byte
trailer.

`node site/check_stream.mjs`:

- SHA-256 agrees with `node:crypto` at 0, 1, 55, 56, 57, 63, 64, 65, 119, 120, 1000 and 100 000 bytes,
  both one-shot and fed in odd chunks.
- text 3 430 000 B → 10 334 B in 4 deflate blocks; random 2 097 152 B → 2 097 222 B in 2 stored blocks;
  both verify, and a container with one flipped byte is rejected.
- both containers were rebuilt by `python3 moc5_stream.py decompress` and `cmp` reported identical.

### 4. Saving the result

The first build had only a download link. The page now has a Save button that names the file
(`<input>.moc5s`) and its size. It calls `showSaveFilePicker` where the browser has it, so the user picks
the folder and the page writes the blob through `createWritable`; a cancel leaves the result in place.
Where the picker is missing or blocked (Firefox, Safari, a sandboxed frame), it falls back to an
`<a download>` click and says to look in the downloads folder. The blob stays in the tab until Reset or
another run.

### Verification

- Chromium on the preview and on production: the button read `Save sample.txt.moc5s (9.24 KB)`; with a
  stubbed picker the write received the name `sample.txt.moc5s` and 9 460 bytes; with the picker removed
  the browser fired a download with the same name.
- Not checked: a real save dialog (the picker was stubbed in the test), Firefox or Safari, and a save of
  a large container.
- `sites inspect` on production: `deployed_at 2026-12-09T18:44:24Z`, `published: true`.
- Chromium on the production URL: the text chip and the random chip both ran, both PASS, the download
  link held a real `MOC5S1` stream.
- Not checked: Safari or Firefox, a file near the 512 MiB cap, a file picked from the native dialog
  (the chips were used), and the visitor's own download to disk — the tab fetched the `blob:` link
  instead of saving it.

## Part 46. The real codec in the browser: Pyodide

The site ran the browser's deflate, so its MOC row was deflate plus framing and read as "the same or
bigger". This part runs the engine itself in the tab.

### 1. What runs

- Pyodide 0.26.4 (CPython 3.12) in a Web Worker, from the jsDelivr CDN.
- The same `moc5_rc.py` and `moc5_volume.py`, copied into the site by `site/sync_py.py`, plus
  `site/public/py/engine.py`, which makes the calls `serve_bench.run` makes: `lz_best_file` on the default
  grid, then `pick_container` with deflate and Brotli.
- The C literal core is left out on purpose: it only changes speed. With and without it,
  `corpus/text.bin` gives the same 36 992 bytes and `cmp` says identical.
- Packages: `brotli` and `lzma`. Pyodide unvendors `lzma`, and `moc5_rc` imports it, so without it the
  engine fails to import.

### 2. The cap, and why it is 32 KB

Measured in Chromium on the preview: 16 KB of `table.csv` took 21.8 s against 2.6 s in CPython here
(8.4×), and 157 KB did not finish in 400 s. So the page runs the engine up to 32 KB (about 45 s) and the
block stream above that. The page prints the estimate before the search starts and counts the seconds
while it runs.

### 3. The numbers match

| input | browser | engine (CPython) |
| :--- | :--- | :--- |
| 16 KB of `table.csv` | 1 960 B, sha256 `af85c4fa…` | 1 960 B, sha256 `af85c4fa…` |
| 24 KB text chip | 86 B, PASS | 86 B |
| 40 KB of `table.csv` | block stream, 12.19 KB | not the engine path |

The 16 KB container is byte-identical, not just the same size.

### Verification

- Chromium on the preview: the 16 KB file's container hash equals the Python engine's; the 24 KB chip
  and the 40 KB file both PASS; the 40 KB file took the block stream, as designed.
- `python3 site/sync_py.py --check` — the site copies are current.
- Production URL, same 16 KB file: 1 960 B, 22.9 s, same sha256.
- Not checked: Firefox or Safari, and the first load on a slow connection.

## Part 47 — the engine path at its 32 KB cap

The cap is the worst case for the tab: the full search, the most bytes it will take. A file of exactly
32 768 B (the first 32 KB of `corpus/table.csv`) takes the engine path, because the page tests
`file.size <= ENGINE_LIMIT`.

| Path | Result | Time |
| :--- | :--- | :--- |
| Chromium, published site | 3 409 B, sha256 `f56df9f7…` | 42.0 s engine, 44 s wall |
| CPython engine | 3 409 B, sha256 `f56df9f7…` | 4.7 s |

The container is byte-identical, so the search holds at its limit. The row read 3.33 KB, PASS, 89.6 %
saved, 0.8 KB/s; gzip took 9.69 KB and deflate 9.68 KB. The Save button wrote 3 409 B with the same
sha256. The estimate said 45 s and the run took 42.0 s, so the 1.4 s per KB estimate is close.

### Verification

- Production URL, Chrome, file set with the input element: `MOC 5.0 (engine, brotli) 3.33 KB 41995 ms`
  and PASS; the stubbed save picker got 3 409 B, sha256 equal to the CPython container.
- Screenshot: `runs/site_cap32k.png` (gitignored).
- Not checked: the same file in Firefox or Safari.

## Part 48 — the filters that beat Brotli, and the six files it still owns

The ask: beat Brotli on everything. The honest answer after measuring: five of eleven files, three of them
by a wide margin, and on the other six the container is Brotli's own payload plus the header. Nothing in
the measurement set ends up larger than Brotli apart from that framing.

### What changed

Container mode 7 is a reversible filter followed by one backend. The header carries the filter and the
backend; the payload is a single backend stream.

| filter | reversible transform | wins on |
| :--- | :--- | :--- |
| raw | none | files where LZMA alone beats Brotli (`slices.bin`) |
| delta | each byte against the one before it | rasters, voxel grids, volumes |
| columns | rows split on `,`, grouped by column, each row's field count and each field's length as varints | tables |

Backends are Brotli quality 11, lgwin 24 (smallest of MODE_GENERIC, MODE_TEXT, MODE_FONT on files up to
1 MiB; the mode is an encoder hint, so decoding needs nothing) and LZMA in an xz container at preset
9 | PRESET_EXTREME. `pick_container` tries the plain candidates first, then raw, delta and columns with
both backends, for files up to 4 MiB. The smallest blob ships, so nothing can grow.

### The numbers

Brotli is the bare payload at quality 11, lgwin 24. MOC5 is the container (24 B header included). Every
container round-tripped. Full table and the losing alternatives: `results/brotli_chase.txt`.

| file | bytes | Brotli 11 | MOC5 | candidate | against Brotli |
| :--- | ---: | ---: | ---: | :--- | ---: |
| volume3d.bin | 262 144 | 31 747 | **5 048** | delta+lzma | −84.1 % |
| table.csv | 157 372 | 14 599 | **7 608** | columns+lzma | −47.9 % |
| raster.bin | 262 144 | 148 342 | **111 555** | delta+brotli | −24.8 % |
| voxels.bin | 262 144 | 16 575 | **14 082** | delta+brotli | −15.0 % |
| slices.bin | 884 736 | 349 507 | **302 188** | raw+lzma | −13.5 % |
| text.bin | 161 752 | 36 968 | 36 979 | brotli | +11 B |
| cloud.ply | 252 119 | 227 276 | 227 300 | brotli | +24 B |
| points.las | 249 227 | 139 805 | 139 829 | brotli | +24 B |
| mesh.obj | 192 363 | 18 911 | 18 935 | brotli | +24 B |
| make3d.py | 5 166 | 1 768 | 1 792 | brotli | +24 B |
| noise.bin | 200 000 | 200 005 | 200 029 | brotli | +24 B |
| **total** | 2 539 089 | 1 185 503 | **1 065 345** | | −10.1 % |

Five wins, six losses, and the six losses are all the header: where Brotli wins, the container carries
Brotli's payload and nothing else. Noise cannot be won at all — an incompressible file ends at its own
size plus each codec's framing, and Brotli's framing is smaller than any container header.

### What was tried and lost

| attempt | result |
| :--- | :--- |
| Brotli MODE_TEXT / MODE_FONT | wins 13 B on text and 186 B on table; those two ship. Raster 147 619, worse than the delta |
| byte-plane split, 2 and 4 planes | text 60 187, table 20 636, raster 153 493 |
| delta by stride 2, 3, 4, 8, 16, 20, 34 | cloud.ply best 234 248, points.las 172 640, mesh.obj 23 308 — all worse than raw |
| Paeth 2-D predictor, widths 256/512/1024 | raster 113 834 at the best width; the plain delta gives 111 555 |
| LZMA's built-in delta filter, dist 1–128 | raster 117 960; volume 5 024 at dist 1, which is why delta+lzma ships |
| LZMA lc=0, pb=0 | text 39 288, table 17 004 |
| word substitution, top 64/128/200 identifiers | 37 446 / 37 169 / 36 976 — the dictionary costs what the substitution saves |
| case-bit split | text 40 324 |
| MOC5's own search on text | 40 473 |

So text (a 161 KB slice of Python source) stays Brotli's by 11 bytes, and it is the one class where a win
would need a better model, not a better filter. Brotli's static dictionary and long-range match finder
are the difference, as Part 43 concluded.

### Cost

The comparison is heavier: one Brotli pass per mode (up to 1 MiB), then LZMA on raw, delta and columns.
`pick_container` alone takes 0.34–2.4 s per corpus file and 14 s on the 884 KB slice, against about
0.1–0.4 s before. The search still dominates: table.csv 36 s end to end, raster 70 s, text 33 s.

### Verification

- `python3 tests.py` — 48 tests, OK, including seven new ones: delta round-trip on all 256 byte values,
  columns exact on a trailing newline, CRLF, an uneven row, an empty line and binary fields, both
  backends round-tripping through `decompress_lz`, columns refusing non-tables, and a table shipping
  smaller than bare Brotli.
- `python3 moc5_rc.py compress corpus/table.csv` → 7 608 B, `[columns+lzma]`; `decompress` rebuilds the
  input, `cmp` equal.
- Published site, 16 KB of `table.csv`: `MOC 5.0 (engine, columns+lzma) 1.50 KB 21715 ms PASS`, saved
  container 1 532 B, sha256 `de6b7834…` — the same hash as CPython on the same file. So mode 7 decodes
  inside Pyodide as well.
- Every row of the table above round-tripped in the measurement run.
- Not checked: mode 7 on files above 4 MiB (the block stream handles those), and the browsers other than
  Chromium.

## Part 49 — the Brotli and filtered decoders are bounded too

The hardening branch bounded the deflate path and left the other two decoders reading their whole payload
before they compared it with the header. Two functions close that: `lzma_bounded` passes `max_length` to
`LZMADecompressor` and fails when the stream is not finished at that point, and `brotli_bounded` feeds the
payload through `brotli.Decompressor` in 1 KiB chunks and checks the output after each one, because the
binding has no max-length argument. `brotli_decode` (mode 5) and `filtered_decode` (mode 7) both call them,
with the declared length as the limit; the columns filter gets `2n + 1024`, because its stream carries a
length byte per field and a count per row and so can pass `n`. A forged header that declares 1 KB and
carries a 50 MB bomb now raises `ValueError` in both modes instead of allocating.

### Verification

- `python3 tests.py` — 56 tests, OK. Two are new in `HostileInputTests`: a Brotli bomb behind a mode 5
  header that declares 1 KB, and a mode 7 bomb for each backend, with the honest container decoding on the
  same run.
- `python3 site/sync_py.py` — the site copies of `moc5_volume.py` carry the bound as well.

## Part 50 — 200 GB: one container refuses, the block stream carries it

A 200 GB file cannot be one container. The header holds the length in 32 bits, and the decoder already
refused anything over `MAX_DECLARED` (1 GiB), but the writer did not say so: it reached `struct.error` or
allocated until the host gave up. `moc5_volume.check_input_size` now refuses such an input with a
`ValueError` that names the way out, and `pick_container` calls it, so every CLI path hits it.

The block stream is the answer, and it was already 64-bit clean: `u32` per block, `u64` total in the
trailer, one block in RAM. What was missing for a run measured in hours was a sign of life, so
`moc5_stream.py` prints a progress line to stderr every 10 s (bytes, MB/s, time left); stdout stays one
summary line. A block larger than the 1 GiB decoder bound is refused.

Measured here with a sparse 5 GiB file (5 368 709 120 B), 1 280 blocks of 4 MiB:

| step | size | time | rate | peak RSS |
|---|---|---|---|---|
| compress | 5 368 709 120 -> 5 236 540 B | 23.3 s | 230 MB/s | 29 MiB |
| decompress | 5 236 540 -> 5 368 709 120 B | 18.7 s | 287 MB/s | 33 MiB |
| compare | `cmp` equal, trailer sha256 ok | — | — | — |

That is past the 4 GiB mark where a 32-bit length would break, at 33 MiB of memory. A 200 GB file is
about 14 minutes of compress and 19 minutes of decode at that rate by arithmetic; it is an estimate, not
a measurement. Nothing in the format stops it: 200 GB is 200 000 blocks of 1 MiB and 1 MB of framing.

The page had the real limit. It stopped at 512 MiB because it kept the input, the container and the
download copy in the tab. Above 16 MiB the page now asks where to write, then streams the container to
that file block by block (1 MiB up to 256 MiB, 4 MiB above), and verifies by reading the written file back
and hashing it. The tab holds one block and one hash state, so the input size stops at the disk, not the
heap: 200 GB needs 200 GB free and about two hours. Browsers without the file-save API (Firefox, Safari)
keep the old path and the 512 MiB stop.

### Verification

- `python3 tests.py` — 60 tests, OK. Four are new in `LargeInputTests`: the 1 GiB and 200 GB inputs are
  refused with the stream named, the 1 GiB limit itself is accepted, the trailer holds 200 GB, an
  oversized block is refused, and `declared_total` reads a real trailer.
- `python3 moc5_stream.py compress /tmp/big5g.bin` — the 5 GiB round trip above, both ways under 24 s.
- Browser (Chromium, this site's page, a stub for the save dialog): a 20 MB text file wrote 2 706 463 B
  in 44 chunks with the magic and block size in place, decoded it back from the written file, PASS, 87.1 %
  saved. A 20 MB file of zeros wrote 20 940 B; the same input through the same `stream.js` under Node gave
  the same 20 940 B, and Python decoded that container and `cmp` matched the zeros.
- Not tested: 200 GB itself. This host has 7 GB of disk and 3.9 GB of RAM, so the 5 GiB run and the
  arithmetic are what back the claim.

## Verification

`python3 tests.py` — 56 tests, OK (34 s here, after Part 49). `MOC5_NO_C=1 python3 tests.py` — 38 run, 2 skipped, OK.
`test_size_grid_is_opt_in` now asserts that every default candidate is in the size grid (a subset test;
the grids are no longer a prefix of one another, because the dropped candidates sit in the middle of
the old tuple) and that no shipped candidate carries literal model 2. Its behavioural checks are
unchanged: both grids round-trip, `lz_best` agrees with `compress_lz`, and the size grid never ships
worse.

Every size in this part round-trips on both paths. The CLI comparison is byte-identical, not just
size-identical: baseline and optimized `compress corpus/table.csv` both write 17 087 bytes with
configuration `order 3 slots 4 literal 3 min 8 z 32x4918 shifts 2/4/4/17`, and `cmp` says the two
containers match. `results/opt_results.txt` also records the profile, the phase split, the memory
measurements and the decode table.

## Part 51 — The improve-ratio branch merged, and tested

`origin/improve-ratio` (2a8c1fb) adds literal mode 4 (adaptive-rate counters, which carry a hit count
and learn at 1/(n+1.5)), the column transform for comma-separated tables (`moc5_tab.py`, container
mode 6), a one-byte stored form, `ship_best()` as the one place that picks a container, and a 64 KiB
prefix screen in the search. It forked from `main` at 93c1b61, before Parts 47–50, so it had to be
merged first.

The merge conflicted in four spots, each one line of reasoning:

| file | both sides changed | resolution |
|---|---|---|
| `moc5_volume.py` `pick_container` | branch adds the stored form; main adds the mode 7 filters | both kept: stored first, filters last, since they are the slow candidates |
| `moc5_volume.py` `decompress` | branch routes modes 3, 4, 6; main routes mode 7 | mode 7 goes to `filtered_decode`, modes 3, 4, 6 to `decompress_lz` |
| `moc5_rc.py` CLI `compress` | branch prints the `ship_best` tag; main rebuilt the choice from `pick_container` | kept `ship_best`, and a tag that is not search, brotli, stored or table prints as it is |
| `tests.py` | different test classes at the same line | all three kept: `TableAndStoredTests`, `PruningTests`, `LargeInputTests` |

The site copies were regenerated with `python3 site/sync_py.py`, so the page runs the merged code.

### Verification

`python3 tests.py` — 68 tests, OK (59 s), with the C core rebuilt from the new `moc5_lit.c`. That run
includes the C/Python byte-parity test for literal modes 3 and 4, so the two paths make the same
container. `MOC5_NO_C=1 python3 tests.py` — 68 run, 3 skipped, OK (220 s).

Corpus, CLI in and CLI out, `cmp` on every file. The same five inputs went through `main` (a worktree
at 1734307) and through the merged tree, one build at a time on this 2 vCPU host:

| file | main: bytes, wall time | merged: bytes, wall time | tag on the merged side |
|---|---|---|---|
| `noise.bin` | 200 029, 0.7 s | 200 001, 0.9 s | stored (1 byte over the input) |
| `raster.bin` | 111 555, 78.1 s | 111 555, 53.0 s | delta+brotli |
| `table.csv` | 7 608, 40.7 s | 167, 30.3 s | column transform (moc5_tab) |
| `text.bin` | 36 979, 35.0 s | 36 979, 25.1 s | brotli q11 |
| `volume3d.bin` | 5 048, 34.2 s | 5 048, 16.8 s | delta+lzma |

The one-container sizes are equal or smaller on the merged side, and every file decodes back byte for
byte. The search alone, one grid, `top` 1, on `text.bin`: main 40 473 B in 32.9 s, merged 37 249 B in
20.5 s. That is the same shape as the branch's claim (47436 from 50962 on its own measurement of this
corpus), but this checkout measures both sides smaller, so the numbers here are the ones reported.

Block stream, merged code, 64 MiB of `runs/save_300m.txt`: 67 108 864 -> 12 620 497 B (81.2 % smaller)
in 3.6 s with 23 MiB peak RSS; decode 0.3 s at 251 MB/s, trailer checksum ok, sha256 equal and `cmp`
equal. `results/stream_results.txt` and `results/opt_results.txt` carry these rows.

Not tested in that run: the published page in a browser with the merged site files, the real save
dialog, and 200 GB. The page's Python is the same merged file that `tests.py` imports, and
`site/sync_py.py --check` says the copies are current. Part 52 covers the published page.

## Part 52 — The published page, running the merged code

`main` was fast-forwarded to the merged tree (`ade250d`) and pushed, then `site/` was deployed to
production (`2026-12-10T05:43:38Z`). The live site reports `published: true`.

The served files were compared with the checkout by sha256, fetched with a cache-busting query:

| file | served sha256 |
|---|---|
| `index.html` | `716644a1…59e070` |
| `py/moc5_rc.py` | `ede7b19c…3b106a` |
| `py/moc5_volume.py` | `384b9f56…679170` |
| `py/moc5_tab.py` | `71928d75…49f694` |
| `stream.js` | `afa9e908…d26995` |

Every hash equals the local file, so the page serves the merged codec. `stream.js` did not change in
the merge itself: `git diff 1734307..ade250d -- site/public/stream.js` is empty, because its last change
(`34e7468`) came from `main` before the merge.

### Browser runs, Chromium, the live URL

The engine path, under 32 KiB, Pyodide with the merged modules:

- `sample-24k.txt`, 24.02 KB -> 75 B in 1.7 s, tag `search`, PASS, round trip checked.
- `small-table.csv`, 19.53 KB -> 1.68 KB (1 724 B) in 56.8 s, tag `columns+lzma`, PASS. The same
  file through `site/public/py/engine.run_file` on this host gave 1 724 B with the same tag and
  `ok: true`. That is the new column transform, so the page is not the old build.

The block-stream path, over 32 KiB:

- `sample.txt`, 3.00 MB -> 9.24 KB in 71 ms, 2 000 blocks, PASS. The page printed "The sha256 of the
  rebuilt bytes matches the input." GZIP 9.01 KB and DEFLATE 9.00 KB also passed.
- The browser console showed no errors in any run.

Not tested: downloading the page's container and decoding it with `moc5_stream.py` (the download did
not complete in the test browser), the save dialog for files above 16 MB, and 200 GB.

## Part 53 — The disk path on the live page, decoded by Python

The promise above 16 MiB is that the page writes the container to the file the visitor picks,
reads it back and checks it, and that the file is an ordinary `MOC5S1` stream. That is now
checked from both sides.

The live page, in Chromium, on `save_in.txt` (20 971 538 B, 20.00 MB, sha256 `583018f5…5f5ff93`):

- `Done: 20.00 MB -> 2.80 MB in 3 s, written to disk and decoded back with a matching sha256.`
- Result table: `MOC 5.0 stream (browser deflate)`, 2.80 MB, 2 547 ms, PASS. No console errors.
- Container written: 2 934 095 B, sha256 `a19c683b…2a92af23`.

Then, on this host:

```
python3 moc5_stream.py decompress runs/page_disk.moc5s /tmp/page_disk.back
  20 971 538 bytes rebuilt in 0.1 s, 380.0 MB/s, checksum ok, peak RSS 24 MiB
cmp runs/save_in.txt /tmp/page_disk.back        -> equal
sha256 of the rebuild  = 583018f5…5f5ff93, the input's hash
```

The 300 MB run from Part 50 goes the same way: `runs/save_300m.moc5s` (58 931 965 B) decodes to
314 572 876 B in 0.9 s at 370 MB/s, checksum ok, 35 MiB peak RSS, and `cmp` against
`runs/save_300m.txt` is equal (sha256 `9d465e29…e12802`). That container came from the real OS
save dialog on this page.

### What was and was not the dialog itself

The OS save dialog could not be opened in this session: the sandbox no longer has the X keyboard
data that `Xvfb` needs (`XKB: Failed to compile keymap`) and there is no root to install it. So the
20 MB run replaced `window.showSaveFilePicker` with a sink that wrote every block to a file on disk
through the page's own `compressToHandle`, and `getFile()` handed the bytes back for the page's own
`verifyBlob`. Everything except the dialog is the page's code.

That substitution did not change the bytes: the container is identical, hash for hash
(`a19c683b…2a92af23`), to `runs/real_save.moc5s`, which the same page wrote through the real dialog
at 03:42 on the same input. So the block writer, the verify loop and the format are proven; the
dialog hand-off is proven by the earlier run, not by this one.

## Part 54 — The ROLZ loop in C, and lazy parsing behind a measurement

Two changes: the range-coded encoder's main loop moved from Python into the C
file that already owns the coder, and the match parser gained a one-byte
lookahead that is used only where it measures smaller.

### The loop in C

`encode_lz` ran one Python step per byte, and every match flag, length bit and
slot index crossed the ctypes boundary: on `text.bin` that was 129 136 `bit`
calls and 83 189 `literal` calls for a 161 752-byte file. `moc5_lit.c` already
held the range coder and literal model 3, so the loop moved there as
`moc5_lz_encode`; Python keeps `encode_lz` as the definition of the format, and
the C function mirrors it statement for statement.

Byte identity was checked two ways:

- the pure-Python loop (`MOC5_NO_C=1`) against the C loop, on a 20 000-byte
  slice of `table.csv`, at axis 2 and axis 255 and with combos (3,4,3,8) and
  (8,4,3,6): four identical streams, four round trips;
- the old module against the new one on `text.bin`, `table.csv`, `raster.bin`,
  `volume3d.bin`, `holdout/text2.bin`, `holdout/csv2.csv`: identical containers,
  sha256 equal.

Per-file time of `lz_best_file` (default grid, top 1, decoding off the critical
path), one host, and the old module measured in the same session:

| file | bytes | old | new | speed |
|---|---|---|---|---|
| text.bin | 161 752 | 19.8 s | 9.9 s | 2.0x |
| table.csv | 157 372 | 22.5 s | 9.3 s | 2.4x |
| raster.bin | 262 144 | 40.2 s | 16.8 s | 2.4x |
| volume3d.bin | 262 144 | 10.8 s | 9.9 s | 1.1x |
| holdout/text2.bin | 161 752 | 16.9 s | 8.1 s | 2.1x |
| holdout/csv2.csv | 157 372 | 22.4 s | 8.7 s | 2.6x |
| **total** | | **132.8 s** | **62.7 s** | **2.1x** |

`volume3d.bin` moves little because 11.4 s of its 16 s was `rank_predictors`,
the deflate proxy that sweeps geometries before the search starts; the ROLZ
search is not what costs there. The single-encode figure is larger than the
end-to-end one: one encode of `text.bin` at (3,4,3,8) took 12.37 s in pure
Python, 0.29 s through the C loop before any of this part's other work
(42x), but a normal run pays that only a few times per file.

Decode is unchanged. This part moves bits out of Python; the decoder still runs
`decode_lz` with the C literal model, and no container byte changed.

### Lazy parsing

When a match is shorter than 32 bytes, the encoder now looks one byte ahead: if
a longer match starts at i+1, it emits the current byte as a literal and takes
that match on the next step. That is the textbook lazy parse; here it is only
the start of one.

Run unconditionally it helped `text.bin` (37 249 -> 37 010) and hurt
`holdout/csv2.csv` (34 048 -> 34 277, +229 B): greedy is better on that file.
So the choice is measured per file. `_lazy_entry` encodes both parses of the
winning candidate — for inputs up to 4 MiB, at full length; above that, a
64 KiB prefix decides whether the second pass is worth paying for — and keeps
the smaller container. A file therefore cannot ship larger because of lazy
parsing: the greedy container is always in hand for the comparison.

| file | before | after | delta |
|---|---|---|---|
| text.bin | 37 249 | 37 010 | −0.64 % |
| table.csv | 15 442 | 15 442 | 0 |
| raster.bin | 112 853 | 112 853 | 0 |
| volume3d.bin | 10 513 | 10 089 | −4.03 % |
| holdout/text2.bin | 34 331 | 34 141 | −0.55 % |
| holdout/csv2.csv | 34 048 | 34 048 | 0 |
| **total** | **244 436** | **243 583** | **−0.35 %** |

The parse mode is not in the header. The decoder only reads the flags and
lengths the encoder wrote, so the writer may choose either parse and nothing
has to be told to the reader; an old decoder reads the new containers as is.

### What the delivered container did

`ship_best` also tries deflate, Brotli, the delta and column filters and the
table transform, and on this corpus one of those wins every file except
`table.csv` (whose column transform shrank by 1 byte, 167 -> 166). Text ships
Brotli (36 979 B), raster delta+Brotli (111 555 B), volume3d delta+LZMA
(5 048 B). So the 0.35 % above is a win of the range-coder container — the one
`compress_lz`, `lzbench` and the search report — and not of the file a visitor
downloads from the page. Where the range coder does win, as on volume3d under
the same comparison, the file gets the 4 % too.

`python3 tests.py`: 68 tests, OK. The C and pure-Python encoders still produce
the same bytes, which is what the lazy rule had to preserve in both places.

### A bug the C guard found

The C function refuses an order outside 1..8, and the first `lzbench` run after
it was added stopped on `volume3d.bin` with `C ROLZ encoder failed (1)`:
`_refine` builds its order neighbours as `od + 1` with no upper bound, so a grid
winner at order 8 — which is what the default grid picks on that file —
proposed order 9 for the prefix screen. Python encodes order 9 without
complaint, because its hash mask `(1 << 72) - 1` leaves the 64-bit history
unchanged, but `decompress_lz` refuses any header with order > 8. An order-9
stream that won its prefix would therefore have shipped a container the same
build could not read. It never won on this corpus, which is why earlier runs did
not show it. `_refine` now caps the neighbour at `LZ_ORDER_MAX` (8) in both
encoders.

With the cap and the lazy parse in place, the regenerated
`results/lz_results.txt` reads: default grid 375 489 B (was 381 021),
size grid 373 703 B (was 379 833), 13 s and 138 s of candidate encoding (was
120 s and 317 s). Size mode now gains 1 786 B on `volume3d.bin`
(10 089 -> 8 303, 8/16/4/8), 0.5 % of the corpus, where the part above measured
1 188 B; and `text.bin` 37 010 B and `table.csv` 15 442 B are now 15.8 % and
64.0 % under the deflate pipeline.

## Part 55 — A drop anywhere on the page

The load panel listened for `dragover` and `drop` on the dashed label only, so
a file dropped anywhere else fell through to the browser, which opened it in the
tab; nothing in the panel changed. The handlers now sit on `window`: any drag
that carries files is accepted, the dashed box lights up while it is over the
page, and the drop hands the file to the same `selectFile` the browse button
uses. A drag that carries only text is left alone.

Checked in Chromium on the deployed page, with a `DragEvent` carrying a `File`
dispatched at the page's top-left corner, outside the box: the box takes the
`hot` class on `dragenter`/`dragover`, the drop reads `live-drop.txt · 14.65 KB`,
Run enables, and the run prints `Done: 14.65 KB -> 46 B in 1.1 s (search),
round trip checked.` with MOC 46 B / GZIP 78 B / DEFLATE 66 B, all PASS. A
second drop on the box itself, with a different name, also took.

Not checked: a real operating-system drag. The cloud browser refuses
`Input.dispatchDragEvent` ("Files must exist in the downloads directory"), so
the test dispatches the DOM events by hand. That exercises this page's handlers
but not the browser's own file-input drop path.

Deployed to preview (`2026-12-10T19:11:07Z`) and production
(`2026-12-10T19:11:42Z`), site `b7c3f1a2-9e64-4c58-8d1f-2e5a7b9c0d31`.

## Part 56 — Above 32 KB the page says what its row is

A visitor dropped a 245 KB PNG: MOC 5.0 stream 237.56 KB, GZIP 237.50 KB,
DEFLATE 237.49 KB. That is not a regression. Above `ENGINE_LIMIT` (32 KB) the
page does not run the engine at all: it deflates the bytes with the browser's
`CompressionStream` and writes them in the MOC5S1 container — 15-byte header,
5-byte record, 45-byte trailer, 65 bytes in all. A PNG is already deflate
compressed inside, so the best a deflate can do is what the browser itself does,
and the container can only add its 65 bytes.

Two changes, both measured in Chromium on the deployed page:

1. **One block up to 4 MiB.** `blockFor` cut every file into 1 MiB blocks, and a
   match cannot cross a block boundary: 3.00 MB of text read 9.24 KB against
   GZIP's 9.01 KB, a 235-byte gap that was mostly boundaries. With one block for
   the whole file it reads 9.06 KB, so the gap is the 65-byte container and
   nothing else. Above 4 MiB the block stays 1 MiB, above 256 MiB it is 4 MiB,
   so the one-block-of-memory rule is unchanged.
2. **The page says which codec won.** When its row is not the smallest it adds
   "GZIP or DEFLATE is 65 B smaller: above 32.00 KB this page writes the
   browser's deflate in a container, so it can only tie or lose against them."
   When it is smaller it says by how much. The note above the result carries the
   same statement, the PNG case included.

Checked on the preview and the live site: 3.00 MB text 9.06 KB (GZIP 9.01,
DEFLATE 9.00); PNG 73.97 KB -> 45.50 KB (GZIP 45.45, DEFLATE 45.44); both PASS,
both printing the new sentence. `node site/check_stream.mjs` passes, and a
single-block container written by `stream.js` decodes with
`python3 moc5_stream.py decompress` (157 372 bytes, checksum ok) and `cmp`
against the input is equal.

Not changed: the engine. Up to 32 KB the page runs it and wins; above that, no
change to this page can beat deflate, because the page holds no other codec.
Shipping Brotli or LZMA for medium files would beat it on text and tables, but
not on a PNG, and it needs Pyodide on every run.

## Part 57 — The full engine on the page, at the visitor's choice

Above 32 KB the page had one path: the browser's deflate in a container. It now
has the engine itself, behind a checkbox ("Full engine above 32.00 KB"), for
files up to 8 MiB — the most the tab and Pyodide can be asked to hold.

The engine path got wider at the same time. `py/engine.py` called `lz_best_file`
and then `pick_container`, which never tried the table transform; it now calls
`moc5_rc.ship_best`, the function the CLI uses, so the search, deflate, Brotli,
LZMA, the delta and column filters and the table transform all compete and the
smallest ships. The worker loads `moc5_tab.py` for it.

Two behaviours worth knowing:

- A file deflate cannot shrink by 10 % gets `fast=True`, the codec's own gate,
  and its search is skipped: only the container candidates run. 200 000 bytes
  of random bytes finished in 0.8 s as `stored` (200 001 B) against GZIP's
  200 071 B.
- A compressible file really does run the search, and it is slow: 40 000 bytes
  of `corpus/text.bin` took 97.3 s in the tab and shipped Brotli at 10.00 KB
  against GZIP's 11.49 KB — 1.48 KB, or 13 %, smaller. The page shows the
  estimate before it starts, counts the seconds while it runs, and says
  "minutes" when the estimate is over five of them.
- Above 8 MiB the checkbox is refused with a message, and the block stream runs
  as before.

Checked in Chromium on the preview and the live site with the cache disabled.
Both runs PASS and both end with the comparison sentence: the text run reads
"That is 1.48 KB smaller than GZIP or DEFLATE.", the random one "That is 70 B
smaller than GZIP or DEFLATE." `python3 tests.py` passes 68 tests, and
`site/sync_py.py --check` says the site's copies of the modules are current.

Not checked: a file that is both big and compressible, where the wait is
minutes; the estimate is arithmetic from the measured 1.4 s per KB, and the
40 000-byte run took 97 s against a 55 s estimate, so the page under-promises by
roughly 1.8x on this host.

## Part 58 — A stop button

The engine search can run for minutes, and the page had no way out of it: Run
was disabled and the visitor could only close the tab. The panel now has a Stop
button, enabled only while a run is going.

How it stops depends on the path:

- the engine lives in a Web Worker, and a Python search cannot be interrupted
  politely, so Stop ends the worker and rejects the pending job as "stopped".
  The next run boots a new worker; the browser has the 10 MB of Pyodide cached.
- the block stream checks the flag once per block: `onProgress` returns false
  and `compressToSink` throws, so a half-written container is never offered for
  saving, and the save-to-file path aborts its writable for the same reason.

Either way the page prints "Stopped by you. Nothing was saved.", hides the
result panel and leaves the file loaded, with Run enabled again.

Checked in Chromium on the preview and the live site: 40 000 bytes of text with
the full engine ticked, Stop after 6-7 s gives "Stopped by you. Nothing was
saved.", Stop disabled, Run enabled, result panel hidden. The 200 000-byte
packed file then ran to completion in 3 s (engine `stored`, 200 001 B, 70 B
under GZIP), so the worker restarts after a stop. `node site/check_stream.mjs`
passes.

Not checked: stopping the stream path on a file large enough to take more than
one block; the 3 MB sample finishes in 70 ms, so there is nothing to interrupt.

## Part 59 — The time estimate was 1.8x too low

The page promised 1.4 s per KB. On 39.06 KB of text it said "about 55 s" and the run took
99 s.

Measured again on the published page in Chromium, engine time as the page reports it:
8.00 KB 27.4 s, 16.00 KB 50.0 s, 32.00 KB 88.3 s, 39.06 KB 99.0 s. These points do not
pass through the origin: a fit gives 10.9 s + 2.33 s per KB. The fixed part is the
candidate encoders over the whole file; the part per KB is the search.

The page now computes `11 s + 2.4 s per KB` (`engineEstimate`). Against the four measured
runs that is 9 % over, 2 % under, equal, and 6 % over — inside 10 % either way, so the
promise no longer breaks by a factor of two.

Checked on the live page: 8.00 KB said "about 30 s" and finished in 25.2 s; 39.06 KB said
"about 105 s" (I stopped that run; its full run above took 99.0 s). The note under the
drop box now says "about 2.4 s per KB here plus 11 s of setup".

Not checked: another machine, another browser, or a much harder input. The estimate is
arithmetic from four points on this host, and the page says "about".

## Part 60 — A donation block, waiting for its link

"Support this work" used to say the site asks for no payment. It now has five buttons: $3,
$5, $10, $25 and "Other amount". They open a Stripe Payment Link in a new tab, so the card
details and the money stay on Stripe's page; Stripe pays out to the account's bank.

The page holds one constant, `DONATE_URL`, and nothing else. No key, no secret and no
customer data are in the page. Each button appends `?prefilled_amount=` in cents, which
Stripe reads as the starting amount the visitor can change.

While `DONATE_URL` is empty the buttons are hidden and the note says "Donations are not
open yet: no payment link is set." — so the live page makes no promise it cannot keep.

Checked on the preview with a stand-in link (`https://donate.stripe.com/test_abc123`): the
five buttons opened `?prefilled_amount=300`, `500`, `1000`, `2500` and the bare link, the
note read "The payment runs on Stripe's page in a new tab. This site stores nothing.", and
the layout held at 613 px wide. Then the stand-in was removed, the test page deleted
(live 404), and production redeployed: the block is hidden and the note is the "not open
yet" line.

Not checked: a real Stripe link, because the account and its bank details belong to the
owner of the site. Steps: create the Stripe account, add the bank under Settings ->
Payouts, make a Payment link with the amount set to "Customer chooses", and paste its URL
into `DONATE_URL`.

## Part 61 — The real link, and what it does not do

The owner supplied the Payment Link. It is in `DONATE_URL` and the page is live with it.
Two things about that link do not match Part 60, and both change the page.

First, the link is a Stripe sandbox link: the URL holds `/test_`, and the checkout page
says "Sandbox" above the product name. A sandbox link takes no money, so nothing arrives
in the Stripe account or in the bank. The note under the button now reads "Stripe test
link: no money is taken yet, and this site stores nothing.", so a visitor does not type a
card number for a payment that cannot happen. A new constant `DONATE_TEST` sets that line
when the URL holds `/test_`.

Second, the link is in fixed amount mode: it charges $5.00 and ignores
`?prefilled_amount`. Measured on the Stripe page: `=500`, `=300` and `=2500` all showed
"$5.00", and the bare link showed "$5.00" too, with no field to change it. So the five
amount buttons could not work: $3, $10 and $25 would each have charged $5. That is a
wrong amount shown to a visitor who trusts the page, so it is not shipped.

The page now holds `DONATE_FIXED_CENTS = 500` for that link. While it is above zero, the
page keeps the first button, removes the other four and labels it "Donate $5.00", and
every click opens the bare link with no amount parameter. Set it to 0 when the link is
in "Customer chooses" mode and the five amount buttons work as in Part 60.

Checked on the deployed preview and again on the live site
(https://omni-s-core-wf0hga.freebuff.site/): the block is shown, one button reads
"Donate $5.00", the note is the sandbox line, a click opens
`https://buy.stripe.com/test_9B6eV7gni7OPgk581w4Rq00` with no query string, and that page
shows "Sandbox | Omni's core | $5.00 | Compression engine". The page made no console
error.

Not checked: a live-mode link, and a payment through the form. Both need the owner's
Stripe account. To get real money the link must be made in live mode; to get the $3 / $5 /
$10 / $25 buttons the link must be made with the amount set to "Customer chooses what to
pay", and then `DONATE_FIXED_CENTS` goes back to 0.

## Part 62 — Speed: what the cache is worth, and what the cores are worth

The plan for faster encoding had two steps: make the literal model's tables cache-friendly, then
split the input across cores. Both were measured first, on `text.bin`, and the first result
changes the plan.

**The cache is worth about 12 %.** The model reads six counter tables of 2 MB each, once per
bit, at a hash of the context. On this host (Ryzen 7 3800X, 64 KiB L1d, 1 MiB L2, 16 MiB L3) all
six fit in L3, so a miss costs about 46 cycles. To find the *ceiling* of any table restructure,
`moc5_lit3` now prefetches the next bit's six lines while the current bit's four mixers run: in an
encoder the byte is known, so the next node is known before it is coded. That hides the latency
of the same six lookups a nibble-bucket layout would also hide, so its gain is the most such a
layout could buy.

  one `moc5_lz_encode` of corpus/text.bin, 6/4/order-3/min_match-8, best of 5 runs, C only
      no prefetch          0.111 s   1.457 MB/s
      prefetch, 1 bit     0.098 s   1.651 MB/s   (+12 %)
      prefetch, -O3       0.098 s   1.651 MB/s   (-O3 buys nothing over -O2)

The literal model is about 85 % of that time. Measured on its own, coding one literal per byte,
it takes 0.164 s; the encoder codes 83 189 literals in 161 752 bytes, so its share of the 0.098 s
is about 0.084 s. The model is therefore arithmetic-bound, not miss-bound: about 3800 cycles per
literal, which the 120 multiplies per bit and their clamped updates explain without any misses. A nibble-bucket rewrite with checksums and
a replacement policy would change every container byte (the Python model has to move with it) and
could not win more than this 12 %. It is not done. The prefetch is kept: it changes no bytes,
`tests.py` 68/68, and `text.bin` still measures 37 010 B on the default grid.

**The cores are worth 1.2-1.3x, not 2x.** Candidate encodes already go to a `ProcessPoolExecutor`
(`--jobs`, default 1). Four vCPUs, default grid, same sizes:

  file            jobs=1    jobs=2    jobs=4
  text.bin         8.82 s    7.61 s    7.76 s
  table.csv        9.04 s    8.38 s    8.23 s
  raster.bin      17.06 s   14.17 s   12.85 s

The reason is in `spend`, the per-bucket timer the search already keeps. On text.bin the 8.67 s
falls into: screening extra candidates on a 64 KiB prefix 2.61 s, refinement 1.15 s, the one
candidate encode that runs 0.40 s, and 4.52 s outside every bucket. Six candidate encodes are not
the wall time, so spreading them over four workers cannot be. Block splitting would parallelise
the encodes themselves and give close to 4x on this host, but it is a format change (each block
starts without context, about 1-2 % larger output) and it does not help the page, where the engine
runs in Pyodide with no threads and no compiler.

Next, in the order the numbers point to: (1) the unbucketed 4.5 s of search bookkeeping is the
biggest single item on text.bin; (2) a C decode loop, since `decode_lz` is pure Python at
0.24 MB/s and the page pays it on every run; (3) int16 SIMD dot products in the mixers, which is
exact (10 terms of int16 x int16 fit in int32) and attacks the arithmetic the model actually
spends its time on.

Not measured: any of those three; a host with more than 4 vCPUs; the page, which is unchanged.

## Part 63 — The 4.5 s outside the spend buckets is the geometry ranking

Part 62 left one number open: on `text.bin`, 4.52 s of the 8.67 s search was outside every
`spend` bucket. A `cProfile` run of `lz_best_file` names it: `rank_predictors`, which is 6.59 s of
11.37 s under the profiler and 4.16 s unprofiled. It is the first thing a search does, it is not
charged to any candidate, and it is the largest single item in the search.

`rank_predictors` tries twelve `candidate_shapes` against six axes: 72 copies of the whole file
through `moc5_volume.compress`, each one a pure-Python predictor filter followed by
`zlib.compress`. Sorted, those 72 sizes pick the geometry the search then spends its time on. The
sums, per shape on `text.bin` before this Part: adaptive predictor 0.164 s, median predictor
0.058 s, 3D average 0.053 s, the three single-neighbour deltas 0.018 + 0.022 + 0.014 s. Twelve of
those plus twelve deflates is the 4.16 s.

Three of those filters were written as a loop over every byte with `i % nx` and `(i // nx) % ny`
inside it, and the adaptive one scored its four candidate axes in four separate passes and then
wrote a fifth. They now do the same arithmetic with less per-byte work: the three single-neighbour
deltas subtract two slices in one `zip` and put the row starts back with a slice assignment; the
median predictor inlines its own predictor and counts x and y instead of dividing; the adaptive
predictor scores all four axes in one pass and writes the winner in a second. Every value is the
same on every input, which matters more here than elsewhere: these sizes go into a sort, so one
changed byte would reorder the geometries and change what ships.

  per shape on text.bin            before    after
  adaptive_encode                   0.164 s   0.075 s   2.2x
  delta_encode axis 0               0.018 s   0.009 s   2.1x
  delta_encode axis 1               0.022 s   0.009 s   2.5x
  med_encode                        0.058 s   0.039 s   1.5x
  delta_encode axis 3               0.053 s   0.045 s   1.2x

Checked, not assumed: for all five corpus files and every one of their candidate shapes (58
shapes), the four `delta_encode` axes, `med_encode` and `adaptive_encode` return byte-identical
output to the Part 62 code, and the full 72-entry ranking sorts identically on every file. The
search now costs 7.11 s on `text.bin` instead of 8.67 s and still emits 37 010 B; `raster.bin`
goes 16.83 to 14.54 s at 112 853 B. `tests.py` 68/68, and `site/public/py` re-synced so the page
runs the same code.

**How much of the gap it closes: 1.32 s of the 4.52 s, 29 %.** The rest is unchanged and measured:
3.20 s outside the buckets, of which the ranking is 2.77 s (adaptive 0.90 s, 3D average 0.54 s,
median 0.47 s, the other deltas 0.32 s, and 0.54 s of `zlib.compress`), plus about 0.4 s of
context and residual building. The remaining filters are still one Python pass per byte, and the
deflate part cannot be skipped without changing the ranking. Spreading the twelve shapes over
worker processes would cut it further, but it changes no bytes only if every worker returns the
same length, and it buys nothing on the page, where Pyodide has no threads; it is not done.

Not measured: the ranking on files bigger than the corpus, and the page, whose code is identical
but was not re-run.

## Part 64 — The decode loop, in C

Encoding has run in C since Part 54 (`moc5_lz_encode`); decoding still ran `decode_lz` one Python
step per byte, with a ctypes call per literal on top. That is the 0.24 MB/s the README measured, and
it is the number the page pays every time it verifies a file.

`moc5_lit.c` now has `moc5_lz_decode`, the same loop read backwards: same range decoder, same
`moc5_lit3`, same flag, length and slot arrays, same hash and slot ring, same match copy and the
same position updates. It covers literal models 3 and 4, which are the only modes that use the C
literal core; models 0, 1 and 2 keep the Python loop. `decode_lz` stays the definition of the
format and is still the reference the tests compare against; it uses the C loop when the symbol is
in the loaded library, so an old build still decodes.

  decode of one stream, best of 3, same bytes            before      after
  text.bin   literal model 3, order 8, 4 slots         0.218 MB/s  0.768 MB/s   3.5x
  text.bin   literal model 4 (adaptive), order 3       0.220 MB/s  0.863 MB/s   3.9x
  table.csv  literal model 3, order 8, 4 slots         0.172 MB/s  0.608 MB/s   3.5x
  table.csv  literal model 4 (adaptive), order 3       0.207 MB/s  0.725 MB/s   3.5x

Checked: 60 streams — four corpus files, three geometries (raw, z axis, x axis) and five
candidates including model 4 — were encoded once and decoded twice, by the Part 63 Python loop (run
from a snapshot of the previous commit) and by the new C loop. Both return the residual that went
in, and the two outputs are equal to each other on all 60. The five shipped `ship_best` containers
still round-trip, and `tests.py` is 68/68. A corrupt stream that names a slot ahead of the cursor
is still refused: the C loop returns 3 and `rolz_decode` raises ValueError, where the Python loop
raised "corrupt match reference".

Not measured: the page. Its Python is the same file (`site/public/py` was re-synced) and it decodes
through the same `decompress_lz`, but it was not re-run, so its new timings are unknown. Also not
measured: decode speed for literal models 0, 1 and 2, which do not use this loop and are unchanged.

## Part 65 — Where the page's time goes, and which lever moves it

Part 64 left the page unmeasured. This Part measures the page's own call — `ship_best(data, 1,
GRIDS["default"], level=9, jobs=1)` from `site/public/py/engine.py`, then `V.decompress` — on
8 KiB and 16 KiB slices of `corpus/text.bin`, twice: from the site copy (no C core, which is what
Pyodide gets) and from the repository modules (native C core loaded). Times are CPython on this
host; Pyodide is expected to be slower by its own factor, which is not measured here.

  bytes   page path (no C)   with C core   MOC5 candidate   brotli-11   what ships
  8 192       18.56 s           1.25 s        2 862 B        2 621 B    brotli, 2 639 B
  16 384      35.46 s           1.86 s        5 132 B        4 831 B    brotli, 4 849 B

Two findings, and the second one matters more than the first.

**The missing C core is the engine's bottleneck.** Of the page's 18.56 s at 8 KiB, 16.71 s is the
six candidate encodes, which is the pure-Python literal model; ranking is 0.15 s and refinement
0.00 s. The same call with the native core is 15x faster (19x at 16 KiB). Part 62 said this codec is
arithmetic-bound, so this is the 120 multiplies per bit being done in Python instead of C, not a
memory problem.

**But on text the search's answer is thrown away.** Both sizes ship a brotli container: MOC5 comes
in 241 bytes larger on 8 KiB and 301 bytes larger on 16 KiB, and `ship_best` keeps the smaller. The
brotli answer costs 0.01 s and 0.02 s to produce, and the page already runs it. So on ordinary text
the page spends 18.6 s to confirm a decision that 0.01 s had already made. The search is not wasted
on the files MOC5 wins (it is 24 % under brotli on the raster and 67 % on the volume), but it is
wasted on text, and text is the common upload.

What would make the page faster, in the order the numbers point:

1. **Try the cheap candidates first and skip the search when one of them is enough.** Deflate-9,
   brotli-11 and lzma-9 take 0.00 / 0.01 / 0.02 s at 8 KiB and 0.00 / 0.04 / 0.03 s at 32 KiB. If
   the page asks brotli first, and searches only when the file is one the search can win, the text
   case goes from 18.6 s to about 0.1 s. This is a policy change, not an optimisation: the rule has
   to be conservative or it costs bytes on the files MOC5 wins, and picking the rule needs a
   corpus measurement, which is not done here.
2. **Ship the C core as a WebAssembly module.** Pyodide can load a wasm32 shared library and ctypes
   can call it, which is the same interface `_lit_c_lib()` already uses; the engine's remaining work
   would then run 15-19x faster, as the table shows for the native build. This needs a wasm
   toolchain at build time (emcc or zig), which this host does not have, so it is not attempted and
   not claimed.
3. **Search fewer candidates on the page.** The page runs the six-candidate default grid and each
   candidate is a full encode, so one candidate instead of six is about 6x less time, at whatever
   size cost the grid's own numbers give on the file. This is the only option that needs no new
   build step, and it is worse than options 1 and 2.

Not measured: Pyodide's speed relative to this host; whether a wasm build of `moc5_lit.c` loads and
runs in Pyodide 0.26.4; the corpus-wide cost of a "skip the search" rule.

## Part 66 — The page asks the cheap codecs first

Part 65 measured the page's engine call and found it spent 18.6 s on an 8 KiB text slice to
confirm a Brotli answer that cost 0.01 s. This Part changes that: `ship_best` has a `cheap_first`
mode, `moc5_rc.cheap_best` builds the best container that needs no search (deflate, Brotli, stored,
the delta and column filters, the table transform), and the search runs only when that container
left more than `CHEAP_GAIN` (5 %) of the file behind. `site/public/py/engine.py` passes
`cheap_first=True`; the CLI default is unchanged, because the search is the point of `lzbench` and
of the size comparisons.

**What it costs in bytes**, full search against cheap-first, same grids, native C core (the C core
changes speed only, so these sizes are what the page gets too):

  set                 files   search B   cheap-first B     change
  corpus + holdouts       7    413 214        413 240      +26 B  (+0.006 %)
  3D set                  5    692 510        702 334   +9 824 B  (+1.42 %)
  all                    12  1 105 724      1 115 574   +9 850 B  (+0.89 %)

On the corpus and the holdouts one file moves: `table.csv` 166 → 192 B, because the 26 bytes the
search found in the column-major transform are the only bytes it ever found there; `text.bin`,
`raster.bin`, `volume3d.bin`, `noise.bin`, `text2.bin` and `csv2.csv` ship byte-identical. The 3D
set is where the rule has a price: `mesh.obj` 18 352 → 18 935 (+583 B, +3.2 %), `voxels.bin`
11 172 → 14 082 (+2 910 B, +26 %), `slices.bin` 296 → 302 KB (+6 331 B, +2.1 %); `cloud.ply` and
`points.las` are unchanged, both shipping Brotli either way. So the search does win on geometric
data, and this rule gives it up there. That is the honest trade: a 1.42 % size loss on the 3D set
for a page that answers in a second.

**What it saves in time**, the page's own call, CPython and no C core:

  file              search        cheap-first        bytes
  text 8 KiB        20.02 s          0.15 s          same, 2 639 B
  text 16 KiB       34.64 s          0.21 s          same, 4 849 B
  text 32 KiB       60.83 s          0.48 s          same, 8 642 B
  raster 32 KiB    155.11 s          0.49 s          same, 13 913 B
  voxels 32 KiB      2.75 s          0.13 s          +23 B, 331 → 354 B

Live page, Chromium, 8 192 B of `corpus/text.bin`, from the Run button to the result row: 4.25 s
including the engine load (the worker's own number is 159 ms of encode; Part 58 measured 25.2 s of
encode for the same size). The shipped container is 2.58 KB, tag `brotli`, verify PASS. Preview
page the same run: 5.44 s, 255 ms. The page's status text and estimate now say what happens: the
cheap codecs first, the search "only if they leave more than 5 % of the file behind".

Not measured: a file on the page that still gets searched (a packed PNG over the client-side gate),
so the slow path's new wording is unexercised; Pyodide's speed against this host; and the block
stream path, which this Part does not touch.

## Part 67 — Show the cheap result, then replace it when the search wins

Part 66's rule gave up the search on files where the cheap codecs already took 5 % or more, and
that cost 9 850 B (0.89 %) over the twelve files, `voxels.bin` alone 2 910 B (26 %). This Part
keeps the page's speed and gives those bytes back: the page shows the cheap container as soon as
it exists, then runs the search in the background on the same input and replaces the file only
when the search's container is smaller.

**How it is built.** `moc5_rc.ship_best` no longer has the early `cheap_first` return; it is the
full search and every candidate, as for the CLI. `site/public/py/engine.py` now has two phases,
`cheap(data)` and `search(data)`, and the worker keeps the input in `/moc5/in.bin` between them,
so the bytes are sent once. The page shows the cheap table, the metrics and a working Save button
before the search starts; when the search returns, it replaces the row, the saved blob and the
Save label only if it is smaller. That can only ever shrink the file, because every candidate of
`cheap_best` is also a candidate of `ship_best`.

**What it costs in bytes: nothing.** Same twelve files, native C core (it changes speed only):

  file              cheap B   search B    saved by the search
  text.bin           36 979     36 979           0
  table.csv             192        166         −26
  raster.bin        111 555    111 555           0
  volume3d.bin        5 048      5 048           0
  noise.bin         200 001    200 001           0
  text2.bin          34 075     34 075           0
  csv2.csv           25 390     25 390           0
  cloud.ply         227 300    227 300           0
  mesh.obj           18 935     18 352        −583
  points.las        139 829    139 829           0
  voxels.bin         14 082     11 172      −2 910
  slices.bin        302 188    295 857      −6 331
  all 12          1 115 574  1 105 724      −9 850

The last row is Part 66's full-search total to the byte: the page ships the search's container on
every file, so the 1.42 % it lost on the 3D set is back, and the corpus and the holdouts lose
nothing.

**What the page waits for**, its own path (CPython, no C core) with the site's modules:

  file              cheap                    search
  vox 32 KiB        0.16 s, 354 B            3.24 s, 331 B    −23 B
  text 8 KiB        0.13 s, 2 639 B         19.13 s, 2 639 B   0

In Chromium on the deployed preview:

  run                                   cheap row       search result
  32 KiB voxels slice, Run → replace     5.9 s, 354 B    10.2 s, 331 B (4.0 s of search)
  32 KiB text slice, full search         4.1 s, 8.44 KB  103.5 s, same 8.44 KB, kept
  32 KiB text slice, Stop pressed        0.9 s, 8.44 KB  stopped, the cheap file kept

The cheap row appears in under a second once Pyodide is loaded; the 5.9 s of the first run is the
one-time engine load (the worker's own encode was 0.3 s). On the file where the search cannot win,
the page now spends 99 s more than the cheap answer took — but it does not wait *for* it: the
result is on screen, verified and saveable from the first second. Stop ends the worker and the
page says "You stopped the search. The cheap result is still here: 8.44 KB (brotli). Save it if
you want it."; the row, the saved blob and the Save button stay.

Tests: `python3 tests.py` — 68, OK. `site/sync_py.py --check` passes; the page script and the
worker pass `node --check`.

Not measured: Pyodide's speed against this host (unchanged from Part 66); the full-engine path
above 32 KiB on the new flow; whether a phone can hold the worker's search.

## Part 68 — MOC only: the engine drops every other codec, and keeps its own delta

Parts 66 and 67 built the page around a cheap phase that was Brotli and LZMA on the raw or filtered
bytes, and a search that replaced it. This Part removes the other codecs instead: the engine now
ships MOC's own containers only, and the page has one row, one size and one file to save.

**What the engine offers now.** `moc5_rc.moc_only` returns the smallest of four candidates, every
one a MOC5 container that MOC's own codec fills:

- the search over the bytes (`search`);
- the search over a 1-D delta of them (`delta+search`), a new container mode 8 — the same idea as
  mode 7's delta filter, with MOC's search behind it instead of Brotli or LZMA;
- the search over the column-major table transform (`table`, mode 6), as before;
- the stored form, the floor for input no codec can shrink.

No deflate, Brotli or LZMA container is produced. `ship_best` and `pick_container` stay in the
library for the CLI and for decoding old files; the engine does not call them.

**What it costs in bytes.** Twelve files, native C core (it changes speed only), the Part 67 sizes
against MOC only:

  file              Part 67 shipped   MOC only     change
  text.bin                 36 979      37 010        +31
  table.csv                   166         166          0
  raster.bin              111 555     112 154       +599
  volume3d.bin              5 048       9 012     +3 964
  noise.bin               200 001     200 001          0
  text2.bin                34 075      34 141        +66
  csv2.csv                 25 390      25 827       +437
  cloud.ply               227 300     230 683     +3 383
  mesh.obj                 18 352      18 352          0
  points.las              139 829     152 414    +12 585
  voxels.bin               11 172      11 172          0
  slices.bin              295 857     295 857          0
  all 12                1 105 724   1 126 789    +21 065  (+1.90 %)

Two thirds of the loss is one file: `points.las`, where Brotli reads the point records better than
MOC's literal and match model does. `volume3d.bin` loses 78 % and `raster.bin` 0.5 %; the six files
where the search already won ship byte-identical.

**What the delta container buys back.** A full grid on the delta stream, measured on the same
files, reaches 8 749 B on `volume3d.bin` and 112 154 B on `raster.bin`. Running the winner's own
combo plus the usual refinement on that stream is nearly as good and costs one candidate, not a
grid: 9 012 B and 112 154 B. Against the plain search that is 1 077 B and 699 B, and it is why the
delta candidate is in the engine at all. It is gated twice, because a second pass is not free:
from 64 KiB up, and only when a byte-histogram test (`_delta_hint`) says the delta's entropy is
lower than the raw bytes'. On the twelve files the test answers yes for `raster.bin`,
`volume3d.bin` and `voxels.bin` and no for the other nine, which matches where the delta wins;
`voxels.bin` keeps the plain container because the delta's is larger there.

**What the page shows.** One row, `MOC 5.0 (engine, <tag>)`, its size, its time and PASS or FAIL,
then the three metrics and a working Save button. GZIP and DEFLATE are gone from the table, and so
are the `verdictFor` sentences and the cheap/search pair of statuses. The MOC5S1 block stream left
the page as well: it wrote the browser's deflate in a container, which is the one thing this Part
removes. Files up to 8 MiB go to the engine; above that the page says so and names
`moc5_stream.py`, which writes blocks of any size.

**What the page costs.** Chromium on the deployed preview, 32 KiB of `corpus3d/voxels.bin`: one row
at 7.1 s from the click (the engine's own number is 4.4 s, the rest is the worker boot), 331 B,
tag `search`, PASS. Stop 2 s into a 32 KiB text file: "Stopped by you. Nothing was saved.", no row,
no Save button, Run enabled again. On this host with the site's modules and no C core the same
slice is 2.91 s and 331 B.

**What was tried and refused: a smaller grid for speed.** Part 68 also measured whether the page
can run fewer candidates. Dropping the two literal-model-1 combos reproduces every size except
`cloud.ply`, where it costs 10 108 B (+4.4 %), because that file's winner is (1, 2, 1, 6);
dropping literal model 0 costs `volume3d.bin` 1 077 B. The page path on 32 KiB was 3.55 s -> 2.55 s
on the voxels slice and 4.17 s -> 2.56 s on text for those bytes, which is not a trade this Part
takes. So the grid is unchanged, and no speed claim is made.

**Tests.** `python3 tests.py`: 73, OK. New in `MocOnlyTests`: every `moc_only` container is a MOC5
mode and never deflate, Brotli or a filter mode; mode 8 round-trips; a nested mode 8 is refused;
`_delta_hint` reads a ramp and refuses noise; the 64 KiB floor holds. `site/sync_py.py --check`
passes and `node --check` passes on the page module and the worker.

**Not measured.** Pyodide's speed against this host (unchanged from Part 66), the 8 MiB ceiling on
the page, and the delta pass on a file between 64 KiB and 128 KiB, where the screening threshold
does not apply.

## Part 69 — A full speed test, the dead weight out, and a launcher

**The full speed test.** Part 68 measured sizes, and only one timing per file, from a script that
printed the encode time and nothing else. `runs/speed_full.py` times all twelve files twice through
`moc5_rc.moc_only` (native C core, `jobs=1`, level 9), decodes every container and compares it with
the input, and keeps the faster round. Host: Linux 7.0.0, CPython 3.12.3, 4 vCPU.

| file | bytes | packed | tag | enc s | dec s | enc KB/s | dec MB/s |
| --- | --- | --- | --- | --- | --- | --- | --- |
| corpus/text.bin | 161 752 | 37 010 | search | 7.32 | 0.22 | 21.6 | 0.73 |
| corpus/table.csv | 157 372 | 166 | table | 8.85 | 0.04 | 17.4 | 4.42 |
| corpus/raster.bin | 262 144 | 112 154 | delta+search | 17.50 | 0.38 | 14.6 | 0.69 |
| corpus/volume3d.bin | 262 144 | 9 012 | delta+search | 9.65 | 0.23 | 26.5 | 1.12 |
| corpus/noise.bin | 200 000 | 200 001 | stored | 0.00 | 0.00 | — | — |
| holdout/text2.bin | 161 752 | 34 141 | search | 6.71 | 0.16 | 23.5 | 0.99 |
| holdout/csv2.csv | 161 087 | 25 827 | table | 17.63 | 0.11 | 8.9 | 1.44 |
| corpus3d/cloud.ply | 252 119 | 230 683 | search | 47.31 | 3.84 | 5.2 | 0.07 |
| corpus3d/mesh.obj | 192 363 | 18 352 | search | 5.91 | 0.20 | 31.8 | 0.97 |
| corpus3d/points.las | 249 227 | 152 414 | search | 29.07 | 0.45 | 8.4 | 0.55 |
| corpus3d/voxels.bin | 262 144 | 11 172 | search | 5.97 | 0.16 | 42.9 | 1.68 |
| corpus3d/slices.bin | 884 736 | 295 857 | search | 50.76 | 1.50 | 17.0 | 0.59 |
| **all 12** | **3 206 840** | **1 126 789** | | **206.68** | **7.29** | **15.2** | **0.44** |

Every decode returned the input, so the sizes are the Part 68 sizes and the times are new. Encode is
15.2 KB/s over the set and decode 0.44 MB/s, a 28x gap; the search does the work, the decoder reads a
byte stream. `corpus/noise.bin` is the stored form: no encode at all, so its throughput line is
meaningless and is left out. `corpus3d/cloud.ply` decodes at 0.07 MB/s, 20x slower than any other
file, because its container is the literal-model-heavy mode 4 and its matches are long; the same
file also costs the most encode time per byte (5.2 KB/s). The slowest file by wall clock is
`corpus3d/slices.bin` at 50.8 s, because it is 884 736 B.

**The page path, measured the same way.** `runs/speed_page.py` runs the site's modules with
`MOC5_NO_C=1`, which is the path Pyodide takes, on the two 32 KiB slices:

| slice | bytes | packed | enc s | dec s | enc KB/s | dec MB/s |
| --- | --- | --- | --- | --- | --- | --- |
| runs/vox32k.bin | 32 768 | 331 | 2.75 | 0.09 | 11.6 | 0.37 |
| runs/text32k.bin | 32 768 | 9 016 | 59.34 | 2.91 | 0.54 | 0.011 |

The C core is worth 3.8x on the voxel slice (43.9 KB/s against 11.6) and 40x on text (21.6 against
0.54). Pyodide cannot load it, so the tab pays the slow number.

**The ceiling came down from 8 MiB to 64 KiB.** At 0.54 KB/s on text an 8 MiB file would run for
about 4.3 hours in a tab, and the page's own estimate would say so (19 661 s) while still offering
the Run button. 64 KiB is about 2 minutes of text and 6 seconds of a voxel slice on this host. Files
above 64 KB are still handled by `python3 moc5_stream.py`, which the page names.

**What fresh eyes took out.** Each item is dead code, not a behaviour change, and the sizes are exact:

| item | bytes |
| --- | --- |
| `site/public/stream.js`, the block-stream writer the page stopped importing in Part 68 | 11 471 |
| `site/check_stream.mjs`, which only tested that file | 2 557 |
| `run` / `run_file` aliases in `site/public/py/engine.py` (the worker calls `search_file`) | 10 lines |
| the `phase` field the page sent and the worker never read | 2 lines |
| the `a.btn` CSS rule, dead since the GitHub links were commented out | 4 lines |
| the README paragraph that still described the GZIP rows, the block stream and the checkbox | 1 paragraph |

The worker also stopped loading the `brotli` Pyodide package: the engine never builds a mode-5
container and its own containers decode without it. That should save one download and some memory
in the tab, but the saving is not measured, so no number is claimed.

**The launcher.** `launch.py` is the one entry point. `python3 launch.py` compresses a built-in
sample and prints the live page; `python3 launch.py myfile.bin` writes `myfile.bin.moc5` next to it.
On GitHub, `.github/workflows/launch.yml` runs it from the Actions tab ("Launch MOC 5.0" → Run
workflow, with an optional text input), writes the numbers to the run summary and uploads the
container as the artifact `moc5-container`. The README links both.

**Checks.** `python3 tests.py`: 73, OK, in 39.0 s. `site/sync_py.py --check` passes. `node --check`
passes on the page module and the worker. `python3 launch.py`: 7 840 B → 75 B, tag `search`, 0.48 s,
PASS. `python3 launch.py corpus3d/mesh.obj`: 192 363 B → 18 352 B, 5.96 s, PASS, the Part 68 size.

**Not measured.** Pyodide against this host (the same gap as Parts 66–68). The GitHub workflow has
not been run: this machine cannot start an Actions job, so its first real run is the owner's.

## Part 70 — the page's 64 KiB limit becomes a measured probe

**The limit was in the wrong unit.** Part 69 stopped the page at 64 KiB because the search is slow in a
tab. Size is one input to that cost, not the cost itself. On the preview page, with the Part 68 engine
in Pyodide, a 256 KB voxel file probed in 22.7 s and then finished the whole search in 29.6 s to
8 802 B, byte-identical. Part 69's page refused it before it started. At the same time the page would
have started a 64 KB text file that needs about 140 s here. Part 70 removes the ceiling and plans each
run from a measurement of the file.

**A small slice of the file does not predict the search.** Three probes were measured on this host
with the page's path (`MOC5_NO_C=1`, `jobs=1`, level 9), against the full `moc_only` run:

| probe | volume3d.bin | voxels.bin | text.bin | cloud.ply |
| --- | --- | --- | --- | --- |
| 8 KiB prefix (`runs/probe_scale.py`) | 338 s predicted for a 15 s file (0.04x) | 6.8 s for a 47 s file (6.9x) | 239 s for a 130 s file (0.55x) | 597 s for a 411 s file (0.69x) |
| 8 KiB in 16-32 chunks spread through the file (`runs/probe_kind.py`) | 295-363 s for 15 s (0.04-0.05x) | 96-134 s for 48 s (0.36-0.50x) | 231-275 s for 134 s (0.47-0.58x) | 625-691 s for 436 s (0.63-0.70x) |
| 64 KiB prefix (`runs/probe64.py`) | 281 s for 15 s (0.05x) | 164 s for 51 s (0.31x) | not run | not run |

The spread runs both ways by two orders of magnitude, so no slice size and no constant repairs it. The
reason is in the data: `voxels.bin` starts flat, so its first 16 KiB packs to 33 B and the search learns
nothing, while the whole file is noisy and costs 53.8 s. `volume3d.bin` goes the other way: its first
64 KiB is the hard part (70.5 s), and the whole file chooses the delta candidate and finishes in 15.0 s.

**The probe that reads every byte once.** `engine.probe_file` ranks the geometry the search would rank
(`rank_predictors`) and encodes that geometry's screen candidate once over the whole file
(`lz_best` with `SCREEN_COMBO`, no refinement). It returns the seconds it took, the bytes that one
container came to, and whether the search will also run the column-major table transform
(`moc5_tab.encode`, 28 ms on `table.csv`). Because it reads all the bytes, its seconds follow the
data's own rate and size. `runs/probe_one.py`, one process at a time:

| file | bytes | rank s | one candidate s | probe s | full search s | factor | full tag |
| --- | --- | --- | --- | --- | --- | --- | --- |
| corpus/volume3d.bin | 262 144 | 3.94 | 8.44 | 12.37 | 16.60 | 1.34 | delta+search |
| corpus3d/voxels.bin | 262 144 | 3.01 | 10.75 | 13.76 | 53.78 | 3.91 | search |
| corpus3d/mesh.obj | 192 363 | 2.55 | 44.33 | 46.88 | 157.96 | 3.37 | search |
| corpus/raster.bin | 262 144 | 3.45 | 153.24 | 156.69 | 505.08 | 3.22 | delta+search |
| corpus3d/cloud.ply | 252 119 | 2.38 | 113.94 | 116.31 | 330.36 | 2.84 | search |
| corpus/table.csv | 157 372 | 2.16 | 36.87 | 39.03 | 233.07 | 5.97 | table |
| corpus/text.bin | 161 752 | 2.16 | 41.67 | 43.83 | 258.52 | 5.90 | search |

The factor is 1.34-3.91 for the five files without the table transform and 5.90-5.97 for the two that
run two searches (the table one, and text in this run; text measured 3.0x in two other runs, see below).
The page uses 4 and 6, the measured maxima rounded up, and never a larger one: a larger factor refuses
files that fit, and that is the failure the owner reported.

**The rule on the page.** Up to 64 KiB the page runs the search directly. Above it, it times the probe,
shows it as the first table row (its bytes, its milliseconds, "measured"), and estimates the search at
`PROBE_FACTOR` times the probe (4, or 6 when the probe reports the table transform). It runs the search
only when that estimate is at most 120 s. A refused file keeps the probe row on screen and the status
line gives the three numbers: the bytes read and packed by the probe, its seconds, and the estimated
seconds for the search. The probe is not counted against the 120 s, because it is the measurement, not
the job; the run button and Stop work exactly as before, and Stop ends the worker mid-probe.

**What the probe costs.** It is not free, and it is not meant to be: on the measurements above it is
17 % (`table.csv`) to 75 % (`volume3d.bin`) of the search. A file that will be refused pays that probe
first — 65.4 s for `text.bin`, 32.0 s for the 64.03 KB CSV on the live page. That cost is the price of
a number that comes from the file instead of a guess by size.

**Live page, Chromium, on the preview (Part 70 deploys `70-prev-probe-04`).** `?v=` was changed on
each navigation so nothing came from the cache:

| file | bytes | probe | result | wall from the click |
| --- | --- | --- | --- | --- |
| runs/vox32k.bin | 32 768 | none (at or below 64 KiB) | 331 B in 3.3 s, PASS, one row | 5 s |
| sample.bin (random, page chip) | 2 097 152 | 2.00 MB in 50 ms | stored 2.00 MB in 0.05 s, PASS | 1 s |
| corpus/volume3d.bin | 262 144 | 12.14 KB in 22.7 s | 8 802 B in 29.6 s, delta+search, PASS | 56 s |
| corpus/text.bin | 161 752 | 36.61 KB in 65.4 s | refused: search estimated 262 s | 68 s |
| runs/table70k.csv | 65 565 | 8.04 KB in 32.0 s | refused: 6 x 32.0 = 192 s, table transform | 35 s |

The 256 KB run is the owner's case: the page took the file and finished it in 56 s. Its status line
promised "about 91 s" for the search (4 x 22.7 s) and the search took 29.6 s, so the estimate errs high,
as the rounded-up factor intends. The console had one message, a 404 for `favicon.ico`; Pyodide logged
`Loading lzma` and `Loaded lzma`.

**What was removed, and what the remaining cap is.** The 64 KiB ceiling (`ENGINE_MAX`), the
`ENGINE_SECONDS_FIXED` / `ENGINE_SECONDS_PER_KB` fit and `engineEstimate` are gone; the probe replaced
them with a measurement. The page still needs the whole file in the tab and in Pyodide's memory, so a
64 MB cap (`MEMORY_MAX`) replaces the byte ceiling. Its message is about memory, not speed. The page's
"text, about 3 MB" test chip became "text, 128 KB": with a probe on every byte, a 3 MB sample would
spend minutes in the probe before it was refused.

**Checks.** `python3 tests.py`: 73, OK, in 26.7 s. `site/sync_py.py --check` passes. `node --check`
passes on the page module and the worker. The five live runs in the table above, plus the earlier
256 KB run on deploy `70-prev-probe-03` (probe 23.0 s, search 30.4 s, 8 802 B, PASS).

**Not measured or not steady.** Pyodide is not compared with this host on the whole corpus; the live
table is the only Pyodide measurement. This box's wall times move between runs on the same file:
`text.bin`'s full search reads 130.5 s, 134.2 s and 258.5 s in three runs, and its factor was measured
once, at 5.90x. The factors are trends, and the page's 4 and 6 are the measured maxima. The probe's accuracy on
a file whose first 64 KiB is unlike the rest of it is not measured beyond `volume3d.bin`, whose probe
factor (1.34) is the lowest of the seven.

## Part 71 — MOC5 is the only encoder that writes a shipped file

**The rule.** A file a visitor keeps comes from MOC's own codec or from the stored form. Deflate,
Brotli and LZMA stay, but only as numbers in the comparison bench. No block and no file is handed to
another compressor when MOC struggles: the bytes are stored instead. This closes the last path where
the production output could be deflate or Brotli without saying so.

**One production encoder.** `moc5_rc.production(data, effort)` is now the single authority.
`effort="search"` runs `moc_only` (the search, the 1-D delta, the table transform, the stored form);
`effort="fast"` runs the range coder over two geometry choices. Both are MOC's code, both are
decoded by `decompress_lz`. The page (`engine.py`), `launch.py`, the block stream and the bench page
all go through it. `moc5_stream.moc_block` compares its answer with the raw block, so a block MOC
cannot shrink is stored unchanged, and `compress_stream` decodes its own output before it reports
success (the writer's check, not only the trailer hash).

**What stayed, and why.** `moc5_volume.pick_container`, `moc5_rc.ship_best` and
`moc5_rc.cheap_best` can still answer with deflate, Brotli or LZMA. They are now marked
benchmark-only in their docstrings, because the comparison boards need them. `moc5_volume.compress`
defaults to `fallback=False`, so it no longer hands its result to Brotli or LZMA unless a benchmark
asks. The reader is unchanged: modes 2, 5 and 7 still decode, and so does an old stream that carries
deflate blocks (`TAG_DEFLATE`), so a file written by an earlier version still opens.

**The block stream, measured.** `moc5_stream.py` used to default to `deflate`: its `moc5` codec ran
defflate first and then tried MOC only on blocks under 256 KiB, which on the default 1 MiB block
meant never. The default is now `codec="moc5"`, and every block is MOC's own codec. Same writer,
same 1 MiB blocks, `MOC5_NO_C=1` on this host (no C core), encode only, no verify:

| file | bytes | deflate stream | s | MOC-only fast | s | vs deflate |
| --- | --- | --- | --- | --- | --- | --- |
| `corpus/text.bin` | 161 752 | 43 985 | 0.0 | 90 856 | 0.9 | +106.6 % |
| `corpus/table.csv` | 157 372 | 42 959 | 0.0 | 97 847 | 0.9 | +127.8 % |
| `corpus/volume3d.bin` | 262 144 | 74 282 | 0.0 | 48 977 | 0.8 | −34.1 % |
| `corpus/raster.bin` | 262 144 | 180 568 | 0.0 | 134 883 | 1.6 | −25.3 % |
| `corpus/noise.bin` | 200 000 | 200 065 | 1.6 | 200 065 | 1.6 | 0.0 % |
| `corpus3d/voxels.bin` | 262 144 | 35 321 | 0.5 | 28 064 | 0.5 | −20.5 % |
| `corpus3d/slices.bin` | 884 736 | 441 855 | 0.1 | 621 637 | 5.9 | +40.7 % |
| **total** | **2 190 292** | **1 019 035** | | **1 222 329** | **13 s** | **+19.9 %** |

So the MOC-only block stream is 19.9 % larger than the deflate stream it replaces, and it encodes at
about 0.17 MB/s instead of about 44 MB/s. That is the price of the rule, not a measurement error: on
photo-like and volume data MOC wins by 20–34 %, on text and tables it loses by 2×. A large text file
is therefore bigger than before. The old path is still there as `--codec deflate`, for the bench and
for a reader to reproduce the numbers above.

**Why the range coder and not the search.** The search is what makes MOC good on text (37 010 B on
`text.bin`, 16 % under deflate) and unbeatable on a table (166 B), but its cost is minutes per MiB.
Whole-file `moc_only` on this host, no C core:

| file | bytes | MOC-only search | s | zlib -9 for reference |
| --- | --- | --- | --- | --- |
| `corpus/text.bin` | 161 752 | 37 010 (search) | 140.1 | 43 920 |
| `corpus/table.csv` | 157 372 | 166 (table) | 198.1 | 42 894 |
| `corpus/volume3d.bin` | 262 144 | 9 012 (delta+search) | 19.0 | 74 217 |

The job was stopped after these three: `raster.bin` was still in its search after about 4.8 minutes.
For scale, 140 s for 158 KiB is about 15 minutes per MiB, so the stream's `--effort search` cuts its
blocks to `--moc5-limit` (256 KiB) and is meant for small inputs, not for a large file. The range
coder's two geometry choices come from the same measurement: raw bytes win on text (90 791 vs
137 422 for the median predictor), `table.csv` (97 782 vs 109 620) and `voxels.bin` (27 999 vs
33 848), while the median predictor wins on `volume3d.bin` (48 912 vs 90 815) and `raster.bin`
(134 818 vs 215 597). `slices.bin` keeps raw (621 572 vs 794 749). So both are tried and the smaller
one ships.

**The bench keeps its rivals.** `serve_bench.py` now ships `moc_only` and reports deflate, Brotli q11
and LZMA -9e as separate numbers (`zlib`, `brotli`, `lzma` in the JSON, three "competitor" rows on
the page). Those numbers never enter a container. The large-file endpoint uses the MOC-only stream.

**The lab page.** `lab/index.html` used to download the smallest row, which could be GZIP or
Deflate. It now shows those rows as competitors and saves MOC's container instead
(`Download MOC 5.0 container`, `.moc5`). Live on the preview, a 300-byte text slice gave MOC 203 B,
GZIP 200 B and Deflate 188 B, and the button offered `t2k71.bin.moc5`, not the smaller Deflate file.
On `/simple` the same bytes gave 203 B with "deflate -9 (competitor) 213 B", "brotli q11
(competitor) 222 B" and "lzma -9e (competitor) 288 B", and the round trip read byte-identical.

**Tests.** Eight new checks in `ProductionOnlyTests`: one input of each kind the plan names (text,
image, CSV, volume, random, empty) round-trips through the stream; a 50 KB file is MOC or stored,
block by block; the comparison chooser raises if the stream or the bench calls it; `codec="deflate"`
still works when named; an old deflate stream still decodes; `--effort search` cuts its block to the
limit; and the page and the launcher use the production encoder. Two more in `StreamTests`: the
default codec is `moc5`/`fast` and the first record is MOC, and the MOC stream never grows past the
stored size. `python3 tests.py` reads 84 tests, OK, in 169.9 s (204.7 s while a second CPU-heavy job
ran).

**Review fixes in the same part.** Two production paths still handed bytes to a competitor. The
README's own quickstart, `python3 moc5_rc.py compress`, called `ship_best`, so it could write deflate or
Brotli; it calls `moc_only` now. The results board's MOC5 column called the same function, so its "MOC5"
size could be deflate when deflate was smaller; it calls `moc_only` too, and its docstring says why. The
review also found three smaller faults: `production()` ran the search for an unknown `effort` instead of
refusing it, `compress_stream` could write a `moc5_limit` below 1024 bytes that its own reader rejects,
and the CLI left its files open (the test run printed `ResourceWarning`). All three are fixed, and a new
test runs the `compress` command and checks the container mode.

The stale text is corrected: `serve_bench.py` said the stream used deflate per block and that `/api/run`
ran the old pipeline; `moc5_volume.py` said `compress` always compared against a deflate fallback;
the README said the container was whichever of the search, deflate and Brotli was smallest, that the lab
page downloads the smallest container, and printed a results table as if its deflate fallback were still
current; and the chooser test was described as shared by both CLI paths. Those Parts (42, 48, 43) stay as
they were written, because each records what was true then; Part 71 is where the change is stated.

**Not measured.** The stream table is the fast effort only; no large file was encoded with
`--effort search` beyond the 882 KB `slices.bin` block test. The 5 GiB sparse-file figure in Part 45
was measured with the deflate stream and is not re-measured under MOC-only, so a large file's encode
rate with the new default is the corpus rate above (0.17 MB/s), not 230 MB/s. The C core would move
the fast effort only a little: the range coder is Python in both copies.

## Part 72 — strict isolation audit: the file is MOC's, the rulers are not

**Question.** Part 71 made `moc_only` the production encoder. Can an outside codec still write a shipped
byte, or decide what MOC ships? `runs/isolation_audit.py` answers it in three modes, each running nine
production entry points (`production` search/fast, `moc_only`, the `moc5_rc.py compress` command,
`launch.compress`, `moc5_stream.compress_stream`, `serve_bench.run`, the board's `_moc5`, and the page's
`engine.search`) on six inputs (text, CSV, 1 KB raster, 4.8 KB volume, 17 KiB random so the size gates
run, empty). The comparison choosers are always replaced by a stub that raises, because the bench may
use the rivals; the file may not.

| mode | what it does | result |
| --- | --- | --- |
| `count` | wraps zlib, bz2, lzma and brotli's encoders and records the call sites | 2 370 calls, all zlib, 0 brotli, 0 lzma |
| `block` | choosers off, checks every container's mode | **PASS**: 0 path failures, modes 3, 4, 6, stored and stream-tag 2 only |
| `strict` | the same, and every external encoder raises | **FAIL**: 42 path/input pairs, every one at `moc5_rc.py:701` (the size gate) or `moc5_volume.py:478` (the geometry ranker) |

The stream's default fast effort passes `strict` because it does not run the gate; `--effort search`
would go through it.

**The shipped bytes are clean.** In `block` mode all nine paths ran on all six inputs, every container
decoded byte for byte, and the only modes seen were the range coder (3), ROLZ (4), the table transform
(6), the stored form, and MOC records in the block stream. No deflate (2), Brotli (5) or filter (7)
container appeared. Old files still open with the rivals switched off: mode 2, 3, 4, 5, 7, 8 and a block
stream with a deflate record all rebuilt their input, because decoding uses `zlib.decompress`, not
`zlib.compress`.

**The rulers are not MOC's yet.** `strict` fails in exactly two places, and neither can write a byte:

| site | calls in the audit | what it decides |
| --- | --- | --- |
| `moc5_rc.incompressible` (`moc5_rc.py:701`) | 14 | whether the search runs at all; if not, the stored form ships |
| `moc5_rc.not_worth_searching` (`moc5_rc.py:722`) | 4 | the same, for fast mode and its 10 % bar |
| `moc5_volume.compress` (`moc5_volume.py:478`), reached from `rank_predictors` | 2 352 | which geometry and axis the search tries first |

All three run deflate at level 1 as a cheap stand-in for "is there structure here?". They change which
geometry MOC searches and whether MOC searches, so a file's size can depend on them, but they never
contribute a byte to the container. Pruning (`_geometry_prefix_size`, 128 KiB and up) already uses MOC's
own `encode_lz`, so it adds no call; the audit's small inputs do not reach it, and a 158 KB search was
counted separately: 72 ranker calls, one gate call, and no call from pruning, with the same 37 010 B
container as before.

**A MOC-only gate was tried and rejected, with numbers.** Replacing `zlib.compress(data, 1)` with a
64 KiB range-coder probe matched the deflate gate on seven of the eight files it was measured on. It
failed on `corpus3d/cloud.ply`: the first 64 KiB is 102.1 % of its size under the range coder (102.4 %
with the median predictor) but 92.6 % under deflate -1, so the MOC-only gate would call the file
incompressible, skip the search, and ship 252 119 B stored where the search finds a smaller container.
The deflate gate stays, and the docstrings of both gates now say they are rulers, not encoders.

**One bug found.** `serve_bench.run` did `rivals["zlib"] + HEADER.size` without checking for `None`, so a
missing competitor crashed the bench page; `brotli` was guarded and `lzma` was not. All three are guarded
now. The audit found it because its stub returns `None` sizes.

**What this does and does not prove.** No production path can put a rival's bytes in a file, and a file
MOC cannot shrink is stored (one tag byte, no compression). MOC's choice of geometry and its decision to
skip a search are still made with deflate as the ruler. The next milestone is a MOC-native ranker and
gate: it changes which geometry the search picks, so it needs a corpus run before it ships, and the
numbers above are the baseline it must beat.

**Tests.** Four checks in `IsolationTests` (13.1 s): every production entry ships MOC or stored for five
kinds of input; the stream has no deflate record; `serve_bench.run` ships a MOC container while it
measures rivals; and incompressible input ships the stored form. The full suite reads 88 tests, OK, in
177.1 s. The audit script lives in `runs/`, which
is not committed, so the suite carries the durable version of the check.

**Not measured.** The audit inputs are small; only the 158 KB count above exercises pruning. The ranking
comparison between deflate and the range coder is one file (`cloud.ply`) and one prefix. No full corpus
run was made with a MOC-native ranker, because that would change shipped sizes and needs its own part.

## Part 73 — the Universal architecture becomes the standard

Part 72 ended with a clear result: the file is MOC's, the rulers are not. This part changes no code. It
fixes the architecture that every later change must fit, so the next change is a choice inside a
structure instead of another feature.

**Direction: Universal.** `docs/moc5_architecture.md` is now the official standard: one engine, any
file, lossless. Six systems (universal intake, analysis, transformation, MOC5 coding, container,
decoder), one production boundary (`moc5_rc.production`), seven invariants, the container mode table,
and a seven-phase roadmap. The rule: every file goes through the MOC5 engine, and no external
compressor makes a production decision or writes a shipped byte. Raw storage is the fallback.

The roadmap is recorded with the real position of each phase, and the first one is unfinished: shipped
bytes are already MOC-only, but the search still uses two deflate rulers to decide *where* to search
(2 352 calls in `rank_predictors`, 14 in `incompressible`, 4 in `not_worth_searching`). Phase 1 is
locked to that and to the container's missing integrity and version fields.

Two corrections to the starting picture, both from reading the code rather than assuming: the 3-D
arrangement and X/Y/Z prediction already ship in production (modes 3 and 4 carry `gx, gy`, and the
decoder derives `nz` from `n`), so Phase 2 starts from a working base; and the directional permutation
(mode 0) is real but benchmark-only, because its container is deflate.

**Status.** No code changed, so there is nothing new to measure; the suite still reads 88 tests, OK.
**Open.** The standard names the target shape. It does not claim the current code meets it: two rulers,
no checksum in the single-file container, and no block index.

