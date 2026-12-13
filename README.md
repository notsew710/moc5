# MOC 5.0 — 3D volumetric lossless compression engine

[**Launch Omni's Core →**](https://omni-s-core-wf0hga.freebuff.site/) — the page runs this codec in
 your browser. From GitHub: **Actions → "Launch MOC 5.0" → Run workflow** runs `launch.py`, which
 writes the numbers to the run summary and uploads the container. `python3 launch.py myfile.bin`
 does the same on your own machine.

A research codec. Bytes are laid out as a 3D volume, transformed by a volumetric predictor
(differencing along x / y / z, a median predictor, or a per-block chosen axis), and then coded
by an adaptive binary range coder with three model layers. DEFLATE is kept for comparison and for
reading old containers; it does not produce a new file (Part 71):

```
file bytes
   │  geometry: cube, flat strip or square slab (nx, ny, nz) — searched, stored in the header
   ▼
predictor:  x | y | z | avg | median | per-1KiB-block adaptive      → residual stream
   │
   ▼
coder:      deflate (level 9)                     ← comparison only (Part 71)
            range coder + local-activity context  ← layer 1
            + order-N context prediction          ← layer 2
            + ROLZ match tokens (len, candidate)   ← layer 3
            + order-N literal context model        ← mode 4, chosen per file
   ▼
container: 24-byte header + body
```

Every mode is verified to round-trip: `decompress(compress(x)) == x`.

## Recent changes

- **Universal architecture adopted** (Part 73): [`docs/moc5_architecture.md`](docs/moc5_architecture.md)
  is now the official standard. One engine, any file, lossless: six systems (intake, analysis,
  transformation, coding, container, decoder), one production boundary (`moc5_rc.production`), seven
  invariants, and a seven-phase roadmap with the true position of each phase. The first task is named:
  two deflate rulers inside the production search (2 352 calls from `rank_predictors`, 18 from the two
  gates) must become MOC-native. No code changed.
- **Strict isolation audit** (Part 72): nine production entry points ran on six inputs with the
  comparison choosers replaced by a stub that raises. Every container came out as MOC's own (modes 3,
  4, 6, stored, or a MOC record in the block stream), and old files still decoded with the rivals
  blocked (modes 2, 3, 4, 5, 7, 8 and a deflate block stream). A stricter run, with every external
  encoder raising, fails in two places only: the size gate and the geometry ranker still use deflate
  level 1 as a ruler. They cannot write a byte, but they decide whether and where MOC searches. A
  range-coder gate was measured and rejected: the first 64 KB of `corpus3d/cloud.ply` is 102.1 % of its
  size under the range coder but 92.6 % under deflate -1, so it would skip a search that saves the file.
  The audit also found and fixed a `None` crash in `serve_bench.run` when a competitor size is missing.
