# MOC 5.0

MOC 5.0 is a lossless compressor written in Python, with an optional C core for
the literal model. It takes any file as bytes, finds a volume or stream shape
that exposes the file's structure, predicts each byte from its neighbours, and
codes only the residual with its own context models and range coder.

The repository holds the compressor and nothing else. There is no outside
compression engine in it, no fallback to one, no comparison module, no
benchmark and no test runner. A file that MOC cannot shrink is stored unchanged.

## Quick start

```
python3 moc5_rc.py compress in.bin out.moc5      # one container, whole file
python3 moc5_rc.py decompress out.moc5 back.bin
python3 moc5_stream.py compress big.bin big.moc5s   # any size, one block in RAM
python3 moc5_stream.py decompress big.moc5s back.bin
python3 launch.py myfile.bin                     # writes myfile.bin.moc5
python3 moc5_rc.py selfcheck                     # coder round trip, no files
```

Python 3.10 or later. The C literal core builds itself on first use into
`build/moc5_lit.so` when a C compiler is present; set `MOC5_NO_C=1` to run the
pure-Python path instead. Both paths must produce the same bytes.

## How it compresses

1. **Shape.** The bytes become a volume `(nx, ny, nz)`, with `nz` derived from
   the length, so the shape costs no header space beyond `nx` and `ny`.
2. **Predict.** Each byte is replaced by its residual against a neighbour:
   left (x), up (y), back (z, a stride of `nx*ny`), their average, or the
   LOCO-I median of left/up/diagonal. Every 1 KiB block can pick its own
   predictor.
3. **Choose a plan.** The encoder also tries the raw bytes, a 1-D delta, and a
   column-major transform for comma-separated tables, and keeps the smallest
   real container it produces. The geometry order is decided by MOC's own
   encoding of a 4 KiB sample, never by an outside program.
4. **Model.** Residuals are coded with contexts built from what both sides have
   already decoded: local activity, an order-N byte context, ROLZ match tokens
   with an explicit length and candidate index, and three literal models
   (magnitude, mixed byte contexts with two APM stages, and a nine-context model
   with LZP and adaptive counters).
5. **Code.** A carryless binary range coder with 11-bit adaptive probabilities
   turns the model's bits into bytes. No probability tables are transmitted.

Decoding repeats the same steps backwards, and the container's own bytes are the
only thing it trusts.

## Containers

A MOC container starts with a 24-byte header (little endian):

```
magic "MOC5" 4 | mode 1 | axis 1 | dx,dy,dz int16 6 | n uint32 4 | nx 4 | ny 4
```

| mode | contents |
| --- | --- |
| stored | one tag byte `0xFF`, then the input |
| 3 | predictor + range coder |
| 4 | predictor + ROLZ matching and literal models |
| 6 | column-major table transform, MOC inside |
| 8 | 1-D delta, MOC inside |

One container holds at most 1 GiB (`MAX_DECLARED`). For larger files use the
block stream (`MOC5S1`): a 7-byte magic, the block size, then records of
`tag | length | body`, and a trailer with the input length and a SHA-256 of the
whole input. Every block is independent and is MOC's codec or the stored bytes.

## What it guarantees

- **Exact.** `decompress(compress(x)) == x` for every input, including empty
  files, one-byte files and block boundaries.
- **Never larger.** A container is at most the input plus one tag byte; the
  encoder always compares its result with the stored form.
- **Bounded.** The decoder checks every declared length, axis, order and
  geometry before it allocates, and a forged or truncated container raises
  `ValueError` instead of looping or filling memory.
- **Self-contained.** No module in the repository imports or calls another
  compressor.

## Speed and limits

The `fast` effort gives 4 775 bytes on the same file in 0.05 s. The full
search is slow: it encodes several candidate models of the residual, so
a block can take minutes per MiB. The `fast` effort (the range coder over two
geometries) costs about a second per MiB. The block stream defaults to `fast`.

One small check on this host, with the C core on. The first row was measured on
this commit; the other three are earlier runs on the same host:

| input | bytes | container | plan | time |
| --- | --- | --- | --- | --- |
| docs/moc5_architecture.md | 6 061 | 2 714 | search | 1.1 s |
| synthetic 3-column CSV | 9 234 | 101 | table | 2.0 s |
| synthetic 3-D pattern | 2 400 | 320 | search | 0.6 s |
| random bytes | 1 024 | 1 025 | stored | 0.5 s |

There is no incompressible-data gate, so random input pays for the search before
it is stored. The single-file container carries no checksum; the block stream
does. There is no random-access index yet.

## Not done yet

Three things are open. None of them blocks the codec.

1. **Speed is not measured against other compressors.** The times above are
   MOC's own, measured on this host. The repository has no comparison code, so
   there is no ratio against another format to quote, and MOC is slower than
   conventional compressors on some data. Do not read these numbers as a speed
   win.
2. **There is no page to open in a browser.** The repository holds no website,
   so the codec has not been checked in a browser. The only front ends are the
   command line and `launch.py`.
3. **There is no automatic launch.** There is no GitHub Actions workflow, so no
   launch runs on a commit. To check a build, run `python3 moc5_rc.py selfcheck`
   and `python3 launch.py` by hand.

## Files

```
moc5_rc.py       range coder, context models, ROLZ, search, production encoder, CLI
moc5_volume.py   3-D shape, predictors, residualise/restore, stored form
moc5_tab.py      column-major transform for comma-separated tables
moc5_stream.py   block stream for files of any size
moc5_lit.c       optional C literal model, byte-identical to the Python one
launch.py        one-file front end
docs/moc5_architecture.md   the contract: six systems, modes, invariants, roadmap
```
