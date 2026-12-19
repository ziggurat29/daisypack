/* Storage method 1: the bytes are stored as they are; copy them. */
#define DP_COMP_NAME "dec_stored"
#include "daisypack_comp.h"

DP_COMP("version=1\n"
        "stack=16\n" /* -fstack-usage: decode_stored 8 + dp_fill 8 */
        "work=0\n"
        "leaves=nothing\n"
        "desc=decoder for method 1 (stored)\n");

static u32 decode_stored(const struct dp_row *r, u8 *work)
{
    (void)work;
    if (r->src_size != r->size) {
        return DP_FAIL_DECODE;
    }
    dp_fill(r->lma, r->src, r->size, 0);
    return 0;
}

DP_DECODER(01, DP_METHOD_STORED, decode_stored);
