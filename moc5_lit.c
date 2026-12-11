/* moc5_lit.c -- literal model 3 and the range coder it codes through, in C.
 *
 * The Python model costs 3.1-3.5x what literal model 2 costs, which is minutes
 * per experiment on a 160 KB file.  This is the same integer arithmetic with the
 * same tables, compiled: it owns the arithmetic coder for the whole stream, so
 * the structure bits (match flags, lengths, slot indices) are coded here too and
 * the Python loop hands each one over as a probability.
 *
 * Exactness is a requirement, not a nicety: sizes have to be reproducible, so
 * this must produce the same bytes as moc5_rc.py's RangeEncoder and
 * _lit3_code.  tests.py checks that on the corpus.
 *
 * The SQUASH/STRETCH tables and the APM starting tables are built in Python and
 * copied in, so there is exactly one definition of each in the project.
 */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define LIT_BITS 20
#define LIT_SIZE (1u << LIT_BITS)
#define LIT_MASK (LIT_SIZE - 1)
#define LIT_SHIFT (64 - LIT_BITS)
#define TOP (1u << 24)
#define MASK32 0xFFFFFFFFu
#define MIX_CLAMP 4096
#define APM_CTX 4096
#define APM_BINS 33
#define APM2_CTX 16384
#define APM2_BINS 33
#define APM2_W 4
#define N_IN 10
#define W0 25
#define WF 85
#define CM3_NONE 256

typedef struct {
    uint64_t low;      /* one bit wider than the range: the carry lives here */
    uint32_t range, cache;
    int cache_size;
    uint8_t *buf;
    size_t len, cap;
    const uint8_t *in;
    size_t inpos, inlen;
    uint32_t code;
    int enc;
} rc_t;

typedef struct {
    rc_t rc;
    uint16_t *m0, *m1, *m2, *m3, *m4, *m5, *m6, *m7, *m8, *m9;
    int32_t *wa, *wb, *wc, *wf;
    uint16_t *apm, *apm2;
    uint16_t squash[4096];
    int16_t stretch[2049];
    int shc, sA1, sA2, shm;   /* counter, APM1, APM2, mixer adaptation shifts */
    int adapt;                /* literal mode 4: adaptive-rate counters */
    /* EXPERIMENT: extra contexts, chosen by MOC5_X (comma list of ids) */
    int nextra, xid[12];
    uint16_t *mx[12];
    int32_t *wax, *wbx, *wcx;
    uint32_t xa, xb, xc, xd, col, above, above2, indent;   /* side channel from the loop */
} moc5_t;

/* --- range coder: LZMA SDK layout, matching moc5_rc.RangeEncoder ------------- */

static void rc_shift_low(rc_t *c)
{
    if (c->low < 0xFF000000u || c->low > MASK32) {
        uint32_t carry = (uint32_t)(c->low >> 32);
        uint32_t temp = c->cache;
        for (;;) {
            if (c->len == c->cap) {
                size_t cap = c->cap ? c->cap * 2 : 65536;
                uint8_t *nb = (uint8_t *)realloc(c->buf, cap);
                if (!nb) abort();
                c->buf = nb;
                c->cap = cap;
            }
            c->buf[c->len++] = (uint8_t)(temp + carry);
            temp = 0xFF;
            if (--c->cache_size == 0) break;
        }
        c->cache = (c->low >> 24) & 0xFF;
    }
    c->cache_size++;
    c->low = (c->low << 8) & MASK32;
}

static int rc_next(rc_t *c)
{
    return c->inpos < c->inlen ? c->in[c->inpos++] : 0;
}

static void rc_bit(rc_t *c, int p, int bit)
{
    uint32_t bound = (c->range >> 11) * (uint32_t)p;
    if (bit) {
        c->low += bound;
        c->range -= bound;
    } else {
        c->range = bound;
    }
    while (c->range < TOP) {
        c->range = (c->range << 8) & MASK32;
        rc_shift_low(c);
    }
}

static int rc_bit_dec(rc_t *c, int p)
{
    uint32_t bound = (c->range >> 11) * (uint32_t)p;
    int bit;
    if (c->code < bound) {
        c->range = bound;
        bit = 0;
    } else {
        c->code -= bound;
        c->range -= bound;
        bit = 1;
    }
    while (c->range < TOP) {
        c->range = (c->range << 8) & MASK32;
        c->code = ((c->code << 8) | (uint32_t)rc_next(c)) & MASK32;
    }
    return bit;
}

/* --- context indices -------------------------------------------------------- */

static inline uint32_t h64(uint64_t v, uint64_t mult)
{
    return (uint32_t)((v * mult) >> LIT_SHIFT) & LIT_MASK;
}

/* --- the model -------------------------------------------------------------- */

static inline uint16_t *alloc_counters(size_t n)
{
    uint16_t *p = (uint16_t *)malloc(n * sizeof(uint16_t));
    size_t i;
    if (!p) abort();
    for (i = 0; i < n; i++) p[i] = 2048;
    return p;
}

static inline int32_t *alloc_weights(size_t n, int32_t init)
{
    int32_t *p = (int32_t *)malloc(n * sizeof(int32_t));
    size_t i;
    if (!p) abort();
    for (i = 0; i < n; i++) p[i] = init;
    return p;
}

/* One counter update.  Plain mode: p moves by 1/2^shc.  Adaptive mode (literal
 * mode 4): the slot is a 12-bit probability over a 4-bit count and the rate is
 * 1/(count + 1.5); mirrors moc5_rc._adapt. */
static int ADRATE[16];
static int ADLIM_BASE = 3, ADLIM_MUL = 2;
static inline void upd(uint16_t *c, int bit, int shc, int adapt)
{
    if (!adapt) {
        if (bit) *c -= *c >> shc; else *c += (2048 - *c) >> shc;
        return;
    }
    {
        int v = *c, n = v & 15, p = v >> 4;
        int lim = ADLIM_BASE + ADLIM_MUL * shc, r = ADRATE[n];
        if (lim > 15) lim = 15;
        if (bit) {
            p -= (p * r) >> 16;
            if (p < 1) p = 1;
        } else {
            p += ((4095 - p) * r) >> 16;
            if (p > 4094) p = 4094;
        }
        *c = (uint16_t)((p << 4) | (n < lim ? n + 1 : lim));
    }
}

