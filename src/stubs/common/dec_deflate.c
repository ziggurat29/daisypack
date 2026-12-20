/* Storage method 3: raw deflate (RFC 1951; no zlib or gzip wrapper), the
 * small bit-at-a-time alternative to the table-driven default dec_deflate_tab.c.
 * This is an alt_decoder: the packer links it only when asked,
 * --stub-add dec_deflate.
 *
 * An original implementation written from the RFC, sharing no code with any
 * other inflate. It is built for size, not speed:
 *
 *  - It decodes straight into the row's destination. Everything already
 *    written is the 32 KiB window, so there is no window buffer; a match
 *    that reaches back past the start of the row is an error (as is one
 *    that would run past its end).
 *  - Huffman codes are decoded one bit at a time from a per-length count
 *    and the symbols sorted by code, with no lookup tables. The fixed code
 *    is built at run time with the same builder as a dynamic one, from a
 *    length array filled by a loop, so there are no constant tables for it.
 *  - The length and distance base values are computed (each is a 2-bit or
 *    1-bit mantissa shifted by the extra-bit count), not tabulated.
 *  - Matches are copied a byte at a time, which both gives the overlapping
 *    (distance < length) semantics and keeps every access to a destination in
 *    SDRAM (Device memory, MPU off) a byte access.
 *
 * Safe on a corrupt stream: it never reads past src + src_size or writes past
 * lma + size, whatever the bits say. Garbage output is possible (the row CRC
 * is what catches it) but an out-of-bounds access is not. It accepts what the
 * packer's reference decoder accepts: the final block must end exactly at the
 * last source byte and the output must be exactly the row size.
 */
#define DP_COMP_NAME "dec_deflate"
#include "daisypack_comp.h"

/* Work area, as u16 words (the packer places it word aligned, at the bottom
 * of the stub's scratch):
 *   literal/length tree  16 counts + 288 symbols   words   0 .. 303
 *   distance tree        16 counts + 32 symbols    words 304 .. 351
 *   code lengths         320 bytes                 bytes 704 .. 1023
 * The code-length code of a dynamic block (19 symbols) is built in the
 * distance tree's space: it is finished with before that tree is needed. */
#define W_LIT 0
#define W_DIST (16 + 288)
#define W_LEN_BYTES (2 * (W_DIST + 16 + 32))
#define W_BYTES (W_LEN_BYTES + 288 + 32)

DP_COMP("version=1\n"
        /* -fstack-usage: decode_deflate 96 (dynamic and inflate inlined) +
         * codes 24 + decode 40 + bits 8 */
        "stack=168\n"
        "work=1024\n"
        "leaves=nothing\n"
        "alt_decoder=1\n"
        "desc=bit-at-a-time decoder for method 3 (deflate, RFC 1951); "
        "an alternative to dec_deflate_tab\n");

_Static_assert(W_BYTES == 1024, "work area size");

struct inf {
    const u8 *s, *se;       /* source, and its end */
    u8 *d, *d0, *de;        /* destination, its start (the window's far edge), its end */
    u32 buf, cnt;           /* bit buffer (LSB first), and how many bits it has */
    u32 err;                /* set when the source ran out */
};

/* Read n (0..16) bits, least significant first. Only as many bytes are loaded
 * as are needed, so fewer than 8 bits are ever left over: that is what lets a
 * stored block drop to a byte boundary by clearing the buffer. */
static u32 bits(struct inf *z, u32 n)
{
    u32 v;

    while (z->cnt < n) {
        if (z->s >= z->se) {
            z->err = 1;
            return 0;
        }
        z->buf |= (u32)*z->s++ << z->cnt;
        z->cnt += 8;
    }
    v = z->buf & ((1u << n) - 1u);
    z->buf >>= n;
    z->cnt -= n;
    return v;
}

/* Build a decoding tree t (t[0..15] = how many codes have each length, t[16..]
 * the symbols in code order: shorter codes first, then by symbol value, which
 * is the canonical order) from n code lengths, each 0..15. Returns nonzero if
 * the lengths over-subscribe the code space. An incomplete code is allowed
 * (RFC 1951 allows a lone distance code of length 1); a bit string with no
 * symbol fails when decoded. */
