/* Storage method 4: no payload; fill the destination with zeros. */
#define DP_COMP_NAME "dec_zero"
#include "daisypack_comp.h"

DP_COMP("version=1\n"
        "stack=16\n" /* -fstack-usage: decode_zero 8 + dp_fill 8 */
        "work=0\n"
        "leaves=nothing\n"
        "desc=decoder for method 4 (zero-fill)\n");

static u32 decode_zero(const struct dp_row *r, u8 *work)
{
    (void)work;
    dp_fill(r->lma, 0, r->size, 1);
    return 0;
}

DP_DECODER(04, DP_METHOD_ZERO, decode_zero);
