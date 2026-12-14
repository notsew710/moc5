# MOC5 architecture

**One engine. Any file. Lossless.**

MOC5 takes any file as bytes, finds a shape that exposes its structure, predicts
each byte from neighbours, and codes the residual with its own models. Nothing
outside the codec decides what happens to a file, and nothing outside the codec
writes a shipped byte.

```
file -> shape -> predict -> choose plan -> model -> range code -> container
```

## Six systems

| # | system | job | code |
| --- | --- | --- | --- |
| A | intake | any bytes, any size, empty and already-compressed input | `moc5_rc.production`, `moc5_stream` |
| B | analysis | which shape, is a delta worth trying, which geometry first | `geometry_order`, `_delta_hint`, `candidate_shapes` |
| C | transformation | raw, 1-D delta, 2-D/3-D MED, neighbour average, per-block plan, table columns | `residualise` / `restore`, `moc5_volume` predictors, `moc5_tab` |
| D | coding | contexts, ROLZ, literal models, range coder | `context_of`, `ResidualModel`, `MatchModel`, `LiteralModel` 1–3, `RangeEncoder` |
| E | container | magic, mode, size, shape, coded payload | `moc5_volume.HEADER`, `moc5_stream` records |
| F | decoder | validate, decode, reverse, rebuild | `decompress_lz`, `moc5_volume.decompress`, `decompress_stream` |

The analysis step uses MOC's own statistics only: two byte histograms for the
delta decision (`_delta_hint`), and the size of a real MOC container for the
geometry order (`geometry_order`, a 4 KiB sample). No other compressor is asked
for an opinion.

## The 3-D shape

A block of `n` bytes is a volume `(nx, ny, nz)` with `nz = ceil(n / (nx*ny))`:

```
x = i mod nx        y = (i // nx) mod ny        z = i // (nx*ny)
```

`grid_shape` gives a cube, `candidate_shapes` adds strips and slabs. `nx` and
`ny` are in the header, `nz` follows from `n`, so the mapping is deterministic
and costs no extra bytes. Neighbours are left (`-1`), up (`-nx`), back
(`-nx*ny`), and the left-up diagonal for the median predictor. Axis 2 steps by
`nx*ny`: the third dimension is a real stride.

An arrangement does not make data smaller by itself, so the encoder always keeps
the stored form as a candidate and ships whichever container is smallest.

## Production boundary

One function is the authority:

```
moc5_rc.production(data, effort) -> (blob, tag)
    "search" -> moc_only: the search, the 1-D delta, the table transform, stored
    "fast"   -> the range coder over two shapes, compared with stored
```

It has no codec parameter, and an unknown `effort` raises. The entry points are
`moc5_rc.py compress`, `moc5_stream.py compress`, `launch.py` and the module API.
All of them reach the same function.

## Containers

```
magic "MOC5" 4 | mode 1 | axis 1 | dx,dy,dz int16 6 | n uint32 4 | nx 4 | ny 4
```

| mode | meaning | writes | reads |
| --- | --- | --- | --- |
| `0xFF` | stored | yes | yes |
| 3 | predictor + range coder | yes | yes |
| 4 | predictor + ROLZ and literal models | yes | yes |
| 6 | table columns, MOC inside | yes | yes |
| 8 | 1-D delta, MOC inside | yes | yes |

Any other mode byte is refused by number. The block stream adds a per-record tag,
a record length, and a trailer with the input length and a SHA-256 of the whole
input, so a damaged stream fails at the first bad record.

## Invariants

1. `decompress(compress(x)) == x` for every input, including empty files and
   block boundaries.
2. A container is never larger than the input plus one tag byte.
3. Only the modes in the table can be written; no outside compressor can write
   a byte.
4. Every mode in the table keeps decoding.
5. Encoder and decoder share one definition of every context and every shape.
6. The decoder bounds every declared length, axis, order and shape before it
   allocates; forged input raises quickly.
7. No file name or extension may choose a transform.

## Roadmap

| phase | state |
| --- | --- |
| 1. Standalone foundation | **done.** Every outside engine, comparison layer, bench, test runner and workflow is gone; the two outside scores inside the search were replaced by MOC's own prefix score. |
| 2. Directional transform | open. A sweep order (project the volume onto a direction and emit bytes in that order) has to become a MOC mode with its own id and metadata. |
| 3. Adaptive selection | partial. Four plans are chosen by the smallest real container; the geometry order scores a 4 KiB sample. |
| 4. Coding core | open. Better contexts, match finding and residual coding, without changing a mode byte's meaning. |
| 5. Large files | partial. The block stream handles any size with a checksum per block; there is no random-access index. |
| 6. Universal tuning | open. |
| 7. Release | open. Format document, licence, demonstrations. |

## Cost, stated plainly

The search is slow: it encodes several candidate models of the residual, so one
MiB can take minutes. The `fast` effort costs about a second per MiB. There is no
gate that skips the search for incompressible input, so random data pays for the
search and is then stored. The 24-byte single-file header has no checksum. These
are known costs, not hidden ones.

## Known gaps

These three are open and stated here so no one has to guess.

1. **No speed ratio.** No comparison code exists in the repository, so speed is
   not measured against another compressor. Only MOC's own wall times are
   recorded. On some data MOC is slower than a conventional compressor; nothing
   here shows otherwise.
2. **No browser check.** There is no site in the repository, so nothing is
   verified in a browser. The exposed surfaces are the two command lines and
   `launch.py`.
3. **No automatic launch.** No workflow runs on a commit. A build is checked by
   hand with `selfcheck` and `launch.py`.

## Preservation

`moc5_rc.py`, `moc5_volume.py`, `moc5_tab.py` and `moc5_stream.py` are the
reference. A part may be rewritten for speed (the C literal core already is) only
when its output is byte-identical; `MOC5_NO_C=1` runs the Python path so the two
can be compared. A mode byte is a format, not an implementation choice.
