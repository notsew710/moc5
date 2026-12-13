/* moc5_tab.c -- C port of moc5_tab.py (CSV -> column-major delta streams).
 * Included by libmoc5.c.  The Python module is the specification; the layout of
 * the transformed buffer is documented there.  Numbers are __int128 so the
 * 30-digit fields Python allows fit.
 */
#define TAB_VERSION 1
#define TAB_MIN_ROWS 8
#define TAB_MAX_DIGITS 30
#define TAB_MAX_INPUT ((size_t)1 << 26)

typedef __int128 i128;
typedef struct { uint8_t *p; size_t n, cap; int fail; } sbuf_t;

static void sb_put(sbuf_t *b, const void *src, size_t k)
{
    if (b->fail) return;
    if (b->n + k > b->cap) {
        size_t nc = b->cap ? b->cap : 256;
        uint8_t *q;
        while (nc < b->n + k) nc *= 2;
        q = (uint8_t *)realloc(b->p, nc);
        if (!q) { b->fail = 1; return; }
        b->p = q; b->cap = nc;
    }
    if (k) memcpy(b->p + b->n, src, k);
    b->n += k;
}
static void sb_byte(sbuf_t *b, int c) { uint8_t x = (uint8_t)c; sb_put(b, &x, 1); }
static void sb_var(sbuf_t *b, uint64_t v)
{
    while (v >= 0x80) { sb_byte(b, (int)((v & 0x7F) | 0x80)); v >>= 7; }
    sb_byte(b, (int)v);
}
static int get_var(const uint8_t *buf, size_t len, size_t *pos, uint64_t *out)
{
    uint64_t v = 0; int shift = 0;
    for (;;) {
        uint8_t b;
        if (*pos >= len) return -1;
        b = buf[(*pos)++];
        v |= (uint64_t)(b & 0x7F) << shift;
        if (!(b & 0x80)) { *out = v; return 0; }
        shift += 7;
        if (shift > 63) return -1;
    }
}

static size_t i128_str(i128 v, char *out)      /* decimal, returns length */
{
    char tmp[48]; int t = 0; size_t k = 0; int neg = v < 0;
    unsigned __int128 u = neg ? (unsigned __int128)(-(v + 1)) + 1 : (unsigned __int128)v;
    if (u == 0) tmp[t++] = '0';
    while (u) { tmp[t++] = (char)('0' + (int)(u % 10)); u /= 10; }
    if (neg) out[k++] = '-';
    while (t) out[k++] = tmp[--t];
    return k;
}
static int parse_i128(const uint8_t *s, size_t n, i128 *out)
{
    size_t i = 0; int neg = 0; i128 v = 0;
    if (n && s[0] == '-') { neg = 1; i = 1; }
    if (i >= n || n - i > 38) return -1;
    for (; i < n; i++) {
        if (s[i] < '0' || s[i] > '9') return -1;
        v = v * 10 + (s[i] - '0');
    }
    *out = neg ? -v : v;
    return 0;
}

/* --- decode ------------------------------------------------------------------- */
typedef struct { size_t m; size_t *lit_off, *lit_len; int *width; } colplan_t;