void *moc5_new(int enc)
{
    moc5_t *m = (moc5_t *)calloc(1, sizeof(moc5_t));
    if (!m) return NULL;
    m->rc.enc = enc;
    m->rc.range = MASK32;
    m->rc.cache_size = 1;
    m->m0 = alloc_counters(256);
    m->m1 = alloc_counters(1u << 16);
    m->m2 = alloc_counters(LIT_SIZE);
    m->m3 = alloc_counters(LIT_SIZE);
    m->m4 = alloc_counters(LIT_SIZE);
    m->m5 = alloc_counters(LIT_SIZE);
    m->m6 = alloc_counters(LIT_SIZE);
    m->m7 = alloc_counters(LIT_SIZE);
    m->m8 = alloc_counters(256u * 257u);
    m->m9 = alloc_counters(256u * 257u);
    m->wa = alloc_weights(256 * N_IN, W0);
    m->wb = alloc_weights(256 * N_IN, W0);
    m->wc = alloc_weights(8 * N_IN, W0);
    m->wf = alloc_weights(256 * 3, WF);
    m->apm = (uint16_t *)malloc(sizeof(uint16_t) * APM_CTX * APM_BINS);
    m->apm2 = (uint16_t *)malloc(sizeof(uint16_t) * APM2_CTX * APM2_BINS);
    if (!m->apm || !m->apm2) abort();
    return m;
}

void moc5_tables(void *h, const uint16_t *squash, const int16_t *stretch,
                 const uint16_t *apm_tmpl, const uint16_t *apm2_tmpl)
{
    moc5_t *m = (moc5_t *)h;
    memcpy(m->squash, squash, sizeof(uint16_t) * 4096);
    memcpy(m->stretch, stretch, sizeof(int16_t) * 2049);
    memcpy(m->apm, apm_tmpl, sizeof(uint16_t) * APM_CTX * APM_BINS);
    memcpy(m->apm2, apm2_tmpl, sizeof(uint16_t) * APM2_CTX * APM2_BINS);
}

void moc5_free(void *h)
{
    moc5_t *m = (moc5_t *)h;
    if (!m) return;
    free(m->rc.buf);
    free(m->m0); free(m->m1); free(m->m2); free(m->m3); free(m->m4);
    free(m->m5); free(m->m6); free(m->m7); free(m->m8); free(m->m9);
    free(m->wa); free(m->wb); free(m->wc); free(m->wf);
    free(m->apm); free(m->apm2);
    free(m);
}

/* A structure bit, against a probability the caller supplies and updates. */
int moc5_bit(void *h, int p, int bit)
{
    moc5_t *m = (moc5_t *)h;
    if (m->rc.enc) {
        rc_bit(&m->rc, p, bit);
        return bit;
    }
    return rc_bit_dec(&m->rc, p);
}

void moc5_decode_init(void *h, const uint8_t *buf, size_t len)
{
    moc5_t *m = (moc5_t *)h;
    int i;
    m->rc.in = buf;
    m->rc.inlen = len;
    m->rc.inpos = 0;
    m->rc.range = MASK32;
    m->rc.code = 0;
    for (i = 0; i < 5; i++)
        m->rc.code = ((m->rc.code << 8) | (uint32_t)rc_next(&m->rc)) & MASK32;
}

const uint8_t *moc5_finish(void *h, size_t *len)
{
    moc5_t *m = (moc5_t *)h;
    int i;
    for (i = 0; i < 5; i++) rc_shift_low(&m->rc);
    *len = m->rc.len;
    return m->rc.buf;
}

/* One literal byte: eight bits through nine context models, three layer-1
 * mixers, a layer-2 mixer and two APM stages.  Mirrors _lit3_code exactly. */
/* has2d is a flag, not a reserved cx2 value: cx2 is a 32-bit hash of four
 * neighbour bytes times an odd constant, so every 32-bit value including
 * 0xFFFFFFFF is a legal context and none may double as a sentinel. */
/* ---- EXPERIMENT: generic model with extra contexts ----------------------- */
static uint32_t xctx(moc5_t *m, int id, uint64_t hist, int mp, uint32_t prev)
{
    switch (id) {
    case 0:  return h64(hist & 0xFFFFFFu, 0xA24BAED4963EE407ULL);          /* order 3 */
    case 1:  return h64(hist & 0xFFFFFFFFFFULL, 0x9FB21C651E98DF25ULL);    /* order 5 */
    case 2:  return h64(hist, 0xD1B54A32D192ED03ULL);                      /* order 8 */
    case 3:  return h64((hist >> 8) & 0xFFFFu, 0xB492B66FBE98F273ULL);     /* bytes 1,2 */
    case 4:  return h64((hist & 0xFFu) | (((hist >> 16) & 0xFFu) << 8), 0xC6A4A7935BD1E995ULL);
    case 5:  return h64((uint64_t)mp << 8 | prev, 0xE7037ED1A0B428DBULL);  /* match byte + order 1 */
    case 6:  return h64((uint64_t)mp << 16 | (hist & 0xFFFFu), 0x8EBC6AF09C88C6E3ULL);
    case 7:  return h64(((uint64_t)(m->xa >> 2) << 8) | (m->xb >> 2), 0x589965CC75374CC3ULL);   /* coarse W,N */
    case 8:  return h64(((uint64_t)m->xa << 8) | m->xb, 0x1D8E4E27C47D124FULL);                /* W,N exact */
    case 9:  return h64(((uint64_t)m->xa << 16) | (m->xb << 8) | m->xc, 0x2545F4914F6CDD1DULL);/* W,N,NW */
    case 10: return h64(((uint64_t)m->above << 8) | prev, 0x94D049BB133111EBULL);               /* char above + prev */
    case 11: return h64(((uint64_t)(m->col < 255 ? m->col : 255) << 8) | m->above, 0xBF58476D1CE4E5B9ULL);
    case 12: return h64(((uint64_t)m->indent << 16) | (hist & 0xFFFFu), 0x6C8E9CF570932BD5ULL); /* indent + order 2 */
    case 13: return h64(((uint64_t)m->xa << 16) | (m->xd << 8) | m->xb, 0xFF51AFD7ED558CCDULL);/* W,NE,N */
    case 14: return h64(((uint64_t)((m->xa + m->xb) >> 1) << 8) | (m->xc), 0xC4CEB9FE1A85EC53ULL);
    default: return 0;
    }
}