static u32 build(u16 *t, const u8 *len, u32 n)
{
    u32 i, l, k = 16;
    int left = 1;

    for (l = 0; l < 16; l++) {
        t[l] = 0;
    }
    for (i = 0; i < n; i++) {
        t[len[i]]++;
    }
    for (l = 1; l < 16; l++) {
        left = left * 2 - t[l];
        if (left < 0) {
            return 1;
        }
        /* a scan per length is slow but needs no offsets table */
        for (i = 0; i < n; i++) {
            if (len[i] == l) {
                t[k++] = (u16)i;
            }
        }
    }
    return 0;
}

/* Decode one symbol: read bits until the code so far is one of the codes of
 * its length. `first` is the first code of the length being tried, `idx` the
 * position of its first symbol in the list. Returns -1 if there is no such
 * code (or the source ran out). */
static int decode(struct inf *z, const u16 *t)
{
    u32 code = 0, first = 0, idx = 0, l;

    for (l = 1; l < 16; l++) {
        u32 n = t[l];

        code = code * 2 + bits(z, 1);
        if (code - first < n) {
            return z->err ? -1 : t[16 + idx + code - first];
        }
        idx += n;
        first = (first + n) * 2;
    }
    return -1;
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

/* One block's symbols, with the literal/length tree lt and distance tree dt.
 * Returns nonzero on any error. */
static u32 codes(struct inf *z, const u16 *lt, const u16 *dt)
{
    for (;;) {
        int sym;
        u32 n, e, dist;

        if (z->err) {
            return 1;
        }
        sym = decode(z, lt);
        if (sym < 0) {
            return 1;
        }
        if (sym < 256) {
            if (z->d >= z->de) {
                return 1;
            }
            *z->d++ = (u8)sym;
            continue;
        }
        if (sym == 256) {
            return 0;
        }
        sym -= 257;
        if (sym > 28) {                 /* 286 and 287 are never valid */
            return 1;
        }
        if (sym == 28) {
            n = 258;                    /* the one length with a shorter code than its group */
        } else {
            n = span((u32)sym, 2, 3, &e);
            n += bits(z, e);
        }
        sym = decode(z, dt);
        if (sym < 0 || sym > 29) {
            return 1;
        }
        dist = span((u32)sym, 1, 1, &e);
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
 * builds both trees. Returns nonzero on error. */
static u32 dynamic(struct inf *z, u16 *lt, u16 *dt, u8 *len)
{
    u32 nlit = bits(z, 5) + 257, ndist = bits(z, 5) + 1, ncl = bits(z, 4) + 4;
    u32 i, total = nlit + ndist;

    if (nlit > 286 || ndist > 30) {
        return 1;
    }
    for (i = 0; i < 19; i++) {
        len[i] = 0;
    }
    for (i = 0; i < ncl; i++) {
        len[cl_order[i]] = (u8)bits(z, 3);
    }
    /* The code-length code goes into dt's space. The lengths it decodes are
     * written over len[0..], which is fine: the 19 just used are no longer
     * needed once the tree is built. */
    if (build(dt, len, 19)) {
        return 1;
    }
    for (i = 0; i < total;) {
        int s = decode(z, dt);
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
    return build(lt, len, nlit) || build(dt, len + nlit, ndist);
}

static u32 inflate(struct inf *z, u8 *work)
{
    u16 *lt = (u16 *)work + W_LIT, *dt = (u16 *)work + W_DIST;
    u8 *len = work + W_LEN_BYTES;
    u32 last;

    do {
        u32 type;

        last = bits(z, 1);
        type = bits(z, 2);
        if (type == 0) {
            u32 n, nn;

            z->buf = 0;                 /* drop to a byte boundary */
            z->cnt = 0;
            n = bits(z, 16);
            nn = bits(z, 16);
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
            if (build(lt, len, 288) || build(dt, len + 288, 32) || codes(z, lt, dt)) {
                return 1;
            }
        } else if (type == 2) {
            if (dynamic(z, lt, dt, len) || codes(z, lt, dt)) {
                return 1;
            }
        } else {
            return 1;
        }
    } while (!last);
    return z->err || z->s != z->se || z->d != z->de;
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