- **MOC5 is the only encoder that writes a shipped file** (Part 71): `moc5_rc.production` is the
  single production authority (`moc_only` for the search, the range coder for a large file's blocks),
  and the block stream stores a block MOC cannot shrink instead of handing it to deflate. The stream's
  default codec is now `moc5`; `--codec deflate` still exists for the bench. On the corpus at 1 MiB
  blocks the MOC-only stream is 19.9 % larger than the old deflate stream (1222 329 vs 1019 035 B),
  because text costs +106.6 % and a CSV +127.8 %, while volume3d saves 34.1 %, a raster 25.3 % and
  voxels 20.5 %. Brotli, LZMA and deflate now appear only as competitor numbers in `serve_bench.py`;
  `pick_container`, `ship_best` and `cheap_best` are marked benchmark-only. The lab page still shows
  GZIP and Deflate, but its download button now saves MOC's container, not the smallest row. A reader
  still decodes the old deflate containers and streams.
- **The page's byte limit is now a measured probe** (Part 70): above 64 KB the page times one
  candidate over every byte of the file (`engine.probe_file`) and shows it as a probe row, then runs
  the search only when 4x that time (6x when the table transform runs) fits 120 s. A small slice
  could not predict the search: a 64 KiB prefix of `corpus/volume3d.bin` took 70.5 s while its whole
  search took 15.0 s, and a prefix of `corpus3d/voxels.bin` took 0.3 s while its whole file took
  53.8 s. Measured over seven files, one candidate costs 1.34x to 5.97x less than the full search. On
  the live page a 256 KB voxel file probed in 22.7 s and searched in 29.6 s to 8 802 B, PASS, where
  Part 69 refused it; a 158 KB text file was refused after a 65.4 s probe (search estimated 262 s).
  Removed the `ENGINE_MAX` ceiling and the seconds-per-KB estimate; the page now caps by memory
  (64 MB), not by bytes.
- **Full speed test, dead weight out, launcher** (Part 69): all twelve files, twice, decode checked:
  3 206 840 B → 1 126 789 B at 15.2 KB/s encode and 0.44 MB/s decode (C core, 4 vCPU); the page
  path without C is 11.6 KB/s on a voxel slice and 0.54 KB/s on text. Removed `site/public/stream.js`
  (11 471 B) and its check, the dead `run`/`run_file` aliases, the unused `phase` field, a dead CSS
  rule and the `brotli` package load. The page ceiling came down from 8 MiB to 64 KiB, because 8 MiB
  of text would take about 4.3 hours in a tab. `python3 launch.py` compresses a file or the sample;
  the "Launch MOC 5.0" workflow does the same from the GitHub Actions tab.
- **C ROLZ loop**: the whole range-coded encode now runs in `moc5_lit.c`, so the match flags,
  lengths and slot indices no longer cross ctypes one at a time. `lz_best_file` over six files
  fell 132.8 s -> 62.7 s (2.1x) with byte-identical containers (Part 54).
- **Lazy parse, chosen per file**: a one-byte lookahead, kept only when it encodes smaller.
  853 B (0.35 %) off the range-coder container total; `holdout/csv2.csv` keeps greedy, which is
  229 B better there.
- **Literal mode 4** (adaptive-rate counters) is in the default grid: text.bin -6.9 %.
- **Table transform** (`moc5_tab.py`): rectangular comma-separated text is rewritten as
  column streams with numeric fields delta-coded before the search (container mode 6).
  Files that are not plain tables are untouched.
- **Stored form**: a one-byte tag plus the raw bytes, so incompressible input costs 1 byte.
- **Search pruning**: on inputs of 128 KiB or more, geometries and candidates are screened on
  the first 64 KiB and only the near-best go on to a full encode. Sizes on the corpus are
  unchanged; encode time drops 2-2.5x.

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

python3 moc5_rc.py compress myfile.bin out.moc5r                # ROLZ + literal model, default grid
python3 moc5_rc.py compress myfile.bin out.moc5s --grid size    # the 12-candidate size grid
python3 moc5_rc.py compress photo.png out.moc5f --fast           # packed files skip the search (Part 40)

python3 moc5_stream.py compress big.bin big.moc5s                # any size, 1 MiB blocks (Part 41)
python3 moc5_stream.py decompress big.moc5s back.bin             # checks the sha256 trailer
python3 moc5_rc.py decompress out.moc5r back.bin                # reads modes 2, 3 and 4

# 4. run the regression tests
python3 tests.py -v

# 5. the results browser: leaderboard + a live test of your own file
python3 board/server.py --port 3000
```

`lzbench` tries dozens of configurations per file and keeps the smallest, so it is the slow one
(~8 minutes for the ~1 MB corpus, almost all of it the search). Everything else is seconds.

## Results browser

`board/server.py` is a stdlib-only server (no dependencies) that reads the tables in `results/`
and serves them as a page: the corpus total, the per-class leaderboard with the best cell in each
row marked, encode/decode speed, and the configuration that shipped for each corpus file. It also
runs a live test: drop a file (up to 256 KiB) or pick a corpus sample, and it compresses it with
MOC5's default grid plus every reference codec installed here (zlib, lzma, bzip2, brotli), checks
each round trip, and shows sizes and times. The MOC5 row comes from `moc_only`, the same production
encoder as `python3 moc5_rc.py compress`, so the page cannot disagree with the CLI; the other rows are
competitors and cannot enter a MOC5 file (Part 71).

```bash
python3 board/server.py --port 3000     # then open http://127.0.0.1:3000
```

Nothing is cached or stored: `/api/board` re-parses `results/codec_compare.txt` and
`results/lz_results.txt` on every request, so the page shows whatever the last run wrote.

## Measured results

Corpus: Python stdlib text, a 4 000-row CSV, a 512×512 8-bit raster, a genuine 64³ scalar field,
and a 200 000-byte file of seeded pseudo-random bytes. The corpus is fully deterministic (`NOISE_SEED` in
`build_corpus`), so the sizes below replay byte for byte; only the elapsed times vary by host.
Sizes in bytes, containers include the 24-byte header. This table is the record of a run before Part
71, when a pipeline that would lose fell back to plain deflate; today's encoder stores the input
instead, so nothing expands by more than the one-byte stored tag.

| file | zlib | lzma | pred + deflate | engine (default) | engine (size mode) |
|---|---|---|---|---|---|
| text.bin | 43 920 | 39 188 | 43 944 | **37 010** | 37 010 |
| table.csv | 42 894 | 16 980 | 42 918 | **15 442** | 15 442 |
| raster.bin | 180 503 | 143 748 | 125 692 | **112 853** | 112 853 |
| volume3d.bin | 74 217 | 26 556 | 10 654 | **10 089** | **8 303** |
| noise.bin | 200 071 | 200 072 | 200 095 | 200 095 (deflate, that run) | 200 095 (deflate, that run) |
| **total** | 541 605 | 426 544 | 423 303 | **375 489** (11.3 % / 12.0 %) | **373 703** (11.7 % / 12.4 %) |

Two grids: `LZ_COMBOS` (six candidates, what compression ships) and `LZ_COMBOS_SIZE` (twelve);
`LZ_COMBOS_FULL` (eight) is the pre-Part-32 default, with literal model 2 back in, and runs with
`--grid full`.

The candidate search is the cost — 13 s of candidate encoding for the default grid over the whole
corpus, 138 s for size mode (`results/lz_results.txt`) — and `--jobs N` (or `MOC5_JOBS`) spreads its
encodes over processes:
1.43x on two cores over `text.bin` + `table.csv`, with byte-identical containers, skipped below
128 KiB where the hand-off costs more than it saves. Each grid starts its own pool; sharing one across a
whole file was measured as a wash and reverted, because a pool costs only 0.01–0.14 s to start (Part 34).

Any file works, because the container is exact for any bytes: when the search loses, the file ships as
deflate. A file deflate cannot shrink skips the search already. `--fast` (Part 40) also skips it when
deflate level 1 takes less than 10 % — a PNG, JPEG, archive or video — which trades the last 1–2 % the
search would find there for an answer in about a second. At `?fast=1` the lab page uses that path.

File size is a memory question, not a codec one: `moc5_stream.py` writes independent 1 MiB blocks with a
sha256 trailer, so the input can be as large as the disk while the process holds one block. Measured on
1.07 GB of text: 73.1 % smaller at 32.3 MB/s, 22–25 MiB peak RSS, rebuilt byte for byte. That path does not
search (a few KB/s per block would never finish a large file); the MOC-only stream codes each block with
MOC's range coder, about a second per MiB, and stores a block MOC cannot shrink (Part 71).

Until Part 71 the container also carried Brotli as one more candidate (Part 42): mode 5 is a bare Brotli
payload at quality 11, and `pick_container` shipped whichever of the search's winner, deflate, Brotli and
LZMA was smallest. Mode 5 still decodes, and the bench still measures it, but the production encoder no
longer writes it: a file MOC cannot shrink is stored. Decoding mode 5 needs the `brotli` module; without
it the rest of the codec is unchanged. The price is time: every bench encode that reaches the comparison
pays about 0.7 MB/s for Brotli quality 11.

Until Part 71 the comparison chooser also tried a reversible filter in front of Brotli or LZMA (mode 7):
a byte delta, or a grouping by column for tables. A table repeats down a column and Brotli on the raw bytes
cannot see that, so the filter is what wins there. Measured against bare Brotli quality 11 on the same
files: table.csv 7 608 B against 14 599 B, raster.bin 111 555 against 148 342, volume3d.bin 5 048 against
31 747, voxels.bin 14 082 against 16 575, slices.bin 302 188 against 349 507. On the six files where a
filter does not win, the container is Brotli's own payload plus the 24-byte header. Text is one of them:
36 979 B against 36 968 B. `results/brotli_chase.txt` has the table and the alternatives that lost.

A 200 GB file is not one container: the header holds the length in 32 bits and the decoder refuses
anything over 1 GiB. Since Part 50 that refusal is the writer's too — `moc5_volume.check_input_size`
raises a `ValueError` that names `moc5_stream.py`, instead of a `struct.error` or a dead host. The block
stream carries the size: `u32` per block, `u64` total in the trailer, one block in RAM, and a progress
line on stderr every 10 s. Measured on a 5 GiB sparse file here (past the 4 GiB mark): 5 368 709 120 B
→ 5 236 540 B in 23.3 s at 230 MB/s with 29 MiB peak RSS, and back in 18.7 s with 33 MiB, `cmp` equal.
200 GB is about 14 minutes each way at that rate, by arithmetic. The published page now writes the
container straight to a file you choose when the browser allows it (Chrome, Edge): 1 MiB blocks to
256 MiB, 4 MiB above, then it reads the file back and checks the sha256. The tab holds one block, so
200 GB needs 200 GB of disk and about two hours of browser deflate, not memory. Firefox and Safari keep
the old in-tab path and its 512 MiB stop.

That choice was one function, `moc5_volume.pick_container`, until Part 68/71. It is now the
**comparison** chooser: it answers with the smallest of deflate, Brotli and LZMA, and the bench uses
it to measure those codecs against MOC. Production is `moc5_rc.production` / `moc_only`, which
cannot reach any of them, so a file MOC cannot shrink is stored, never handed off. `moc5_volume.py
decompress` still reads ROLZ, Brotli and LZMA containers, so either command decodes what the other
wrote.
Refinement's 64 KiB screening encodes go to a pool of their own too, 1.4–1.6× on that phase (Part 35),
and so does the size-grid prefix probe, 1.9–2.0× (Part 39).
`serve_bench.py --port 8000` serves the lab page at `/` (`lab/index.html`; `/simple` is the plain card
page from Part 33) where you drop a file of your own, run MOC 5.0 and the browser's gzip/deflate on the
same bytes, and download MOC's container; GZIP and Deflate are competitors on the same bytes (Parts
33–36, 71).
After the grid picks a winner, the encoder refines it: the min_match values (2, 4, 5, 7, 8) and order
neighbours the winning candidate did not carry are screened on a 64 KB prefix, and the one that wins
that prefix is full-encoded and kept only if the stream is smaller (report Part 31). That is what
`table.csv` lives on: 20 654 → 15 442 with the default six candidates, no extra slots. It cost
+27 % encode time (227 s → 289 s of candidate encoding over the corpus) before Part 32 took the grid
from eight candidates to six and hoisted the per-candidate context sweep, and Part 54 moved the
encode loop itself into C: the same search is 13 s of candidate encoding now, with every shipped
size smaller than it was in Part 31. The two files refinement changes decode slower — `text.bin`
0.37 → 0.24 MB/s and `table.csv` 0.37 → 0.20 — because a longer minimum match spends more of the
stream on literals; the corpus-wide figure moves 0.45 → 0.30 MB/s, of which some is host noise (the
unchanged `raster.bin` container also reads slower in that same run).

Size mode adds order 8, which now buys one thing: 1 786 bytes on `volume3d` (10 089 → 8 303, with
literal model 4) at **+979 % encode time** (13 s → 138 s) and 1.33× slower decode on that file
(1.05 → 0.79 MB/s). It no longer buys anything on `text.bin` or `table.csv` — refinement reaches
37 010 and 15 442 from the default grid, and the larger grid ships those same containers. It also gains nothing on a differently shaped CSV (`holdout/csv2.csv`, report Part 17).
Size mode is opt-in: `combos=LZ_COMBOS_SIZE`, or `python3 moc5_rc.py lzbench --grid size`. `lzbench`
prints both totals from one run (`--grid both` is the default; candidates the grids share are encoded
once), each row carrying `enc s` (time spent on that grid's candidates) and `dec MB/s` (measured on the
container that ships), so a trade in either direction cannot hide — see `results/lz_results.txt`.

Neither grid searches blindly: a file deflate -1 cannot compress at all is skipped outright, and the
order-8 candidates only run if they win a 64 KB prefix of the same residual (Part 24). The refinement
uses the same prefix screen, so its own cost is one full encode per round rather than six.

Where it stands, stated plainly:

* **Continuous-tone data (raster): −10.2 %** against the best deflate pipeline, −37.5 % against zlib.
  This is the strongest, most reproducible result against the LZ family and it survives held-out
  halves — but it is not a win over everything: a 2007 context mixer is still ahead (Part 27, whose
  raster margin predates literal mode 3 by 790 bytes).
* **Smooth volumetric data (64³ field): −86.4 %** against zlib, and 5.3 % ahead of the deflate
  pipeline as shipped; letting order 8 pair with literal model 4 takes it to 8 303 (−88.8 %, 22.1 %
  ahead), and that 1 786-byte step is size mode only. The held-out half still flips behind, so treat
  the pipeline comparison as parity either way.
* **CSV: −64.0 %** against zlib as shipped (15 442), and no longer a size-mode story: the default
  grid reaches it with `min_match 8`, found by Part 31's refinement, and size mode's twelve
  candidates now add nothing on this file. The chain is 42 918 (pred + deflate) → 20 654 (literal
  mode 3, Part 30) → 15 442 (refinement). It is 9.1 % *ahead* of `lzma` (16 980) — 1 538 bytes smaller.
  The win is not `table.csv`-shaped: on the differently shaped holdout table
  (`holdout/csv2.csv`) the shipped search reads 34 048 against zlib's 41 883 — 18.7 % ahead, and
  3.2 % *ahead* of `lzma`'s 35 180, where literal model 2 was 8.4 % behind zlib.
* **Text: 15.8 % ahead of zlib** (1.83 vs 2.17 bits/byte). Part 30 measured both halves at +3.2 % /
  +3.0 % against zlib with the shipped geometry; Parts 31 and 54 moved the whole file further down,
  so those halves are conservative. The held-out text file behaves the same way: `holdout/text2.bin`
  reads 34 141 against zlib's 40 008 (14.7 % ahead). It is 5.6 % ahead of `lzma` (39 188) too now, so
  text is a win over both.
* **Literal mode 3 is what ships now.** Nine contexts (order 0/1/2/4/6, sparse skip-gram, word, 2D
  neighbours with a gradient predictor, and an LZP prediction taken from the ROLZ slot table), three
  layer-1 mixers, a layer-2 mixer and the two APM stages; in pure Python it costs 3.1–3.5× literal
  model 2, with the C core (`moc5_lit.c`) it is 2.7–5.5× **faster** than mode 2 was. Raster is the case
  the premise got wrong: its residual is memoryless, so no context set reaches the projected 3.1 bits
  per literal (Part 29), and the 790 bytes it gained are the whole of what is there.
* **Random data: untouched.** Deflate is shipped, +24 bytes of header.

Overall: as shipped, 11.3 % under the best deflate pipeline and 12.0 % under `lzma`; **size mode**
reaches 11.7 % / 12.4 % at the search cost above. The two files that moved most since the Part 31
table are `table.csv` (−5 212 B against the old 20 654) and `text.bin` (−3 463 B against 40 473),
from the merged table transform, refinement, and Part 54's lazy parse.

Against a wider field (competitor totals from `results/codec_compare.txt`, MOC5's column from
today's `results/lz_results.txt`): the corpus total beats zlib (−30.7 %), zstd −19 (−19.3 %),
bzip2 (−9.3 %), xz −9e (−12.1 %) and brotli −11 (−13.0 %), and it is **1.7 % (6 404 bytes) ahead of
lpaq1** (a 2007 context mixer). It still **loses 13.6 % to paq8px −8** (the current reference CM,
330 585 bytes). paq8px is the smallest on four of the five files, so MOC5 wins no class: volumetric
1.53× behind paq8px (6 579 B, with no image or 3D model applied — `default` block; 1.26× in size
mode), raster 14.6 % behind, text 48.3 % behind, and `table.csv` 33.4× behind, that file being fully
deterministic (`user%05d`, `+3.01`, `+1` per row). Against xz the win is now every class: 2 214 bytes
on text, 1 618 on the CSV, 31 527 on the raster and 16 247 on the volume. The competitor cells are
run 7 and do not depend on MOC5; MOC5's cells and the deltas are recomputed from today's run.

Speed is the other axis, and the C literal core moved it: **Part 27's field comparison (run 7) reads
MOC5 at 0.296 MB/s encoding and 0.374 decoding** over the four compressible files, against 0.060 /
0.064 with the Python mode-2 model. That is **1.28× slower than lpaq1 (2007) to encode and parity on
decode**, and 66× / 79× faster than paq8px instead of 11× / 12×. Per file the decode of the shipped
container is 0.24 MB/s on `text.bin`, 0.20 on `table.csv`, 0.15 on `raster.bin`, 1.05 on
`volume3d.bin`, because the literal model runs in C and the ROLZ loop joined it in Part 54. Part 64
moved the decode side of that loop into C too: `text.bin` now decodes at 0.768 MB/s with literal
model 3 (was 0.218) and at 0.863 with model 4 (was 0.220), `table.csv` at 0.608 (was 0.172), and
the bytes are unchanged, so the 0.24 / 0.20 / 0.15 figures above are run 7 and predate it.
Part 66 changes what the page does with that speed: `ship_best(cheap_first=True)` ships the
cheap container when it already took 5 % off the file and searches only otherwise, which is
20.0 s to 0.15 s on an 8 KiB text slice for the same 2 639 B. It costs +26 B over the corpus
and the holdouts and 9 824 B (1.42 %) over the five 3D files, where the search does win; the
CLI default still searches. That
run predates Part 54, which moved the whole encode loop into C: the default grid's candidate
encoding on the corpus is **13 s** now (was 136 s in Part 32, 534 s before it) and size mode is
138 s (was 402 s). The 0.296 MB/s encode figure is run 7 and has not been re-measured since. `results/opt_results.txt` has the profile, the grid
A/B and the end-to-end comparison. `results/speed.txt` and `python3 speed.py` describe the
pre-C code; Parts 15–28 of `docs/moc5_report.md` have the earlier tables (two significant figures, and
the host moves ±40 % between runs), Part 30 has the literal core, and Part 31 §7 has run 7.
`raster.bin` is still most of the encode cost — 7.5 s of the 13 s — and the 200 000-byte random file
costs nothing at all, because the gates in Part 24 skip it outright.
Part 67 removes the Part 66 page rule: the page now shows the cheap container at once, then runs
the search in the background and replaces the file only when it is smaller, so the 9 850 B come
back at no size cost, and Stop keeps the cheap result. On a 32 KiB voxel slice in Chromium the
result was 354 B at 5.9 s, then 331 B at 10.2 s.
Part 68 then makes the engine MOC only: `moc5_rc.moc_only` offers the search, a 1-D delta of the
bytes, the column-major table transform and the stored form, and no deflate, Brotli or LZMA
container. On the twelve files that costs 21 065 B (+1.90 %), 12 585 B of it on `points.las`; a new
container (mode 8, a delta with MOC's search inside) wins back 699 B on `raster.bin` and 1 077 B on
`volume3d.bin`. The page shows one row and one size, and refused a smaller grid because it cost
`cloud.ply` 10 108 B.
Part 54 then moved the loop itself into C: `moc5_lz_encode` runs a whole range-coded encode, and
`lz_best_file` over `text.bin`, `table.csv`, `raster.bin`, `volume3d.bin` and the two holdouts fell
132.8 s -> 62.7 s (2.1x), every container byte-identical. `volume3d.bin` gains only 1.1x because
most of its time is the geometry proxy before the search.

## Layout

```
moc5_volume.py     geometry, predictors, DEFLATE container, benchmark CLI
moc5_rc.py         range coder, context models, ROLZ + literal model, its own CLIs
tests.py           regression tests (round-trip, fallbacks, known behaviour)
speed.py           throughput against zlib level 9, per file and per corpus
codec_compare.py   sizes and speeds against the field, MOC5 timed in, host-calibrated
board/             results browser: leaderboard page + live codec test (stdlib only)
moc5_lab.html      3D lab: load a file, see the volume, sweep it, measure deflate sizes
lab/index.html     the served lab page: drop a file, run MOC 5.0 against gzip/deflate, download
site/              the public build: Cloudflare Worker + the browser-only page (Omni's Core)
docs/moc5_architecture.md  the contract: five parts, one production boundary, the invariants
docs/moc5_report.md  full write-up: design, measurements, bugs found, next steps
results/*.txt      raw output of the benchmarks (deflate, ROLZ, speed, codec comparison)
```

## Container format

24-byte header, little endian, on every mode:

```
magic "MOC5" | mode | axis | dx dy dz (int16) | n (uint32) | nx (uint32) | ny (uint32)
```

`mode` is `0` volumetric sweep, `1` predictor + deflate, `2` plain deflate (comparison and old
containers; still read), `3` predictor + range coder, `4` predictor + range coder with ROLZ / literal
model. For mode 4, `axis` is the
predictor, `dx` the match context length, `dy` the candidate-set index width, `dz` the literal
model and minimum match length. `nz` is derived as `ceil(n / (nx·ny))`.

Nothing is transmitted for the probability models: every counter starts at ½ and adapts, so model
cost is zero on small inputs.

## The served lab page

`lab/index.html` is what `serve_bench.py` serves at `/`: a drop zone, a canvas preview of the sampled
bytes, and one table with MOC 5.0 next to GZIP and Deflate on the same file. The status pill comes from
`GET /api/engine`, and the MOC row and its download come from `POST /api/run?raw=1`, which returns the
container with its measurements in `X-MOC-*` headers so the search is paid for once. The browser's own
codecs run locally through `CompressionStream`. If the frame blocks the file dialog, the page lists the
engine's corpus and loads one of those files with `fetch`, so a file can still be chosen (Part 38).
Files above 4 MiB skip the search — it needs the whole file in RAM and minutes per 150 KB — and take
the block stream instead: the page sends 4 MiB slices to `POST /api/upload`, gets the measurements back
from `POST /api/stream`, and the download link `GET /api/download` streams the container to disk, so
neither the tab nor the server holds the whole file; the container stays on disk for an hour, so the
link works twice (Part 44).
Checked in a browser on this chat's preview: 60 000 B of
`table.csv` → 8 017 B in 7 987 ms, byte-identical, against 17.6 KB for gzip (report Part 36) — 2.2×
smaller and three orders of magnitude slower.

## The published page

`https://omni-s-core-wf0hga.freebuff.site/` ("Omni's Core") is a Cloudflare site: one Worker
(`site/worker.js`) returns the static files in `site/public/`. Sites cannot run Python, so the page
has no `/api/*`. It runs the codec itself: Pyodide (CPython in WebAssembly) loads `moc5_rc.py`,
`moc5_volume.py` and `moc5_tab.py` in a worker and calls `engine.search_file`, so the container is
byte-identical to the engine's. Since Part 68 the engine has one method — the search, a 1-D delta,
the column-major table transform and the stored form, all filled by MOC's own codec — so the page
shows one row and one size. Part 69 removed the last block-stream code (`site/public/stream.js` and
its check), which the page stopped importing in Part 68.

Part 70 replaced the fixed 64 KB ceiling with a measured gate. Above 64 KB the page first times one
candidate over every byte of the file (`engine.probe_file`), shows that probe as its own row with its
bytes and milliseconds, and runs the search only when 4× the probe time fits 120 s. A small prefix
probe could not do this job: a 64 KiB prefix of `corpus/volume3d.bin` took 70.5 s here while the whole
file's search took 15.0 s, and a prefix of `corpus3d/voxels.bin` took 0.3 s while its whole file took
53.8 s. So the file's own speed decides, not its size. Live on this page: 256 KB of `volume3d.bin`
probed in 23.0 s and searched in 30.4 s to 8.80 KB, PASS; 158 KB of text was refused after a 65.4 s
probe, because its search would need about 262 s. The whole file still sits in the tab's memory, so
the page takes files up to 64 MB. Stop ends the worker, so no half-written container is offered. The
Save button writes through the browser's save dialog, or falls back to a plain download where the
dialog is not available. Report Parts 45, 46, 68, 69 and 70.

## The 3D lab

`moc5_lab.html` is a single self-contained page (needs internet for the Three.js CDN). It loads a
file or a synthetic raster, maps each byte to a voxel coloured by value, animates a scan plane
along the chosen azimuth/elevation, and measures real `deflate-raw` sizes for the selected
direction or all 72 of them. Its JavaScript was syntax-checked only — it has not been verified in
a browser here.

## Limits worth knowing

* Pure Python. The range coder runs at roughly 30–110 KB/s on literal-heavy files and 0.6–1.1 MB/s
  where matches dominate; the benchmarks are minutes, not seconds.
  A C or Rust port is the obvious next move for real use.
* The match finder is greedy with no optimal parsing and no repeat offsets, which is why lzma is
  1.6× smaller on the CSV (1.4× in size mode).
* Text needs a secondary estimation (SSE/APM) stage and adaptive mixing weights; the current
  count-weighted mix is about one percent short of zlib.
* Full detail, including two real bugs found in the literal model and the numbers behind every
  claim above, is in `docs/moc5_report.md`.

## Donations

The page has a donation block. It opens a Stripe Payment Link; set `DONATE_URL` in
`site/public/index.html` to that link. With no link set, the block stays hidden and the
page says donations are not open.

A link in fixed amount mode charges its own amount and ignores the `?prefilled_amount`
parameter, so set `DONATE_FIXED_CENTS` to that amount in cents and the page shows one
button with that amount. Set it to 0 for a link in "Customer chooses what to pay" mode:
the $3 / $5 / $10 / $25 buttons then pass the amount. A sandbox link (the URL holds
`/test_`) takes no money, and the page says so under the button.