static int lit3x(moc5_t *m, uint64_t hist, int mp, uint32_t cx2, int has2d, int grad, int byte)
{
    const uint16_t *SQUASH = m->squash;
    const int16_t *STRETCH = m->stretch;
    int32_t *wa = m->wax, *wb = m->wbx, *wc = m->wcx, *wf = m->wf;
    uint16_t *apm = m->apm, *apm2 = m->apm2;
    int shc = m->shc, sA1 = m->sA1, sA2 = m->sA2, shm = m->shm;
    const int adapt = m->adapt, rs = adapt ? 5 : 0;
    const int NI = 10 + m->nextra, ST = 16;
    uint16_t *tab[26];
    uint32_t hx[26], idx[26];
    int32_t s[26];
    uint32_t prev, h2, h4, h6, sp, wh, node = 1;
    int out = 0, i, k;
    const int lim = APM_BINS - 2, lim2 = APM2_BINS - 2;

    prev = (uint32_t)(hist & 0xFF);
    h2 = h64(hist & 0xFFFFu, 0x9E3779B97F4A7C15ULL);
    h4 = h64(hist & 0xFFFFFFFFu, 0xC2B2AE3D27D4EB4FULL);
    h6 = h64(hist & 0xFFFFFFFFFFFFULL, 0xD6E8FEB86659FD93ULL);
    sp = (uint32_t)((((uint64_t)(((hist >> 8) & 0xFF) << 8) |
                      ((hist >> 24) & 0xFF)) * 0x9E3779B1ULL) & LIT_MASK);
    {
        uint64_t w = 0; int kk = 0, sh;
        for (sh = 0; sh < 48; sh += 8) {
            uint32_t b = (uint32_t)((hist >> sh) & 0xFF);
            if (b >= 65 && b <= 90) { w = w * 37 + b + 32; kk++; }
            else if (b >= 97 && b <= 122) { w = w * 37 + b; kk++; }
            else break;
        }
        wh = (uint32_t)(((w * 0x85EBCA6BULL) ^ ((uint64_t)kk * 0x9E3779B1ULL) ^
                         ((uint64_t)prev * 0xC2B2AE35ULL)) & LIT_MASK);
    }
    tab[0]=m->m0; tab[1]=m->m1; tab[2]=m->m2; tab[3]=m->m3; tab[4]=m->m4; tab[5]=m->m5;
    tab[6]=m->m6; tab[7]=m->m7; tab[8]=m->m8; tab[9]=m->m9;
    for (k = 0; k < m->nextra; k++) {
        tab[10 + k] = m->mx[k];
        hx[10 + k] = xctx(m, m->xid[k], hist, mp, prev);
    }
    for (i = 7; i >= 0; i--) {
        int32_t pa, pb, pc, p, pr, pr2, pf, ta, tb, tc, x, x2;
        int j0, k0, frac, frac2, a0, a1, b0, b1, bit, tgt, ea, eb2, ec, ef, v;
        int64_t d;
        uint32_t a, b, c, abase, bbase;
        int f;
        idx[0] = node;
        idx[1] = (prev << 8) | node;
        idx[2] = (h2 ^ (node * 0x9E3779B9u)) & LIT_MASK;
        idx[3] = (h4 ^ (node * 0x85EBCA6Bu)) & LIT_MASK;
        idx[4] = (h6 ^ (node * 0xC2B2AE35u)) & LIT_MASK;
        idx[5] = (sp ^ (node * 0x27D4EB2Fu)) & LIT_MASK;
        idx[6] = (wh ^ (node * 0x165667B1u)) & LIT_MASK;
        idx[7] = has2d ? (cx2 ^ (node * 0x9E3779B1u)) & LIT_MASK : 0;
        idx[8] = node * 257 + (uint32_t)mp;
        idx[9] = node * 257 + (uint32_t)grad;
        for (k = 10; k < NI; k++) idx[k] = (hx[k] ^ (node * (0x7FEB352Du + 2u * (uint32_t)k))) & LIT_MASK;
        for (k = 0; k < NI; k++) s[k] = STRETCH[tab[k][idx[k]] >> rs];

        a = node * ST;
        d = 0; for (k = 0; k < NI; k++) d += (int64_t)wa[a + k] * s[k];
        d >>= 8; if (d < -2047) d = -2047; else if (d > 2047) d = 2047;
        pa = SQUASH[d + 2047];
        b = prev * ST;
        d = 0; for (k = 0; k < NI; k++) d += (int64_t)wb[b + k] * s[k];
        d >>= 8; if (d < -2047) d = -2047; else if (d > 2047) d = 2047;
        pb = SQUASH[d + 2047];
        c = (node >> 5) * ST;
        d = 0; for (k = 0; k < NI; k++) d += (int64_t)wc[c + k] * s[k];
        d >>= 8; if (d < -2047) d = -2047; else if (d > 2047) d = 2047;
        pc = SQUASH[d + 2047];

        ta = STRETCH[pa]; tb = STRETCH[pb]; tc = STRETCH[pc];
        f = (int)(node * 3);
        d = (int64_t)wf[f] * ta + (int64_t)wf[f + 1] * tb + (int64_t)wf[f + 2] * tc;
        d >>= 8; if (d < -2047) d = -2047; else if (d > 2047) d = 2047;
        p = SQUASH[d + 2047];

        abase = (((prev << 4) | (node >> 4)) & (APM_CTX - 1)) * APM_BINS;
        x = STRETCH[p] + 2047; j0 = x >> 7; if (j0 > lim) j0 = lim; frac = x & 127;
        a0 = apm[abase + j0]; a1 = apm[abase + j0 + 1];
        pr = (a0 * (128 - frac) + a1 * frac) >> 7;
        bbase = ((h2 ^ ((node >> 3) * 0x9E3779B1u)) & (APM2_CTX - 1)) * APM2_BINS;
        x2 = STRETCH[pr] + 2047; k0 = x2 >> 7; if (k0 > lim2) k0 = lim2; frac2 = x2 & 127;
        b0 = apm2[bbase + k0]; b1 = apm2[bbase + k0 + 1];
        pr2 = (b0 * (128 - frac2) + b1 * frac2) >> 7;
        pf = (pr2 * APM2_W + pr * (4 - APM2_W)) >> 2;
        if (pf < 1) pf = 1; else if (pf > 2047) pf = 2047;

        if (m->rc.enc) { bit = (byte >> i) & 1; rc_bit(&m->rc, pf, bit); }
        else bit = rc_bit_dec(&m->rc, pf);
        tgt = (1 - bit) << 11;

        ef = tgt - p;
        v = wf[f] + ((ef * ta) >> shm); wf[f] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wf[f + 1] + ((ef * tb) >> shm); wf[f + 1] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wf[f + 2] + ((ef * tc) >> shm); wf[f + 2] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        ea = tgt - pa; eb2 = tgt - pb; ec = tgt - pc;
        for (k = 0; k < NI; k++) {
            v = wa[a + k] + ((ea * s[k]) >> shm); wa[a + k] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
            v = wb[b + k] + ((eb2 * s[k]) >> shm); wb[b + k] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
            v = wc[c + k] + ((ec * s[k]) >> shm); wc[c + k] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        }
        v = a0 + ((tgt - a0) >> sA1); apm[abase + j0] = (uint16_t)(v < 1 ? 1 : (v > 2047 ? 2047 : v));
        v = a1 + ((tgt - a1) >> sA1); apm[abase + j0 + 1] = (uint16_t)(v < 1 ? 1 : (v > 2047 ? 2047 : v));
        v = b0 + ((tgt - b0) >> sA2); apm2[bbase + k0] = (uint16_t)(v < 1 ? 1 : (v > 2047 ? 2047 : v));
        v = b1 + ((tgt - b1) >> sA2); apm2[bbase + k0 + 1] = (uint16_t)(v < 1 ? 1 : (v > 2047 ? 2047 : v));
        for (k = 0; k < NI; k++) upd(tab[k] + idx[k], bit, shc, adapt);
        out = (out << 1) | bit;
        node = (node << 1) | bit;
    }
    return out;
}

