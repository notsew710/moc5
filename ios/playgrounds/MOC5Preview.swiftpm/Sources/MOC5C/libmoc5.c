/* libmoc5.c -- the MOC5 container in C, for the iPad app and the command line.
 *
 * Wraps moc5_lit.c (the literal model, ROLZ loops and predictors).  The Python
 * reference (moc5_rc.py / moc5_volume.py) stays the specification; tests check
 * that files cross in both directions.
 *
 * Reads:  stored (0xFF tag), deflate (mode 2), ROLZ + literal model 3 or 4
 *         (mode 4) with any predictor axis.
 * Writes: stored, deflate, and mode 4 with literal model 4.
 * Not yet: modes 0/1 (volume), 5 (brotli), 6 (table), 7 (filter + LZMA), and
 *         ROLZ literal models 0-2.  Those return MOC5_ERR_UNSUPPORTED.
 */
#include <math.h>
#include <zlib.h>
#include "moc5_lit.c"
#include "moc5.h"
#include "moc5_tab.c"
#define TABLE_MODE 6

#define MAGIC "MOC5"
#define HDR 24
#define STORED_TAG 0xFF
#define AXIS_NONE 255
#define MAX_DECLARED ((uint64_t)1 << 30)
#define SHIFT_FLAG 0x80

/* --- starting tables: the same formulas as moc5_rc.py ------------------------ */
static uint16_t T_SQUASH[4096];
static int16_t T_STRETCH[2049];
static uint16_t *T_APM, *T_APM2;
static int tables_ready;

static void apm_fill(uint16_t *t, int ctxs, int bins)
{
    int c, j;
    for (j = 0; j < bins; j++) {
        int idx = (j - 16) * 128 + 2047;
        if (idx < 0) idx = 0; else if (idx > 4095) idx = 4095;
        t[j] = T_SQUASH[idx];
    }
    for (c = 1; c < ctxs; c++) memcpy(t + (size_t)c * bins, t, sizeof(uint16_t) * bins);
}

static int init_tables(void)
{
    int i;
    if (tables_ready) return 0;
    for (i = 0; i < 4096; i++) {
        long v = (long)nearbyint(2048.0 / (1.0 + exp(-(i - 2047) / 256.0)));
        T_SQUASH[i] = (uint16_t)(v < 1 ? 1 : (v > 2047 ? 2047 : v));
    }
    for (i = 0; i <= 2048; i++) {
        int q = i > 0 ? i : 1;
        if (q > 2047) q = 2047;
        T_STRETCH[i] = (int16_t)nearbyint(log((double)q / (double)(2048 - q)) * 256.0);
    }
    T_APM = (uint16_t *)malloc(sizeof(uint16_t) * APM_CTX * APM_BINS);
    T_APM2 = (uint16_t *)malloc(sizeof(uint16_t) * APM2_CTX * APM2_BINS);
    if (!T_APM || !T_APM2) return MOC5_ERR_MEMORY;
    apm_fill(T_APM, APM_CTX, APM_BINS);
    apm_fill(T_APM2, APM2_CTX, APM2_BINS);
    tables_ready = 1;
    return 0;
}

static void *new_model(int enc, const int *sh, int adapt)
{
    void *h = moc5_new(enc);
    if (!h) return NULL;
    moc5_tables(h, T_SQUASH, T_STRETCH, T_APM, T_APM2);
    moc5_shifts(h, sh[0], sh[1], sh[2], sh[3]);
    if (adapt) moc5_set_adapt(h);
    return h;
}