/* Returns 0 and a malloc'd buffer, or a nonzero error. */
static int tab_decode(const uint8_t *buf, size_t len, size_t limit, uint8_t **out, size_t *out_n)
{
    size_t pos = 2, hl, c, i, j, nstreams = 0, si;
    uint64_t nrows, k, tmp;
    int final_nl, rc = MOC5_ERR_CORRUPT;
    uint8_t *kinds = NULL;
    colplan_t *pl = NULL;
    size_t *sstart = NULL, *scur = NULL;   /* per stream: start / cursor */
    i128 *sval = NULL;
    size_t *colstream = NULL;              /* first stream index of column c */
    sbuf_t o = { 0 };
    size_t header_off;
    *out = NULL; *out_n = 0;
    if (len < 4 || buf[0] != TAB_VERSION) return rc;
    final_nl = buf[1] & 1;
    if (get_var(buf, len, &pos, &nrows) || get_var(buf, len, &pos, &k) || get_var(buf, len, &pos, &tmp)) return rc;
    if (k < 1 || k > (1u << 16) || nrows > limit) return rc;
    hl = (size_t)tmp;
    if (hl > len - pos) return rc;
    header_off = pos; pos += hl;
    kinds = (uint8_t *)calloc((size_t)k, 1);
    pl = (colplan_t *)calloc((size_t)k, sizeof(colplan_t));
    colstream = (size_t *)calloc((size_t)k + 1, sizeof(size_t));
    if (!kinds || !pl || !colstream) { rc = MOC5_ERR_MEMORY; goto done; }
    for (c = 0; c < k; c++) {
        uint64_t m, v;
        if (pos >= len) goto done;
        kinds[c] = buf[pos++];
        colstream[c] = nstreams;
        if (kinds[c] == 0) { nstreams++; continue; }
        if (kinds[c] != 1) { kinds[c] = 2; goto done; }       /* 2: nothing allocated */
        if (get_var(buf, len, &pos, &m) || m > 64) { kinds[c] = 2; goto done; }
        pl[c].m = (size_t)m;
        pl[c].lit_off = (size_t *)calloc((size_t)m + 1, sizeof(size_t));
        pl[c].lit_len = (size_t *)calloc((size_t)m + 1, sizeof(size_t));
        pl[c].width = (int *)calloc((size_t)m + 1, sizeof(int));
        if (!pl[c].lit_off || !pl[c].lit_len || !pl[c].width) { rc = MOC5_ERR_MEMORY; goto done; }
        for (j = 0; j <= m; j++) {
            if (get_var(buf, len, &pos, &v) || v > len - pos) goto done;
            pl[c].lit_off[j] = pos; pl[c].lit_len[j] = (size_t)v; pos += (size_t)v;
        }
        for (j = 0; j < m; j++) {
            if (get_var(buf, len, &pos, &v) || v > TAB_MAX_DIGITS) goto done;
            pl[c].width[j] = (int)v;
        }
        nstreams += (size_t)m;
    }
    colstream[k] = nstreams;
    /* locate every stream: nrows newline-terminated lines each */
    sstart = (size_t *)calloc(nstreams + 1, sizeof(size_t));
    scur = (size_t *)calloc(nstreams + 1, sizeof(size_t));
    sval = (i128 *)calloc(nstreams + 1, sizeof(i128));
    if (!sstart || !scur || !sval) { rc = MOC5_ERR_MEMORY; goto done; }
    for (si = 0; si < nstreams; si++) {
        sstart[si] = pos; scur[si] = pos;
        for (i = 0; i < nrows; i++) {
            const uint8_t *nl = pos < len ? (const uint8_t *)memchr(buf + pos, '\n', len - pos) : NULL;
            if (!nl) goto done;
            pos = (size_t)(nl - buf) + 1;
        }
    }
    if (pos != len) goto done;
    sb_put(&o, buf + header_off, hl);
    for (i = 0; i < nrows; i++) {
        sb_byte(&o, '\n');
        for (c = 0; c < k; c++) {
            if (c) sb_byte(&o, ',');
            if (kinds[c] == 0) {
                size_t s = colstream[c];
                const uint8_t *nl = (const uint8_t *)memchr(buf + scur[s], '\n', len - scur[s]);
                sb_put(&o, buf + scur[s], (size_t)(nl - buf) - scur[s]);
                scur[s] = (size_t)(nl - buf) + 1;
            } else {
                sb_put(&o, buf + pl[c].lit_off[0], pl[c].lit_len[0]);
                for (j = 0; j < pl[c].m; j++) {
                    size_t s = colstream[c] + j;
                    const uint8_t *nl = (const uint8_t *)memchr(buf + scur[s], '\n', len - scur[s]);
                    i128 d;
                    char num[48]; size_t nl_len, w = (size_t)pl[c].width[j];
                    if (parse_i128(buf + scur[s], (size_t)(nl - buf) - scur[s], &d)) goto done;
                    scur[s] = (size_t)(nl - buf) + 1;
                    sval[s] += d;
                    if (sval[s] < 0) goto done;
                    nl_len = i128_str(sval[s], num);
                    if (w) {
                        if (nl_len > w) goto done;
                        while (nl_len < w) { sb_byte(&o, '0'); w--; }
                    }
                    sb_put(&o, num, nl_len);
                    sb_put(&o, buf + pl[c].lit_off[j + 1], pl[c].lit_len[j + 1]);
                }
            }
        }
        if (o.fail) { rc = MOC5_ERR_MEMORY; goto done; }
        if (o.n > limit) goto done;
    }
    if (final_nl) sb_byte(&o, '\n');
    if (o.fail) { rc = MOC5_ERR_MEMORY; goto done; }
    if (o.n > limit) goto done;
    *out = o.p; *out_n = o.n; o.p = NULL;
    rc = 0;
done:
    free(o.p);
    if (pl && kinds) {
        for (c = 0; c < k; c++) if (kinds[c] == 1) { free(pl[c].lit_off); free(pl[c].lit_len); free(pl[c].width); }
    }
    free(pl); free(kinds); free(colstream); free(sstart); free(scur); free(sval);
    return rc;
}