int moc5_lit3(void *h, uint64_t hist, int mp, uint32_t cx2, int has2d, int grad,
              int byte)
{
    moc5_t *m = (moc5_t *)h;
    if (m->nextra >= 0 && m->wax) return lit3x(m, hist, mp, cx2, has2d, grad, byte);
    const uint16_t *SQUASH = m->squash;
    const int16_t *STRETCH = m->stretch;
    uint16_t *m0 = m->m0, *m1 = m->m1, *m2 = m->m2, *m3 = m->m3;
    uint16_t *m4 = m->m4, *m5 = m->m5, *m6 = m->m6, *m7 = m->m7;
    uint16_t *m8 = m->m8, *m9 = m->m9;
    int32_t *wa = m->wa, *wb = m->wb, *wc = m->wc, *wf = m->wf;
    uint16_t *apm = m->apm, *apm2 = m->apm2;
    /* shifts: counter, APM1, APM2, mixer -- supplied by the caller */
    int shc = m->shc, sA1 = m->sA1, sA2 = m->sA2, shm = m->shm;
    const int adapt = m->adapt, rs = adapt ? 5 : 0;
    uint32_t prev, h2, h4, h6, sp, wh;
    uint32_t node = 1;
    int out = 0, i;
    const int lim = APM_BINS - 2, lim2 = APM2_BINS - 2;

    prev = (uint32_t)(hist & 0xFF);
    h2 = h64(hist & 0xFFFFu, 0x9E3779B97F4A7C15ULL);
    h4 = h64(hist & 0xFFFFFFFFu, 0xC2B2AE3D27D4EB4FULL);
    h6 = h64(hist & 0xFFFFFFFFFFFFULL, 0xD6E8FEB86659FD93ULL);
    sp = (uint32_t)((((uint64_t)(((hist >> 8) & 0xFF) << 8) |
                      ((hist >> 24) & 0xFF)) * 0x9E3779B1ULL) & LIT_MASK);
    {
        uint64_t w = 0;
        int k = 0, sh;
        for (sh = 0; sh < 48; sh += 8) {
            uint32_t b = (uint32_t)((hist >> sh) & 0xFF);
            if (b >= 65 && b <= 90) {
                w = w * 37 + b + 32;
                k++;
            } else if (b >= 97 && b <= 122) {
                w = w * 37 + b;
                k++;
            } else {
                break;
            }
        }
        wh = (uint32_t)(((w * 0x85EBCA6BULL) ^ ((uint64_t)k * 0x9E3779B1ULL) ^
                         ((uint64_t)prev * 0xC2B2AE35ULL)) & LIT_MASK);
    }

    for (i = 7; i >= 0; i--) {
        uint32_t i0 = node;
        uint32_t i1 = (prev << 8) | node;
        uint32_t i2 = (h2 ^ (node * 0x9E3779B9u)) & LIT_MASK;
        uint32_t i3 = (h4 ^ (node * 0x85EBCA6Bu)) & LIT_MASK;
        uint32_t i4 = (h6 ^ (node * 0xC2B2AE35u)) & LIT_MASK;
        uint32_t i5 = (sp ^ (node * 0x27D4EB2Fu)) & LIT_MASK;
        uint32_t i6 = (wh ^ (node * 0x165667B1u)) & LIT_MASK;
        uint32_t i7 = has2d ? (cx2 ^ (node * 0x9E3779B1u)) & LIT_MASK : 0;
        uint32_t i8 = node * 257 + (uint32_t)mp;
        uint32_t i9 = node * 257 + (uint32_t)grad;
        int32_t s0 = STRETCH[m0[i0] >> rs], s1 = STRETCH[m1[i1] >> rs];
        int32_t s2 = STRETCH[m2[i2] >> rs], s3 = STRETCH[m3[i3] >> rs];
        int32_t s4 = STRETCH[m4[i4] >> rs], s5 = STRETCH[m5[i5] >> rs];
        int32_t s6 = STRETCH[m6[i6] >> rs], s7 = STRETCH[m7[i7] >> rs];
        int32_t s8 = STRETCH[m8[i8] >> rs], s9 = STRETCH[m9[i9] >> rs];
        int64_t d;
        int32_t pa, pb, pc, p, pr, pr2, pf, ta, tb, tc, x, x2;
        int j0, k0, frac, frac2, a0, a1, b0, b1, bit, tgt, ea, eb2, ec, ef, v;
        uint32_t a = node * N_IN, b, c, abase, bbase;
        int f;

        d = (int64_t)wa[a] * s0 + (int64_t)wa[a + 1] * s1 + (int64_t)wa[a + 2] * s2 +
            (int64_t)wa[a + 3] * s3 + (int64_t)wa[a + 4] * s4 +
            (int64_t)wa[a + 5] * s5 + (int64_t)wa[a + 6] * s6 +
            (int64_t)wa[a + 7] * s7 + (int64_t)wa[a + 8] * s8 +
            (int64_t)wa[a + 9] * s9;
        d >>= 8;
        if (d < -2047) d = -2047; else if (d > 2047) d = 2047;
        pa = SQUASH[d + 2047];

        b = prev * N_IN;
        d = (int64_t)wb[b] * s0 + (int64_t)wb[b + 1] * s1 + (int64_t)wb[b + 2] * s2 +
            (int64_t)wb[b + 3] * s3 + (int64_t)wb[b + 4] * s4 +
            (int64_t)wb[b + 5] * s5 + (int64_t)wb[b + 6] * s6 +
            (int64_t)wb[b + 7] * s7 + (int64_t)wb[b + 8] * s8 +
            (int64_t)wb[b + 9] * s9;
        d >>= 8;
        if (d < -2047) d = -2047; else if (d > 2047) d = 2047;
        pb = SQUASH[d + 2047];

        c = (node >> 5) * N_IN;
        d = (int64_t)wc[c] * s0 + (int64_t)wc[c + 1] * s1 + (int64_t)wc[c + 2] * s2 +
            (int64_t)wc[c + 3] * s3 + (int64_t)wc[c + 4] * s4 +
            (int64_t)wc[c + 5] * s5 + (int64_t)wc[c + 6] * s6 +
            (int64_t)wc[c + 7] * s7 + (int64_t)wc[c + 8] * s8 +
            (int64_t)wc[c + 9] * s9;
        d >>= 8;
        if (d < -2047) d = -2047; else if (d > 2047) d = 2047;
        pc = SQUASH[d + 2047];

        ta = STRETCH[pa];
        tb = STRETCH[pb];
        tc = STRETCH[pc];
        f = (int)(node * 3);
        d = (int64_t)wf[f] * ta + (int64_t)wf[f + 1] * tb + (int64_t)wf[f + 2] * tc;
        d >>= 8;
        if (d < -2047) d = -2047; else if (d > 2047) d = 2047;
        p = SQUASH[d + 2047];

        abase = (((prev << 4) | (node >> 4)) & (APM_CTX - 1)) * APM_BINS;
        x = STRETCH[p] + 2047;
        j0 = x >> 7;
        if (j0 > lim) j0 = lim;
        frac = x & 127;
        a0 = apm[abase + j0];
        a1 = apm[abase + j0 + 1];
        pr = (a0 * (128 - frac) + a1 * frac) >> 7;

        bbase = ((h2 ^ ((node >> 3) * 0x9E3779B1u)) & (APM2_CTX - 1)) * APM2_BINS;
        x2 = STRETCH[pr] + 2047;
        k0 = x2 >> 7;
        if (k0 > lim2) k0 = lim2;
        frac2 = x2 & 127;
        b0 = apm2[bbase + k0];
        b1 = apm2[bbase + k0 + 1];
        pr2 = (b0 * (128 - frac2) + b1 * frac2) >> 7;
        pf = (pr2 * APM2_W + pr * (4 - APM2_W)) >> 2;
        if (pf < 1) pf = 1; else if (pf > 2047) pf = 2047;

        if (m->rc.enc) {
            bit = (byte >> i) & 1;
            rc_bit(&m->rc, pf, bit);
        } else {
            bit = rc_bit_dec(&m->rc, pf);
        }
        tgt = (1 - bit) << 11;

        ef = tgt - p;
        v = wf[f] + ((ef * ta) >> shm);
        wf[f] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wf[f + 1] + ((ef * tb) >> shm);
        wf[f + 1] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wf[f + 2] + ((ef * tc) >> shm);
        wf[f + 2] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);

        ea = tgt - pa;
        v = wa[a] + ((ea * s0) >> shm);
        wa[a] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wa[a + 1] + ((ea * s1) >> shm);
        wa[a + 1] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wa[a + 2] + ((ea * s2) >> shm);
        wa[a + 2] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wa[a + 3] + ((ea * s3) >> shm);
        wa[a + 3] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wa[a + 4] + ((ea * s4) >> shm);
        wa[a + 4] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wa[a + 5] + ((ea * s5) >> shm);
        wa[a + 5] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wa[a + 6] + ((ea * s6) >> shm);
        wa[a + 6] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wa[a + 7] + ((ea * s7) >> shm);
        wa[a + 7] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wa[a + 8] + ((ea * s8) >> shm);
        wa[a + 8] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wa[a + 9] + ((ea * s9) >> shm);
        wa[a + 9] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);

        eb2 = tgt - pb;
        v = wb[b] + ((eb2 * s0) >> shm);
        wb[b] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wb[b + 1] + ((eb2 * s1) >> shm);
        wb[b + 1] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wb[b + 2] + ((eb2 * s2) >> shm);
        wb[b + 2] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wb[b + 3] + ((eb2 * s3) >> shm);
        wb[b + 3] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wb[b + 4] + ((eb2 * s4) >> shm);
        wb[b + 4] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wb[b + 5] + ((eb2 * s5) >> shm);
        wb[b + 5] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wb[b + 6] + ((eb2 * s6) >> shm);
        wb[b + 6] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wb[b + 7] + ((eb2 * s7) >> shm);
        wb[b + 7] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wb[b + 8] + ((eb2 * s8) >> shm);
        wb[b + 8] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wb[b + 9] + ((eb2 * s9) >> shm);
        wb[b + 9] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);

        ec = tgt - pc;
        v = wc[c] + ((ec * s0) >> shm);
        wc[c] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wc[c + 1] + ((ec * s1) >> shm);
        wc[c + 1] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wc[c + 2] + ((ec * s2) >> shm);
        wc[c + 2] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wc[c + 3] + ((ec * s3) >> shm);
        wc[c + 3] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wc[c + 4] + ((ec * s4) >> shm);
        wc[c + 4] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wc[c + 5] + ((ec * s5) >> shm);
        wc[c + 5] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wc[c + 6] + ((ec * s6) >> shm);
        wc[c + 6] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wc[c + 7] + ((ec * s7) >> shm);
        wc[c + 7] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wc[c + 8] + ((ec * s8) >> shm);
        wc[c + 8] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);
        v = wc[c + 9] + ((ec * s9) >> shm);
        wc[c + 9] = v > MIX_CLAMP ? MIX_CLAMP : (v < -MIX_CLAMP ? -MIX_CLAMP : v);

        v = a0 + ((tgt - a0) >> sA1);
        apm[abase + j0] = (uint16_t)(v < 1 ? 1 : (v > 2047 ? 2047 : v));
        v = a1 + ((tgt - a1) >> sA1);
        apm[abase + j0 + 1] = (uint16_t)(v < 1 ? 1 : (v > 2047 ? 2047 : v));
        v = b0 + ((tgt - b0) >> sA2);
        apm2[bbase + k0] = (uint16_t)(v < 1 ? 1 : (v > 2047 ? 2047 : v));
        v = b1 + ((tgt - b1) >> sA2);
        apm2[bbase + k0 + 1] = (uint16_t)(v < 1 ? 1 : (v > 2047 ? 2047 : v));

        upd(m0 + i0, bit, shc, adapt);
        upd(m1 + i1, bit, shc, adapt);
        upd(m2 + i2, bit, shc, adapt);
        upd(m3 + i3, bit, shc, adapt);
        upd(m4 + i4, bit, shc, adapt);
        upd(m5 + i5, bit, shc, adapt);
        upd(m6 + i6, bit, shc, adapt);
        upd(m7 + i7, bit, shc, adapt);
        upd(m8 + i8, bit, shc, adapt);
        upd(m9 + i9, bit, shc, adapt);

        out = (out << 1) | bit;
        node = (node << 1) | bit;
    }
    return out;
}

