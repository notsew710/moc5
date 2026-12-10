#!/usr/bin/env python3
"""MOC5 table transform: comma-separated text -> column-major delta streams.

A CSV, a log with numeric fields, a table dump: row-major text hides the one
thing that is predictable about it, which is that each column moves in a
simple way (ids count up, timestamps step, categories cycle).  This module
reshapes such a file into column streams, with every numeric field replaced by
its difference from the row above, and hands the result to the normal MOC5
search.  Everything here is exactly reversible: `encode` checks its own output
by decoding it, and returns None unless the round trip reproduces the input.

Layout of the transformed buffer (all integers are LEB128 varints):

    u8      version (1)
    u8      flags: bit 0 = the file ends with a newline
    varint  rows        data rows, not counting the header row
    varint  columns
    varint  len, bytes  the header row, verbatim
    per column:
        u8  kind        0 = raw text, 1 = template
        kind 1: varint m (numeric fields), then m+1 literals (varint len +
                bytes), then m widths (0 = variable width, else zero-padded)
    streams, in column order (raw column: one stream; template column: one
    stream per numeric field).  A stream is `rows` decimal lines ending in
    "\\n"; a numeric stream holds the first value, then successive differences.

Only unquoted, rectangular, comma-separated text qualifies: a file with a
double quote, a ragged row or too few rows is left to the ordinary codec.
"""

from __future__ import annotations

import re

VERSION = 1
MIN_ROWS = 8
MAX_DIGITS = 30
_DIGITS = re.compile(rb"(\d+)")


def _put(out: bytearray, v: int) -> None:
    while v >= 0x80:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)


def _get(buf: bytes, pos: int) -> tuple[int, int]:
    v = shift = 0
    while True:
        if pos >= len(buf):
            raise ValueError("table stream: truncated varint")
        b = buf[pos]
        pos += 1
        v |= (b & 0x7F) << shift
        if not b & 0x80:
            return v, pos
        shift += 7
        if shift > 63:
            raise ValueError("table stream: varint too long")


def _canonical(d: bytes) -> bool:
    return d == b"0" or d[:1] != b"0"


def _plan_column(values: list[bytes]):
    """('template', literals, widths, numeric columns) or ('raw',) for one column."""
    toks = [_DIGITS.split(v) for v in values]       # lit, num, lit, num, ..., lit
    first = toks[0]
    m = len(first) // 2
    lits = first[0::2]
    for t in toks:
        if len(t) != len(first) or t[0::2] != lits:
            return ("raw",)
    nums, widths = [], []
    for j in range(m):
        col = [t[2 * j + 1] for t in toks]
        if any(len(d) > MAX_DIGITS for d in col):
            return ("raw",)
        lens = {len(d) for d in col}
        if len(lens) == 1:
            widths.append(len(col[0]))               # fixed width: zero padding is free
        elif all(_canonical(d) for d in col):
            widths.append(0)
        else:
            return ("raw",)
        nums.append([int(d) for d in col])
    return ("template", lits, widths, nums)


def encode(data: bytes) -> bytes | None:
    """The transformed buffer, or None when `data` is not a plain rectangular table."""
    if b'"' in data or len(data) < 256:
        return None
    lines = data.split(b"\n")
    final_nl = lines[-1] == b""
    if final_nl:
        lines.pop()
    if len(lines) < MIN_ROWS + 1:
        return None
    k = lines[0].count(b",") + 1
    if k < 2:
        return None
    rows = []
    for ln in lines[1:]:
        f = ln.split(b",")
        if len(f) != k:
            return None
        rows.append(f)
    out = bytearray([VERSION, 1 if final_nl else 0])
    _put(out, len(rows))
    _put(out, k)
    _put(out, len(lines[0]))
    out += lines[0]
    streams: list[bytes] = []
    gained = False
    for c in range(k):
        values = [r[c] for r in rows]
        plan = _plan_column(values)
        if plan[0] == "raw":
            out.append(0)
            streams.append(b"\n".join(values) + b"\n")
            continue
        _, lits, widths, nums = plan
        out.append(1)
        _put(out, len(nums))
        for lit in lits:
            _put(out, len(lit))
            out += lit
        for w in widths:
            _put(out, w)
        for col in nums:
            prev = 0
            lines_out = []
            for v in col:
                lines_out.append(str(v - prev).encode())
                prev = v
            streams.append(b"\n".join(lines_out) + b"\n")
            gained = gained or len(set(col)) > 1
    if not gained:
        return None                    # no numeric column moves: nothing to win
    for s in streams:
        out += s
    blob = bytes(out)
    try:
        if decode(blob, len(data)) != data:
            return None
    except ValueError:
        return None
    return blob


def decode(buf: bytes, limit: int) -> bytes:
    """Rebuild the original text; refuse to produce more than `limit` bytes."""
    if len(buf) < 4 or buf[0] != VERSION:
        raise ValueError("table stream: bad version")
    final_nl = bool(buf[1] & 1)
    pos = 2
    nrows, pos = _get(buf, pos)
    k, pos = _get(buf, pos)
    if k < 1 or k > 1 << 16 or nrows > limit:
        raise ValueError("table stream: implausible shape")
    hl, pos = _get(buf, pos)
    header = buf[pos:pos + hl]
    if len(header) != hl:
        raise ValueError("table stream: truncated header row")
    pos += hl
    plans = []
    for _ in range(k):
        if pos >= len(buf):
            raise ValueError("table stream: truncated column table")
        kind = buf[pos]
        pos += 1
        if kind == 0:
            plans.append(None)
            continue
        if kind != 1:
            raise ValueError("table stream: bad column kind")
        m, pos = _get(buf, pos)
        if m > 64:
            raise ValueError("table stream: too many numeric fields")
        lits = []
        for _ in range(m + 1):
            n, pos = _get(buf, pos)
            lits.append(buf[pos:pos + n])
            if len(lits[-1]) != n:
                raise ValueError("table stream: truncated literal")
            pos += n
        widths = []
        for _ in range(m):
            w, pos = _get(buf, pos)
            if w > MAX_DIGITS:
                raise ValueError("table stream: bad width")
            widths.append(w)
        plans.append((lits, widths))

    def stream(pos: int) -> tuple[list[bytes], int]:
        items = []
        for _ in range(nrows):
            end = buf.find(b"\n", pos)
            if end < 0:
                raise ValueError("table stream: truncated column")
            items.append(buf[pos:end])
            pos = end + 1
        return items, pos

    columns: list[list[bytes]] = []
    for plan in plans:
        if plan is None:
            col, pos = stream(pos)
            columns.append(col)
            continue
        lits, widths = plan
        fields = [[lits[0]] for _ in range(nrows)]
        for j, w in enumerate(widths):
            deltas, pos = stream(pos)
            v = 0
            for i, d in enumerate(deltas):
                try:
                    v += int(d)
                except ValueError as exc:
                    raise ValueError("table stream: bad number") from exc
                if v < 0:
                    raise ValueError("table stream: negative value")
                s = str(v).encode()
                if w:
                    if len(s) > w:
                        raise ValueError("table stream: value wider than its column")
                    s = s.rjust(w, b"0")
                fields[i].append(s)
                fields[i].append(lits[j + 1])
        columns.append([b"".join(f) for f in fields])
    if pos != len(buf):
        raise ValueError("table stream: trailing bytes")
    out = [header]
    size = len(header)
    for i in range(nrows):
        row = b",".join(col[i] for col in columns)
        size += len(row) + 1
        if size > limit:
            raise ValueError("table stream expands past the declared length")
        out.append(row)
    text = b"\n".join(out)
    return text + b"\n" if final_nl else text
