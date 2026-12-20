/* Storage method 3: raw deflate (RFC 1951; no zlib or gzip wrapper), the
 * table-driven default decoder (the bit-at-a-time dec_deflate.c is the
 * alternative). Same method id, same contract, faster at some cost in size; at
 * most one of the two is in a stub (this is the one the packer links for a
 * method 3 row; dec_deflate.c is an alt_decoder, linked only for
 * --stub-add dec_deflate).
 *
 * An original implementation written from the RFC. What differs from
 * dec_deflate:
 *
 *  - The bit buffer holds up to 32 bits and is refilled a byte at a time, so
 *    a symbol is one peek, one table lookup and one shift.
 *  - Each Huffman code has a direct lookup table indexed by the next 9 bits
 *    (literal/length) or 6 bits (distance; 6 bits for the 5-bit fixed code
 *    too). An entry is the symbol and its code length; a zero entry means
 *    "no code of at most that many bits starts here". That is the only miss:
 *    either a code longer than the table (rare by construction: it is a
 *    code for a symbol that is seldom used) or no code at all (an incomplete
 *    code). Both go to a bit-at-a-time canonical walk over the per-length
 *    counts, which finds the long code's symbol by scanning the code lengths
 *    for the k-th symbol of that length (so there are no sorted symbol lists
 *    and no subtables) or reports that there is no such code.
 *  - Everything else is as in dec_deflate: no window buffer (the output
 *    already written is the window; a match before the row's start or past
 *    its end is an error), computed length/distance bases, byte-at-a-time
 *    match copy (keeps every access to an SDRAM destination a byte access),
 *    the fixed code built at run time, never reading past src + src_size or
 *    writing past lma + size, and the same acceptance: the final block must
 *    end exactly at the last source byte and the output be exactly the row.
 */
#define DP_COMP_NAME "dec_deflate_tab"
#include "daisypack_comp.h"

/* Work area, as u16 words (the packer places it word aligned, at the bottom
 * of the stub's scratch):
 *   literal/length table  512 entries   words    0 .. 511
 *   its code counts        16           words  512 .. 527
 *   distance table         64 entries   words  528 .. 591
 *   its code counts        16           words  592 .. 607
 *   code lengths          320 bytes     bytes 1216 .. 1535
 * The code-length code of a dynamic block (19 symbols, at most 7 bits) is
 * built in the literal/length table's space: it is finished with before that
 * table is needed. */
#define LBITS 9
#define DBITS 6
#define CBITS 7
#define W_LT 0
#define W_LC (1 << LBITS)
#define W_DT (W_LC + 16)
#define W_DC (W_DT + (1 << DBITS))
#define W_LS (W_DC + 16)
#define W_DS (W_LS + 288)
#define W_LEN_BYTES (2 * (W_DS + 32))
#define W_BYTES (W_LEN_BYTES + 288 + 32)

DP_COMP("version=1\n"
        "stack=288\n"
        "work=2176\n"
        "leaves=nothing\n"
        "desc=table-driven decoder for method 3 (deflate, RFC 1951); "
        "the default (dec_deflate is the smaller, slower alternative)\n");

_Static_assert(W_BYTES == 2176,"work area size");

struct inf {
    const u8 *s, *se;       /* source, and its end */
    u8 *d, *d0, *de;        /* destination, its start (the window's far edge), its end */
    u32 buf, cnt;           /* bit buffer (LSB first), and how many bits it has */
    u32 err;                /* set when the source ran out */
};

/* A decoding table, as built: the lookup table (1 << bits entries of
 * symbol << 4 | length, or 0), the count of codes of each length (the walk's
 * data), and the n code lengths (the walk's symbol list). */
struct tr {
    const u16 *tab, *cnt, *sl;
    u32 bits;
};

/* Top up the bit buffer to more than 24 bits, as far as the source goes.
 * Inlined: it runs once per symbol. */
static inline __attribute__((always_inline)) void refill(struct inf *z)
{
    while (z->cnt <= 24 && z->s < z->se) {
        z->buf |= (u32)*z->s++ << z->cnt;
        z->cnt += 8;
    }
}

/* Read n (0..16) bits, least significant first. Bytes taken into the buffer
 * but not used are given back before a stored block (see inflate). */
static u32 bits(struct inf *z, u32 n)
{
    u32 v;

    refill(z);
    if (n > z->cnt) {
        z->err = 1;
        return 0;
    }
    v = z->buf & ((1u << n) - 1u);
    z->buf >>= n;
    z->cnt -= n;
    return v;
}

/* Build the decoding table t for n code lengths (each 0..15) len[], with the
 * lookup table tab of 1 << nb entries and 16 counts cnt. Returns nonzero if
 * the lengths over-subscribe the code space. An incomplete code is allowed
 * (RFC 1951 allows a lone distance code of length 1); a bit string with no
 * symbol fails when decoded. */