/* Switch a fresh model to adaptive-rate counters: every slot starts at p = 0.5, n = 0. */
void moc5_set_adapt(void *h)
{
    moc5_t *m = (moc5_t *)h;
    uint16_t *t[10] = {m->m0, m->m1, m->m2, m->m3, m->m4, m->m5, m->m6, m->m7, m->m8, m->m9};
    size_t len[10] = {256, 1u << 16, LIT_SIZE, LIT_SIZE, LIT_SIZE, LIT_SIZE, LIT_SIZE,
                      LIT_SIZE, 256u * 257u, 256u * 257u};
    size_t k, i;
    m->adapt = 1;
    {
        const char *r = getenv("MOC5_ROFF");
        int off = r ? atoi(r) : 150, q;
        const char *lb = getenv("MOC5_LB"), *lm = getenv("MOC5_LM");
        ADLIM_BASE = lb ? atoi(lb) : 3; ADLIM_MUL = lm ? atoi(lm) : 2;
        for (q = 0; q < 16; q++) ADRATE[q] = (int)(6553600L / (q * 100 + off));
    }
    {
        const char *e = getenv("MOC5_X");
        int j;
        m->nextra = 0;
        if (e && *e) {
            char *dup = strdup(e), *tok = strtok(dup, ",");
            while (tok && m->nextra < 12) { m->xid[m->nextra++] = atoi(tok); tok = strtok(NULL, ","); }
            free(dup);
        }
        for (j = 0; j < m->nextra; j++) {
            size_t q;
            m->mx[j] = (uint16_t *)malloc(sizeof(uint16_t) * LIT_SIZE);
            for (q = 0; q < LIT_SIZE; q++) m->mx[j][q] = 2048u << 4;
        }
        m->wax = alloc_weights(256 * 16, W0);
        m->wbx = alloc_weights(256 * 16, W0);
        m->wcx = alloc_weights(8 * 16, W0);
    }
    for (k = 0; k < 10; k++)
        for (i = 0; i < len[k]; i++) t[k][i] = 2048u << 4;
}