/* --- little-endian header ---------------------------------------------------- */
static void put16(uint8_t *p, int v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void put32(uint8_t *p, uint32_t v) { int i; for (i = 0; i < 4; i++) p[i] = (uint8_t)(v >> (8 * i)); }
static uint32_t get32(const uint8_t *p) { return p[0] | (p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24); }
static int get16s(const uint8_t *p) { return (int16_t)(p[0] | (p[1] << 8)); }

static void put_header(uint8_t *h, int mode, int axis, int order, int sb, int packed,
                       uint32_t n, uint32_t gx, uint32_t gy)
{
    memcpy(h, MAGIC, 4);
    h[4] = (uint8_t)mode; h[5] = (uint8_t)axis;
    put16(h + 6, order); put16(h + 8, sb); put16(h + 10, packed);
    put32(h + 12, n); put32(h + 16, gx); put32(h + 20, gy);
}

/* --- predictors --------------------------------------------------------------- */
static int predict(const uint8_t *in, uint8_t *out, size_t n, int axis, int64_t nx, int64_t ny)
{
    if (axis == 4) return moc5_med(in, out, (int64_t)n, nx, ny, 0);
    return moc5_delta(in, out, (int64_t)n, axis, nx, ny, 0);
}

/* --- decode ------------------------------------------------------------------- */
void moc5_buf_free(uint8_t *p) { free(p); }

static int decompress_depth(const uint8_t *in, size_t len, uint8_t **out, size_t *out_n, int depth)
{
    uint32_t n, gx, gy;
    int mode, axis, order, sb, packed, lit, mm, has_shifts, rc;
    size_t skip, off;
    uint8_t *buf = NULL, *resid = NULL;
    void *h = NULL;
    *out = NULL; *out_n = 0;
    if (len == 0) return MOC5_ERR_CORRUPT;
    if (in[0] == STORED_TAG) {
        buf = (uint8_t *)malloc(len > 1 ? len - 1 : 1);
        if (!buf) return MOC5_ERR_MEMORY;
        memcpy(buf, in + 1, len - 1);
        *out = buf; *out_n = len - 1;
        return 0;
    }
    if (len < HDR || memcmp(in, MAGIC, 4)) return MOC5_ERR_CORRUPT;
    mode = in[4]; axis = in[5];
    order = get16s(in + 6); sb = get16s(in + 8); packed = get16s(in + 10);
    n = get32(in + 12); gx = get32(in + 16); gy = get32(in + 20);
    if (n > MAX_DECLARED) return MOC5_ERR_CORRUPT;
    has_shifts = (packed & SHIFT_FLAG) != 0;
    packed &= ~SHIFT_FLAG;
    lit = packed / 16; mm = packed % 16;
    if (mode == 2) {
        uLongf dn = n;
        buf = (uint8_t *)malloc(n ? n : 1);
        if (!buf) return MOC5_ERR_MEMORY;
        if (uncompress(buf, &dn, in + HDR, (uLong)(len - HDR)) != Z_OK || dn != n) {
            free(buf); return MOC5_ERR_CORRUPT;
        }
        *out = buf; *out_n = n;
        return 0;
    }
    if (mode == TABLE_MODE) {
        uint8_t *inner = NULL, *text = NULL; size_t inner_n = 0, text_n = 0;
        if (depth) return MOC5_ERR_CORRUPT;            /* no nested table containers */
        rc = decompress_depth(in + HDR, len - HDR, &inner, &inner_n, 1);
        if (rc) return rc;
        rc = tab_decode(inner, inner_n, n, &text, &text_n);
        free(inner);
        if (rc) return rc;
        if (text_n != n) { free(text); return MOC5_ERR_CORRUPT; }
        *out = text; *out_n = n;
        return 0;
    }
    if (mode != 4) return MOC5_ERR_UNSUPPORTED;
    if (n == 0) { *out = (uint8_t *)malloc(1); *out_n = 0; return *out ? 0 : MOC5_ERR_MEMORY; }
    if (!(axis <= 5 || axis == AXIS_NONE) || order < 1 || order > 8 || sb < 1 || sb > 8)
        return MOC5_ERR_CORRUPT;
    if (lit > 4) return MOC5_ERR_CORRUPT;
    if (lit < 3) return MOC5_ERR_UNSUPPORTED;
    if (gx < 1 || gy < 1 || gx > n || gy > n) return MOC5_ERR_CORRUPT;
    if (!has_shifts) return MOC5_ERR_CORRUPT;
    skip = axis == 5 ? (size_t)((n + BLOCK - 1) / BLOCK) : 0;
    off = HDR + skip;
    if (len < off + 2) return MOC5_ERR_CORRUPT;
    {
        const uint8_t *s = in + off;
        int sh[4] = { s[0] & 15, s[0] >> 4, s[1] & 15, (s[1] >> 4) + 8 };
        if ((rc = init_tables())) return rc;
        h = new_model(0, sh, lit == 4);
        if (!h) return MOC5_ERR_MEMORY;
        moc5_decode_init(h, in + off + 2, len - off - 2);
    }
    resid = (uint8_t *)malloc(n);
    if (!resid) { moc5_free(h); return MOC5_ERR_MEMORY; }
    rc = moc5_lz_decode(h, resid, n, (int)gx, (int)gy, order, sb, mm, axis);
    moc5_free(h);
    if (rc) { free(resid); return MOC5_ERR_CORRUPT; }
    if (axis == AXIS_NONE) { *out = resid; *out_n = n; return 0; }
    buf = (uint8_t *)malloc(n);
    if (!buf) { free(resid); return MOC5_ERR_MEMORY; }
    if (axis == 5)
        rc = moc5_adaptive_dec(resid, in + HDR, buf, n, gx, gy, (int64_t)skip);
    else if (axis == 4)
        rc = moc5_med(resid, buf, n, gx, gy, 1);
    else
        rc = moc5_delta(resid, buf, n, axis, gx, gy, 1);
    free(resid);
    if (rc) { free(buf); return MOC5_ERR_CORRUPT; }
    *out = buf; *out_n = n;
    return 0;
}

int moc5_decompress(const uint8_t *in, size_t len, uint8_t **out, size_t *out_n)
{
    return decompress_depth(in, len, out, out_n, 0);
}

/* --- encode ------------------------------------------------------------------- */
typedef struct { int axis; uint32_t nx, ny; int order, sb, mm; int sh[4]; } cfg_t;
static uint32_t cfg_ny(const cfg_t *c, size_t n)
{
    if (c->axis == AXIS_NONE) return (uint32_t)n;
    return c->ny ? c->ny : (uint32_t)((n + c->nx - 1) / c->nx);
}

static const int SHIFTS[3][4] = { {1, 5, 4, 17}, {2, 4, 4, 17}, {1, 4, 5, 17} };

/* One ROLZ encode of `data` under `c`; returns the body (shifts + stream) or NULL. */
static uint8_t *encode_cfg(const uint8_t *data, size_t n, const cfg_t *c, size_t *body_n)
{
    uint32_t nx = c->axis == AXIS_NONE ? 1 : c->nx;
    uint32_t ny = cfg_ny(c, n);
    uint8_t *resid = NULL, *ctxs = NULL, *body = NULL;
    const uint8_t *stream;
    size_t sn;
    void *h = NULL;
    if (init_tables()) return NULL;
    resid = (uint8_t *)malloc(n); ctxs = (uint8_t *)malloc(n);
    if (!resid || !ctxs) goto done;
    if (c->axis == AXIS_NONE) memcpy(resid, data, n);
    else if (predict(data, resid, n, c->axis, nx, ny)) goto done;
    if (moc5_contexts(resid, ctxs, n, (int)nx, (int)ny)) goto done;
    h = new_model(1, c->sh, 1);
    if (!h) goto done;
    if (moc5_lz_encode(h, resid, n, (int)nx, (int)ny, ctxs, c->order, c->sb, c->mm, c->axis, 1))
        goto done;
    stream = moc5_finish(h, &sn);
    body = (uint8_t *)malloc(sn + 2);
    if (!body) goto done;
    body[0] = (uint8_t)(c->sh[0] | (c->sh[1] << 4));
    body[1] = (uint8_t)(c->sh[2] | ((c->sh[3] - 8) << 4));
    memcpy(body + 2, stream, sn);
    *body_n = sn + 2;
done:
    if (h) moc5_free(h);
    free(resid); free(ctxs);
    return body;
}

static size_t cfg_size(const uint8_t *data, size_t n, const cfg_t *c)
{
    size_t bn = 0;
    uint8_t *b = encode_cfg(data, n, c, &bn);
    free(b);
    return b ? bn : (size_t)-1;
}

static cfg_t base_cfg(void)
{
    cfg_t c = { AXIS_NONE, 1, 0, 3, 2, 3, { 1, 5, 4, 17 } };
    return c;
}

static int compress_core(const uint8_t *in, size_t n, int effort, uint8_t **out, size_t *out_n)
{
    cfg_t best = base_cfg();
    uint8_t *blob = NULL, *body = NULL, *zbuf = NULL;
    size_t blob_n = n + 1, body_n = 0;
    int rc;
    *out = NULL; *out_n = 0;
    if (n > MAX_DECLARED) return MOC5_ERR_CORRUPT;
    if ((rc = init_tables())) return rc;
    /* stored is the floor */
    blob = (uint8_t *)malloc(n + 1);
    if (!blob) return MOC5_ERR_MEMORY;
    blob[0] = STORED_TAG;
    if (n) memcpy(blob + 1, in, n);
    if (n < 16) goto finish;
    /* deflate */
    {
        uLongf zl = compressBound((uLong)n);
        zbuf = (uint8_t *)malloc(HDR + zl);
        if (zbuf && compress2(zbuf + HDR, &zl, in, (uLong)n, 9) == Z_OK && HDR + zl < blob_n) {
            put_header(zbuf, 2, 0, 0, 0, 0, (uint32_t)n, 0, 0);
            free(blob); blob = zbuf; zbuf = NULL; blob_n = HDR + zl;
        }
        free(zbuf); zbuf = NULL;
    }
    if (effort < 0) effort = 0;
    if (effort > 2) effort = 2;
    if (effort > 0) {
        /* choose a geometry and settings on a prefix, then encode the whole file once */
        size_t m = n < (effort == 1 ? 32768u : 65536u) ? n : (effort == 1 ? 32768u : 65536u);
        size_t bestsz = cfg_size(in, m, &best);
        static const uint32_t widths[] = { 16, 32, 64, 128, 256, 512, 1024, 2048, 4096 };
        static const int axes[] = { 0, 1, 2, 4 };
        size_t w, a;
        uint32_t cube = 1;
        for (a = 0; a < 4; a++)
            for (w = 0; w < sizeof widths / sizeof widths[0]; w++) {
                cfg_t c = base_cfg();
                size_t sz;
                if ((size_t)widths[w] * 2 > m) continue;
                c.axis = axes[a]; c.nx = widths[w];
                sz = cfg_size(in, m, &c);
                if (sz < bestsz) { bestsz = sz; best = c; }
            }
        /* a cube, for volumes: nx = ny = cbrt(n); screened on the whole file's shape */
        while ((uint64_t)(cube + 1) * (cube + 1) * (cube + 1) <= (uint64_t)n) cube++;
        if (cube >= 4 && m == n) {
            static const int caxes[] = { 2, 3, 4 };
            for (a = 0; a < 3; a++) {
                cfg_t c = base_cfg();
                size_t sz;
                c.axis = caxes[a]; c.nx = cube; c.ny = cube;
                sz = cfg_size(in, m, &c);
                if (sz < bestsz) { bestsz = sz; best = c; }
            }
        }
        if (effort == 2) {
            int s, o;
            cfg_t top = best;
            for (s = 0; s < 3; s++)
                for (o = 3; o <= 4; o++) {
                    cfg_t c = top;
                    size_t sz;
                    memcpy(c.sh, SHIFTS[s], sizeof c.sh); c.order = o;
                    sz = cfg_size(in, m, &c);
                    if (sz < bestsz) { bestsz = sz; best = c; }
                }
        }
    }
    body = encode_cfg(in, n, &best, &body_n);
    if (body && HDR + (best.axis == 5 ? 0 : 0) + body_n < blob_n) {
        uint32_t gx = best.axis == AXIS_NONE ? 1 : best.nx;
        uint32_t gy = cfg_ny(&best, n);
        uint8_t *b = (uint8_t *)malloc(HDR + body_n);
        if (b) {
            put_header(b, 4, best.axis, best.order, best.sb, SHIFT_FLAG | (4 * 16 + best.mm),
                       (uint32_t)n, gx, gy);
            memcpy(b + HDR, body, body_n);
            free(blob); blob = b; blob_n = HDR + body_n;
        }
    }
    free(body);
finish:
    *out = blob; *out_n = blob_n;
    return 0;
}

int moc5_compress(const uint8_t *in, size_t n, int effort, uint8_t **out, size_t *out_n)
{
    uint8_t *blob = NULL, *t = NULL, *inner = NULL;
    size_t blob_n = 0, t_n = 0, inner_n = 0;
    int rc = compress_core(in, n, effort, &blob, &blob_n);
    *out = NULL; *out_n = 0;
    if (rc) return rc;
    if (tab_encode(in, n, &t, &t_n) == 0 && t) {
        if (compress_core(t, t_n, effort, &inner, &inner_n) == 0 && HDR + inner_n < blob_n) {
            uint8_t *w = (uint8_t *)malloc(HDR + inner_n);
            if (w) {
                put_header(w, TABLE_MODE, 0, 0, 0, 0, (uint32_t)n, 0, 0);
                memcpy(w + HDR, inner, inner_n);
                free(blob); blob = w; blob_n = HDR + inner_n;
            }
        }
        free(inner); free(t);
    }
    *out = blob; *out_n = blob_n;
    return 0;
}
