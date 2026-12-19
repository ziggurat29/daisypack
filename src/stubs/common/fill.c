/* Copy or zero-fill, shared by the stored and zero decoders. */
#define DP_COMP_NAME "fill"
#include "daisypack_comp.h"

DP_COMP("version=1\n"
        "stack=8\n" /* -fstack-usage: dp_fill 8, a leaf */
        "work=0\n"
        "leaves=nothing\n"
        "desc=copy or zero-fill helper, whole words when aligned\n");

void dp_fill(u32 dst, u32 src, u32 n, int zero)
{
    u8 *d = (u8 *)dst;
    const u8 *s = (const u8 *)src;

    if (((dst | src | n) & 3u) == 0) {
        u32 *dw = (u32 *)d;
        const u32 *sw = (const u32 *)s;
        for (n >>= 2; n; n--) {
            *dw++ = zero ? 0u : *sw++;
        }
        return;
    }
    while (n--) {
        *d++ = zero ? 0u : *s++;
    }
}