void moc5_shifts(void *h, int shc, int sA1, int sA2, int shm)
{
    moc5_t *m = (moc5_t *)h;
    m->shc = shc;
    m->sA1 = sA1;
    m->sA2 = sA2;
    m->shm = shm;
}

/* --- the ROLZ encode loop, in C --------------------------------------------
 * encode_lz in moc5_rc.py is the definition; this mirrors it statement for
 * statement, so both produce the same bytes and tests.py checks that.  It lives
 * here because otherwise every match flag, length bit and slot index crosses
 * the ctypes boundary, and a text file makes about 130 000 such crossings.
 */

#define LZ_HASH_BITS 18
#define LZ_HASH_SIZE (1u << LZ_HASH_BITS)
#define LZ_HASH_MUL 0x9E3779B97F4A7C15ULL
#define AXIS_NONE_C 255
#define MAX_LEN_C 65535
#define LAZY_MAX 32

static inline void rc_bit_upd(moc5_t *m, uint16_t *p, int bit)
{
    rc_bit(&m->rc, *p, bit);
    if (bit) *p = (uint16_t)(*p - (*p >> 5));
    else *p = (uint16_t)(*p + ((2048 - *p) >> 5));
}

/* mirrors moc5_rc._encode_len */
static void enc_len(moc5_t *m, uint16_t *un, uint16_t *lb, int tag,
                    int length, int min_match)
{
    int v = length - min_match;
    int nb = v ? 32 - __builtin_clz((unsigned)v) : 0;
    int j, bbase;
    for (j = 0; j < nb; j++) rc_bit_upd(m, &un[tag * 17 + j], 1);
    rc_bit_upd(m, &un[tag * 17 + nb], 0);
    bbase = (tag * 17 + nb) * 16;
    for (j = nb - 1; j >= 0; j--)
        rc_bit_upd(m, &lb[bbase + (nb - 1 - j)], (v >> j) & 1);
}


/* Longest match among the candidate slots for hash h at position i.
 * mirrors the search loop in encode_lz. */
static inline void find_match(const uint8_t *resid, size_t n, size_t i,
                              const uint32_t *slots, int nslots, uint32_t h,
                              int *best, int *bestj)
{
    size_t limit = n - i;
    uint32_t base = h * (uint32_t)nslots;
    int j, b = 0, bj = 0;
    if (limit > MAX_LEN_C) limit = MAX_LEN_C;
    for (j = 0; j < nslots; j++) {
        uint32_t v = slots[base + j];
        if (v) {
            size_t c = (size_t)v - 1;
            if (c < i) {
                size_t L = 0;
                while (L < limit && resid[c + L] == resid[i + L]) L++;
                if ((int)L > b) { b = (int)L; bj = j; }
            }
        }
    }
    *best = b;
    *bestj = bj;
}

int moc5_lz_encode(void *h, const uint8_t *resid, size_t n, int nx, int ny,
                   const uint8_t *ctxs, int order, int slot_bits,
                   int min_match, int axis, int lazy)
{
    moc5_t *m = (moc5_t *)h;
    const int nslots = 1 << slot_bits;
    const int vbits = slot_bits - 1;
    const uint64_t hmask = order >= 8 ? ~0ULL : ((1ULL << (8 * order)) - 1ULL);
    uint32_t *slots, *ptr;
    uint16_t flag[8], unary[2 * 17], lbits[2 * 17 * 16], idx[32];
    uint64_t hist = 0;
    size_t i;
    int tag = 0, k;
    size_t scan = 0, ls = 0, pls = 0;
    uint32_t pind = 0, cur_ind = 0;
    int in_lead = 1;

    if (order < 1 || order > 8 || slot_bits < 1 || slot_bits > 8) return 1;
    if (n == 0) return 0;
    slots = (uint32_t *)calloc((size_t)LZ_HASH_SIZE * (size_t)nslots,
                               sizeof(uint32_t));
    ptr = (uint32_t *)calloc(LZ_HASH_SIZE, sizeof(uint32_t));
    if (!slots || !ptr) {
        free(slots);
        free(ptr);
        return 2;
    }
    for (k = 0; k < 8; k++) flag[k] = 1024;
    for (k = 0; k < 2 * 17; k++) unary[k] = 1024;
    for (k = 0; k < 2 * 17 * 16; k++) lbits[k] = 1024;
    for (k = 0; k < 32; k++) idx[k] = 1024;

    for (i = 0; i < n;) {
        int ctx = ctxs[i];
        int matched = 0, best = 0, bestj = 0;
        uint32_t h = 0;

        if (i >= (size_t)order) {
            h = (uint32_t)(((hist & hmask) * LZ_HASH_MUL) >> (64 - LZ_HASH_BITS));
            find_match(resid, n, i, slots, nslots, h, &best, &bestj);
            matched = best >= min_match;
            if (lazy && matched && best < LAZY_MAX && i + 1 >= (size_t)order) {
                /* lazy: if a longer match starts one byte later, take that one */
                uint64_t h1 = (hist << 8) | resid[i];
                uint32_t hh1 = (uint32_t)(((h1 & hmask) * LZ_HASH_MUL)
                                          >> (64 - LZ_HASH_BITS));
                int b1, j1;
                find_match(resid, n, i + 1, slots, nslots, hh1, &b1, &j1);
                if (b1 > best) matched = 0;
            }
            rc_bit_upd(m, &flag[(tag << 2) | (ctx < 3 ? ctx : 3)], matched);
        }

        if (matched) {
            size_t end = i + (size_t)best, p;
            enc_len(m, unary, lbits, tag, best, min_match);
            for (k = vbits; k >= 0; k--)
                rc_bit_upd(m, &idx[tag * slot_bits + (vbits - k)], (bestj >> k) & 1);
            for (p = i; p < end; p++) {
                if (p >= (size_t)order) {
                    uint32_t hh = (uint32_t)(((hist & hmask) * LZ_HASH_MUL)
                                             >> (64 - LZ_HASH_BITS));
                    uint32_t s = ptr[hh];
                    slots[(size_t)hh * nslots + s] = (uint32_t)(p + 1);
                    ptr[hh] = (s + 1) & (uint32_t)(nslots - 1);
                }
                hist = (hist << 8) | resid[p];
            }
            i = end;
            tag = 1;
        } else {
            int mp = 256, grad = 256, has2d = 0;
            uint32_t cx2 = 0;
            if (i >= (size_t)order) {
                uint32_t q = ptr[h];
                long long c = (long long)slots[(size_t)h * nslots +
                                ((q + (uint32_t)nslots - 1) & (uint32_t)(nslots - 1))] - 1;
                if (c >= 0 && (size_t)c < i) mp = resid[c];
            }
            if (axis != AXIS_NONE_C && nx > 1 && i > (size_t)nx) {
                uint32_t a = resid[i - 1], b = resid[i - (size_t)nx];
                uint32_t c2 = resid[i - (size_t)nx - 1], d = resid[i - (size_t)nx + 1];
                int g = (int)a + (int)b - (int)c2;
                cx2 = (uint32_t)(((a << 24) | (b << 16) | (c2 << 8) | d) * 0x9E3779B1u);
                has2d = 1;
                grad = g < 0 ? 0 : (g > 255 ? 255 : g);
            }
            if (m->wax) {
                for (; scan < i; scan++) {
                    uint8_t ch = resid[scan];
                    if (ch == 10) { pls = ls; ls = scan + 1; pind = cur_ind; cur_ind = 0; in_lead = 1; }
                    else if (ch == 32 && in_lead) cur_ind++;
                    else in_lead = 0;
                }
                m->xa = i ? resid[i - 1] : 0; m->xb = (nx > 0 && i >= (size_t)nx) ? resid[i - nx] : 0;
                m->xc = (nx > 0 && i > (size_t)nx) ? resid[i - nx - 1] : 0;
                m->xd = (nx > 0 && i >= (size_t)nx) ? resid[i - nx + 1] : 0;
                /* line context for text */
                m->col = (uint32_t)(i - ls);
                m->above = (pls + m->col < ls) ? resid[pls + m->col] : 0;
                m->indent = pind;
            }
            moc5_lit3(m, hist, mp, cx2, has2d, grad, resid[i]);
            if (i >= (size_t)order) {
                uint32_t s = ptr[h];
                slots[(size_t)h * nslots + s] = (uint32_t)(i + 1);
                ptr[h] = (s + 1) & (uint32_t)(nslots - 1);
            }
            hist = (hist << 8) | resid[i];
            i++;
            tag = 0;
        }
    }
    free(slots);
    free(ptr);
    return 0;
}