/* --- encode ------------------------------------------------------------------- */
typedef struct { const uint8_t *p; size_t n; } span_t;

static int is_digit(uint8_t c) { return c >= '0' && c <= '9'; }

/* Split a value into m digit runs; runs[] gets (start,len) pairs; returns m or -1 if > cap. */
static int tokenize(span_t v, span_t *runs, int cap)
{
    size_t i = 0; int m = 0;
    while (i < v.n) {
        if (is_digit(v.p[i])) {
            size_t s = i;
            while (i < v.n && is_digit(v.p[i])) i++;
            if (m >= cap) return -1;
            runs[m].p = v.p + s; runs[m].n = i - s; m++;
        } else i++;
    }
    return m;
}

static i128 digits_val(span_t d)
{
    i128 v = 0; size_t i;
    for (i = 0; i < d.n; i++) v = v * 10 + (d.p[i] - '0');
    return v;
}

/* Returns 0 with *out set, 1 when the data is not a table, or an error code. */
static int tab_encode(const uint8_t *data, size_t n, uint8_t **out, size_t *out_n)
{
    size_t nlines = 0, i, c, r, final_nl, nrows, k = 1, j;
    span_t *lines = NULL, *fields = NULL;
    sbuf_t head = { 0 }, streams = { 0 };
    int rc = 1, gained = 0;
    uint8_t *dec = NULL; size_t dec_n = 0;
    *out = NULL; *out_n = 0;
    if (n < 256 || n > TAB_MAX_INPUT || memchr(data, '"', n)) return 1;
    for (i = 0; i < n; i++) if (data[i] == '\n') nlines++;
    final_nl = data[n - 1] == '\n';
    if (!final_nl) nlines++;
    if (nlines < TAB_MIN_ROWS + 1) return 1;
    lines = (span_t *)malloc(nlines * sizeof(span_t));
    if (!lines) return MOC5_ERR_MEMORY;
    {   size_t s = 0, li = 0;
        for (i = 0; i <= n && li < nlines; i++)
            if (i == n || data[i] == '\n') { lines[li].p = data + s; lines[li].n = i - s; li++; s = i + 1; }
    }
    for (i = 0; i < lines[0].n; i++) if (lines[0].p[i] == ',') k++;
    if (k < 2) goto done;
    nrows = nlines - 1;
    fields = (span_t *)malloc(nrows * k * sizeof(span_t));
    if (!fields) { rc = MOC5_ERR_MEMORY; goto done; }
    for (r = 0; r < nrows; r++) {
        size_t f = 0, s = 0;
        span_t ln = lines[r + 1];
        for (i = 0; i <= ln.n; i++)
            if (i == ln.n || ln.p[i] == ',') {
                if (f >= k) goto done;
                fields[r * k + f].p = ln.p + s; fields[r * k + f].n = i - s; f++; s = i + 1;
            }
        if (f != k) goto done;
    }
    sb_byte(&head, TAB_VERSION); sb_byte(&head, final_nl ? 1 : 0);
    sb_var(&head, nrows); sb_var(&head, k); sb_var(&head, lines[0].n);
    sb_put(&head, lines[0].p, lines[0].n);
    for (c = 0; c < k; c++) {
        span_t first_runs[65], runs[65];
        int m, plan_raw = 0, mm;
        span_t *vals = NULL;
        /* template check */
        m = tokenize(fields[c], first_runs, 64);   /* row 0 */
        if (m < 0) plan_raw = 1;
        if (!plan_raw) {
            /* literal segments of row 0 */
            for (r = 0; r < nrows && !plan_raw; r++) {
                span_t v = fields[r * k + c];
                size_t pa = 0, pb = 0; int q;
                mm = tokenize(v, runs, 64);
                if (mm != m) { plan_raw = 1; break; }
                for (q = 0; q <= m; q++) {
                    size_t ea = q < m ? (size_t)(first_runs[q].p - fields[c].p) : fields[c].n;
                    size_t eb = q < m ? (size_t)(runs[q].p - v.p) : v.n;
                    if (ea - pa != eb - pb || memcmp(fields[c].p + pa, v.p + pb, ea - pa)) { plan_raw = 1; break; }
                    if (q < m) { pa = ea + first_runs[q].n; pb = eb + runs[q].n; }
                }
            }
        }
        (void)vals;
        if (plan_raw) goto raw_col;
        /* widths and values */
        {
            int *widths = (int *)calloc((size_t)(m ? m : 1), sizeof(int));
            i128 *col = (i128 *)malloc(nrows * sizeof(i128));
            span_t *dg = (span_t *)malloc(nrows * sizeof(span_t));
            int bad = 0;
            if (!widths || !col || !dg) { free(widths); free(col); free(dg); rc = MOC5_ERR_MEMORY; goto done; }
            for (j = 0; j < (size_t)m && !bad; j++) {
                int same = 1, canon = 1; size_t len0;
                for (r = 0; r < nrows; r++) {
                    span_t rr[65];
                    tokenize(fields[r * k + c], rr, 64);
                    dg[r] = rr[j];
                    if (dg[r].n > TAB_MAX_DIGITS) bad = 1;
                }
                if (bad) break;
                len0 = dg[0].n;
                for (r = 0; r < nrows; r++) {
                    if (dg[r].n != len0) same = 0;
                    if (!(dg[r].n == 1 && dg[r].p[0] == '0') && dg[r].p[0] == '0') canon = 0;
                }
                if (same) widths[j] = (int)len0;
                else if (canon) widths[j] = 0;
                else bad = 1;
            }
            if (bad) { free(widths); free(col); free(dg); goto raw_col; }
            for (j = 0; j < (size_t)m; j++) {
                i128 prev = 0; int moves = 0;
                for (r = 0; r < nrows; r++) {
                    span_t rr[65];
                    tokenize(fields[r * k + c], rr, 64);
                    col[r] = digits_val(rr[j]);
                    if (col[r] != col[0]) moves = 1;
                }
                for (r = 0; r < nrows; r++) {
                    char num[48]; size_t L = i128_str(col[r] - prev, num);
                    sb_put(&streams, num, L); sb_byte(&streams, '\n');
                    prev = col[r];
                }
                if (moves) gained = 1;
            }
            sb_byte(&head, 1); sb_var(&head, (uint64_t)m);
            /* literals of row 0 */
            {   size_t pa = 0; int q;
                for (q = 0; q <= m; q++) {
                    size_t ea = q < m ? (size_t)(first_runs[q].p - fields[c].p) : fields[c].n;
                    sb_var(&head, ea - pa); sb_put(&head, fields[c].p + pa, ea - pa);
                    if (q < m) pa = ea + first_runs[q].n;
                }
            }
            for (j = 0; j < (size_t)m; j++) sb_var(&head, (uint64_t)widths[j]);
            free(widths); free(col); free(dg);
            continue;
        }
raw_col:
        sb_byte(&head, 0);
        for (r = 0; r < nrows; r++) { sb_put(&streams, fields[r * k + c].p, fields[r * k + c].n); sb_byte(&streams, '\n'); }
    }
    if (!gained) goto done;
    if (head.fail || streams.fail) { rc = MOC5_ERR_MEMORY; goto done; }
    sb_put(&head, streams.p, streams.n);
    if (head.fail) { rc = MOC5_ERR_MEMORY; goto done; }
    if (tab_decode(head.p, head.n, n, &dec, &dec_n) != 0 || dec_n != n || memcmp(dec, data, n)) goto done;
    *out = head.p; *out_n = head.n; head.p = NULL;
    rc = 0;
done:
    free(dec); free(lines); free(fields); free(head.p); free(streams.p);
    return rc;
}