static u32 build(struct tr *t, u16 *tab, u16 *cnt, u16 *sl, u32 nb,
                 const u8 *len, u32 n)
{
    u16 next[16], off[16];
    u32 i, l, code = 0, pos = 0;
    int left = 1;

    for (l = 0; l < 16; l++) {
        cnt[l] = 0;
    }
    for (i = 0; i < n; i++) {
        cnt[len[i]]++;
    }
    cnt[0] = 0;
    for (l = 1; l < 16; l++) {
        left = left * 2 - cnt[l];
        if (left < 0) {
            return 1;
        }
        code = (code + cnt[l - 1]) * 2;         /* first code of length l */
        next[l] = (u16)code;
        off[l] = (u16)pos;                      /* where length l's symbols start in sl */
        if (l > nb) {
            pos += cnt[l];
        }
    }
    for (i = 0; i < (1u << nb); i++) {
        tab[i] = 0;
    }
    for (i = 0; i < n; i++) {
        l = len[i];
        if (l && l <= nb) {
            u32 c = next[l]++, r = 0, k;

            /* a code is sent most significant bit first, the buffer is read
             * from the least significant end: the table is indexed by the
             * reversed code, and every index that starts with it holds it */
            for (k = 0; k < l; k++) {
                r |= (c >> k & 1u) << (l - 1 - k);
            }
            for (; r < (1u << nb); r += 1u << l) {
                tab[r] = (u16)(i << 4 | l);
            }
        } else if (l) {
            sl[off[l]++] = (u16)i;              /* a long code: the walk's list */
        }
    }
    t->tab = tab;
    t->cnt = cnt;
    t->sl = sl;
    t->bits = nb;
    return 0;
}

/* Decode a symbol the table has no entry for: read bits until the code so far
 * is one of the codes of its length (`first` is the first code of the length
 * being tried). Only lengths past the table's width can match (a code no
 * longer than the width would have had an entry); the symbol is then the
 * (code - first)-th of that length in sl, which holds the long codes'
 * symbols by length, then value (`idx` is where this length's start).
 * Returns -1 if there is no such code (or the source ran out). */
static int walk(struct inf *z, const struct tr *t)
{
    u32 code = 0, first = 0, idx = 0, l;

    for (l = 1; l < 16; l++) {
        u32 n = t->cnt[l];

        code = code * 2 + (z->buf >> (l - 1) & 1u);
        if (l > t->bits) {
            if (code - first < n) {
                if (l > z->cnt) {
                    z->err = 1;
                    return -1;
                }
                z->buf >>= l;
                z->cnt -= l;
                return (int)t->sl[idx + code - first];
            }
            idx += n;
        }
        first = (first + n) * 2;
    }
    return -1;
}

/* Decode one symbol, or return -1 */
static inline __attribute__((always_inline)) int sym(struct inf *z, const struct tr *t)
{
    u32 e;

    refill(z);
    e = t->tab[z->buf & ((1u << t->bits) - 1u)];
    if (e) {
        u32 l = e & 15;

        if (l > z->cnt) {               /* the code is in the zero padding */
            z->err = 1;
            return -1;
        }
        z->buf >>= l;
        z->cnt -= l;
        return (int)(e >> 4);
    }
    return walk(z, t);
}

/* The base value and extra-bit count of length code c (0..27: symbols 257 ..
 * 284; g = 2) or distance code c (0..29; g = 1). Codes come in groups of
 * 1 << g with the same extra bits, which grow by one per group after the first
 * two; within a group the base steps by one mantissa unit. `off` is what the
 * smallest base is: 3 for lengths, 1 for distances. */
static u32 span(u32 c, u32 g, u32 off, u32 *extra)
{
    u32 grp = c >> g, e = grp ? grp - 1 : 0;
    u32 mant = (grp ? 1u << g : 0) + (c & ((1u << g) - 1u));

    *extra = e;
    return (mant << e) + off;
}

/* One block's symbols, with the literal/length table lt and distance table
 * dt. Returns nonzero on any error. */
static u32 codes(struct inf *z, const struct tr *lt, const struct tr *dt)
{
    for (;;) {
        int s;
        u32 n, e, dist;

        s = sym(z, lt);
        if (s < 0) {
            return 1;
        }
        if (s < 256) {
            if (z->d >= z->de) {
                return 1;
            }
            *z->d++ = (u8)s;
            continue;
        }
        if (s == 256) {
            return 0;
        }
        s -= 257;
        if (s > 28) {                   /* 286 and 287 are never valid */
            return 1;
        }
        if (s == 28) {
            n = 258;                    /* the one length with a shorter code than its group */
        } else {
            n = span((u32)s, 2, 3, &e);
            n += bits(z, e);
        }
        s = sym(z, dt);
        if (s < 0 || s > 29) {
            return 1;
        }
        dist = span((u32)s, 1, 1, &e);
        dist += bits(z, e);
        if (z->err || dist > (u32)(z->d - z->d0) || n > (u32)(z->de - z->d)) {
            return 1;
        }
        {
            const u8 *m = z->d - dist;
            while (n--) {
                *z->d++ = *m++;
            }
        }
    }
}