static inline int mag_c(int b) { return b < 128 ? b : 256 - b; }

/* mirrors moc5_rc.context_of, on the bytes decoded so far */
static inline int ctx_c(const uint8_t *r, size_t i, int nx, int ny)
{
    int lm = (i % (size_t)nx) ? mag_c(r[i - 1]) : 0;
    int um = ((i / (size_t)nx) % (size_t)ny) ? mag_c(r[i - (size_t)nx]) : 0;
    int s = lm + um;
    return s < 15 ? s : 15;                 /* NCTX - 1 */
}

static inline int rc_bit_dec_upd(moc5_t *m, uint16_t *p)
{
    int bit = rc_bit_dec(&m->rc, *p);
    if (bit) *p = (uint16_t)(*p - (*p >> 5));
    else *p = (uint16_t)(*p + ((2048 - *p) >> 5));
    return bit;
}

/* context_of for every position of a residual (moc5_rc._contexts). */
int moc5_contexts(const uint8_t *r, uint8_t *out, size_t n, int nx, int ny)
{
    size_t i;
    if (nx < 1 || ny < 1) return -1;
    for (i = 0; i < n; i++) out[i] = (uint8_t)ctx_c(r, i, nx, ny);
    return 0;
}

/* mirrors moc5_rc.decode_lz for literal model 3 (and 4).  Returns 0, 1 for
 * parameters it will not run, 2 for out of memory, 3 for a corrupt match. */
int moc5_lz_decode(void *h, uint8_t *out, size_t n, int nx, int ny,
                   int order, int slot_bits, int min_match, int axis)
{
    moc5_t *m = (moc5_t *)h;
    const int nslots = 1 << slot_bits;
    const uint64_t hmask = order >= 8 ? ~0ULL : ((1ULL << (8 * order)) - 1ULL);
    uint32_t *slots, *ptr;
    uint16_t flag[8], unary[2 * 17], lbits[2 * 17 * 16], idx[32];
    uint64_t hist = 0;
    size_t i = 0;
    int tag = 0, k, rc = 0;

    if (order < 1 || order > 8 || slot_bits < 1 || slot_bits > 8 || nx < 1 || ny < 1)
        return 1;
    if (n == 0) return 0;
    slots = (uint32_t *)calloc((size_t)LZ_HASH_SIZE * (size_t)nslots, sizeof(uint32_t));
    ptr = (uint32_t *)calloc(LZ_HASH_SIZE, sizeof(uint32_t));
    if (!slots || !ptr) { free(slots); free(ptr); return 2; }
    for (k = 0; k < 8; k++) flag[k] = 1024;
    for (k = 0; k < 2 * 17; k++) unary[k] = 1024;
    for (k = 0; k < 2 * 17 * 16; k++) lbits[k] = 1024;
    for (k = 0; k < 32; k++) idx[k] = 1024;

    while (i < n) {
        int matched = 0;
        uint32_t h1 = 0;
        if (i >= (size_t)order) {
            int ctx = ctx_c(out, i, nx, ny);
            h1 = (uint32_t)(((hist & hmask) * LZ_HASH_MUL) >> (64 - LZ_HASH_BITS));
            matched = rc_bit_dec_upd(m, &flag[(tag << 2) | (ctx < 3 ? ctx : 3)]);
        }
        if (matched) {
            int nb = 0, j = 0, v = 0, bbase;
            size_t len, end, p;
            long long c;
            while (nb < 17 && rc_bit_dec_upd(m, &unary[tag * 17 + nb])) nb++;
            bbase = (tag * 17 + nb) * 16;
            for (k = 0; k < nb; k++) v = (v << 1) | rc_bit_dec_upd(m, &lbits[bbase + k]);
            len = (size_t)v + (size_t)min_match;
            for (k = 0; k < slot_bits; k++)
                j = (j << 1) | rc_bit_dec_upd(m, &idx[tag * slot_bits + k]);
            c = (long long)slots[(size_t)h1 * nslots + j] - 1;
            if (c < 0 || (size_t)c >= i) { rc = 3; break; }
            end = i + len;
            if (end > n) end = n;
            for (p = i; p < end; p++) {
                out[p] = out[(size_t)c + (p - i)];
                if (p >= (size_t)order) {
                    uint32_t hh = (uint32_t)(((hist & hmask) * LZ_HASH_MUL) >> (64 - LZ_HASH_BITS));
                    uint32_t s = ptr[hh];
                    slots[(size_t)hh * nslots + s] = (uint32_t)(p + 1);
                    ptr[hh] = (s + 1) & (uint32_t)(nslots - 1);
                }
                hist = (hist << 8) | out[p];
            }
            i = end;
            tag = 1;
        } else {
            int mp = 256, grad = 256, has2d = 0;
            uint32_t cx2 = 0;
            if (i >= (size_t)order) {
                uint32_t q = ptr[h1];
                long long c = (long long)slots[(size_t)h1 * nslots +
                                ((q + (uint32_t)nslots - 1) & (uint32_t)(nslots - 1))] - 1;
                if (c >= 0 && (size_t)c < i) mp = out[c];
            }
            if (axis != AXIS_NONE_C && nx > 1 && i > (size_t)nx) {
                uint32_t a = out[i - 1], b = out[i - (size_t)nx];
                uint32_t c2 = out[i - (size_t)nx - 1], d = out[i - (size_t)nx + 1];
                int g = (int)a + (int)b - (int)c2;
                cx2 = (uint32_t)(((a << 24) | (b << 16) | (c2 << 8) | d) * 0x9E3779B1u);
                has2d = 1;
                grad = g < 0 ? 0 : (g > 255 ? 255 : g);
            }
            out[i] = (uint8_t)moc5_lit3(m, hist, mp, cx2, has2d, grad, 0);
            if (i >= (size_t)order) {
                uint32_t s = ptr[h1];
                slots[(size_t)h1 * nslots + s] = (uint32_t)(i + 1);
                ptr[h1] = (s + 1) & (uint32_t)(nslots - 1);
            }
            hist = (hist << 8) | out[i];
            i++;
            tag = 0;
        }
    }
    free(slots);
    free(ptr);
    return rc;
}

