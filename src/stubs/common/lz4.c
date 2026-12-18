/* LZ4 block decoder (no frame, no size prefix). Bounds-safe against both
 * the source and the destination; accepts exactly what the packer's
 * reference decoder accepts: the block must end with a literals-only
 * sequence, and must decode to exactly dst_size bytes. */
#include "daisypack_stub.h"

static u32 lenext(const u8 **sp, const u8 *se, u32 n, int *bad)
{
    const u8 *s = *sp;
    u32 b;

    do {
        if (s >= se) {
            *bad = 1;
            return 0;
        }
        b = *s++;
        n += b;
    } while (b == 255);
    *sp = s;
    return n;
}

int dp_lz4(const u8 *s, u32 src_size, u8 *d, u32 dst_size)
{
    const u8 *se = s + src_size;
    const u8 *d0 = d;
    u8 *de = d + dst_size;
    int bad = 0;

    for (;;) {
        u32 t, n, off;

        if (s >= se) {
            return -1;
        }
        t = *s++;
        n = t >> 4;
        if (n == 15) {
            n = lenext(&s, se, n, &bad);
        }
        if (bad || n > (u32)(se - s) || n > (u32)(de - d)) {
            return -1;
        }
        while (n--) {
            *d++ = *s++;
        }
        if (s == se) {
            break;
        }
        if (se - s < 2) {
            return -1;
        }
        off = s[0] | (u32)s[1] << 8;
        s += 2;
        n = t & 15;
        if (n == 15) {
            n = lenext(&s, se, n, &bad);
        }
        n += 4;
        if (bad || off == 0 || off > (u32)(d - d0) || n > (u32)(de - d)) {
            return -1;
        }
        {
            const u8 *m = d - off;
            while (n--) {
                *d++ = *m++;
            }
        }
    }
    return d == de ? 0 : -1;
}