/* The code-length alphabet's order of appearance in a dynamic header */
static const u8 cl_order[19] = {16, 17, 18, 0, 8, 7, 9, 6, 10, 5,
                                11, 4,  12, 3, 13, 2, 14, 1, 15};

/* A dynamic block's header: reads the two code-length sets into len[] and
 * builds both tables. Returns nonzero on error. */
static u32 dynamic(struct inf *z, u16 *w, u8 *len, struct tr *lt, struct tr *dt)
{
    u32 nlit = bits(z, 5) + 257, ndist = bits(z, 5) + 1, ncl = bits(z, 4) + 4;
    u32 i, total = nlit + ndist;
    struct tr c;

    if (nlit > 286 || ndist > 30) {
        return 1;
    }
    for (i = 0; i < 19; i++) {
        len[i] = 0;
    }
    for (i = 0; i < ncl; i++) {
        len[cl_order[i]] = (u8)bits(z, 3);
    }
    /* The code-length code (at most 7 bits, so it never needs the walk) goes
     * into the literal/length table's space. The lengths it decodes are
     * written over len[0..], which is fine: the 19 just used are no longer
     * needed once the table is built. */
    if (z->err || build(&c, w + W_LT, w + W_LC, w + W_LS, CBITS, len, 19)) {
        return 1;
    }
    for (i = 0; i < total;) {
        int s = sym(z, &c);
        u32 rep, v;

        if (s < 0) {
            return 1;
        }
        if (s < 16) {
            len[i++] = (u8)s;
            continue;
        }
        if (s == 16) {
            if (i == 0) {
                return 1;
            }
            v = len[i - 1];
            rep = 3 + bits(z, 2);
        } else if (s == 17) {
            v = 0;
            rep = 3 + bits(z, 3);
        } else {
            v = 0;
            rep = 11 + bits(z, 7);
        }
        if (z->err || rep > total - i) {
            return 1;
        }
        while (rep--) {
            len[i++] = (u8)v;
        }
    }
    return build(lt, w + W_LT, w + W_LC, w + W_LS, LBITS, len, nlit) ||
           build(dt, w + W_DT, w + W_DC, w + W_DS, DBITS, len + nlit, ndist);
}

static u32 inflate(struct inf *z, u8 *work)
{
    u16 *w = (u16 *)work;
    u8 *len = work + W_LEN_BYTES;
    struct tr lt, dt;
    u32 last;

    do {
        u32 type;

        last = bits(z, 1);
        type = bits(z, 2);
        if (type == 0) {
            u32 n, nn;

            /* drop to a byte boundary, read LEN and NLEN, then give back the
             * whole bytes the buffer had taken ahead of them */
            z->buf >>= z->cnt & 7;
            z->cnt &= ~7u;
            n = bits(z, 16);
            nn = bits(z, 16);
            z->s -= z->cnt >> 3;
            z->buf = z->cnt = 0;
            if (z->err || n != (~nn & 0xFFFFu) || n > (u32)(z->se - z->s) ||
                n > (u32)(z->de - z->d)) {
                return 1;
            }
            while (n--) {
                *z->d++ = *z->s++;
            }
        } else if (type == 1) {
            u32 i;

            /* the fixed code: literal/length 0..287 and distance 0..31 */
            for (i = 0; i < 320; i++) {
                len[i] = i < 144 ? 8 : i < 256 ? 9 : i < 280 ? 7 : i < 288 ? 8 : 5;
            }
            if (build(&lt, w + W_LT, w + W_LC, w + W_LS, LBITS, len, 288) ||
                build(&dt, w + W_DT, w + W_DC, w + W_DS, DBITS, len + 288, 32) ||
                codes(z, &lt, &dt)) {
                return 1;
            }
        } else if (type == 2) {
            if (dynamic(z, w, len, &lt, &dt) || codes(z, &lt, &dt)) {
                return 1;
            }
        } else {
            return 1;
        }
    } while (!last);
    /* ends exactly at the last source byte: nothing but padding bits left */
    return z->err || z->s != z->se || z->cnt >= 8 || z->d != z->de;
}

static u32 decode_deflate(const struct dp_row *r, u8 *work)
{
    struct inf z;

    z.s = (const u8 *)r->src;
    z.se = z.s + r->src_size;
    z.d = z.d0 = (u8 *)r->lma;
    z.de = z.d + r->size;
    z.buf = z.cnt = z.err = 0;
    return inflate(&z, work) ? DP_FAIL_DECODE : 0;
}

DP_DECODER(03, DP_METHOD_DEFLATE, decode_deflate);