/* ------------------------------------------------------------------------
 * Predictor stage (moc5_volume.py): the same arithmetic as the Python loops,
 * for speed.  Every function returns 0, or -1 on an argument it will not run
 * (the caller then uses the Python path, which raises the same errors).
 * ------------------------------------------------------------------------ */
#define BLOCK 1024
#define ADAPT_RAW 3

static inline int med_pred(int a, int b, int c, int has_a, int has_b, int has_c)
{
    int hi, lo;
    if (!has_a && !has_b) return 0;
    if (!has_b) return a;
    if (!has_a) return b;
    if (!has_c) return (a + b) >> 1;
    hi = a > b ? a : b;
    lo = a > b ? b : a;
    if (c >= hi) return lo;
    if (c <= lo) return hi;
    return a + b - c;
}

/* axes 0-3 of delta_encode / delta_decode.  dec = 0 encodes, 1 decodes. */
int moc5_delta(const uint8_t *in, uint8_t *out, int64_t n, int axis,
               int64_t nx, int64_t ny, int dec)
{
    int64_t i, xy = nx * ny;
    if (nx < 1 || ny < 1 || axis < 0 || axis > 3) return -1;
    if ((axis == 1 && nx >= n) || (axis == 2 && xy >= n)) {
        memcpy(out, in, (size_t)n);
        return 0;
    }
    for (i = 0; i < n; i++) {
        int have = 0, pred = 0;
        if (axis == 0) {
            have = (i % nx) != 0;
            pred = have ? (dec ? out[i - 1] : in[i - 1]) : 0;
        } else if (axis == 1) {
            have = ((i / nx) % ny) != 0;
            pred = have ? (dec ? out[i - nx] : in[i - nx]) : 0;
        } else if (axis == 2) {
            have = i >= xy;
            pred = have ? (dec ? out[i - xy] : in[i - xy]) : 0;
        } else {
            const uint8_t *src = dec ? out : in;
            int64_t x = i % nx, y = (i / nx) % ny, z = i / xy;
            int total = 0, count = 0;
            if (x) { total += src[i - 1];  count++; }
            if (y) { total += src[i - nx]; count++; }
            if (z) { total += src[i - xy]; count++; }
            have = 1;
            pred = count ? total / count : 0;
        }
        out[i] = have ? (uint8_t)(dec ? in[i] + pred : in[i] - pred) : in[i];
    }
    return 0;
}

int moc5_med(const uint8_t *in, uint8_t *out, int64_t n, int64_t nx, int64_t ny, int dec)
{
    int64_t i;
    const uint8_t *src = dec ? out : in;
    if (nx < 1 || ny < 1) return -1;
    for (i = 0; i < n; i++) {
        int64_t x = i % nx, y = (i / nx) % ny;
        int p = med_pred(x ? src[i - 1] : 0, y ? src[i - nx] : 0,
                         (x && y) ? src[i - nx - 1] : 0, x != 0, y != 0, x && y);
        out[i] = (uint8_t)(dec ? in[i] + p : in[i] - p);
    }
    return 0;
}

static inline int block_pred(const uint8_t *buf, int64_t i, int axis, int64_t nx, int64_t ny)
{
    if (axis == ADAPT_RAW) return 0;
    if (axis == 0) return (i % nx) ? buf[i - 1] : 0;
    if (axis == 1) return ((i / nx) % ny) ? buf[i - nx] : 0;
    return i >= nx * ny ? buf[i - nx * ny] : 0;
}

/* adaptive_encode: choices has ceil(n / BLOCK) bytes, resid has n. */
int moc5_adaptive_enc(const uint8_t *in, uint8_t *choices, uint8_t *resid,
                      int64_t n, int64_t nx, int64_t ny)
{
    int64_t b, i, nblocks = (n + BLOCK - 1) / BLOCK;
    static const int order[4] = {0, 1, 2, ADAPT_RAW};
    if (nx < 1 || ny < 1) return -1;
    for (b = 0; b < nblocks; b++) {
        int64_t start = b * BLOCK, end = start + BLOCK < n ? start + BLOCK : n;
        int64_t best_cost = -1;
        int best_axis = ADAPT_RAW, k;
        for (k = 0; k < 4; k++) {
            int64_t cost = 0;
            for (i = start; i < end; i++) {
                int d = (in[i] - block_pred(in, i, order[k], nx, ny)) & 255;
                cost += d < 128 ? d : 256 - d;
            }
            if (best_cost < 0 || cost < best_cost) { best_cost = cost; best_axis = order[k]; }
        }
        choices[b] = (uint8_t)best_axis;
        for (i = start; i < end; i++)
            resid[i] = (uint8_t)(in[i] - block_pred(in, i, best_axis, nx, ny));
    }
    return 0;
}

int moc5_adaptive_dec(const uint8_t *resid, const uint8_t *choices, uint8_t *out,
                      int64_t n, int64_t nx, int64_t ny, int64_t nchoices)
{
    int64_t b, i;
    if (nx < 1 || ny < 1) return -1;
    for (b = 0; b < nchoices; b++) {
        int64_t start = b * BLOCK, end = start + BLOCK < n ? start + BLOCK : n;
        for (i = start; i < end; i++)
            out[i] = (uint8_t)(resid[i] + block_pred(out, i, choices[b], nx, ny));
    }
    return 0;
}
