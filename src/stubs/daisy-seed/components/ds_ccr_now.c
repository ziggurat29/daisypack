/* The launcher's CCR, when this stub has not touched the caches: whatever
 * SCB CCR holds now. The default provider of ds_launcher_ccr; the other is
 * ds_cache_enable, which returns the value it saved before enabling caches. */
#define DP_COMP_NAME "ds_ccr_now"
#include "ds_comp.h"

DP_COMP("version=1\n"
        "provides=ds_launcher_ccr\n"
        "default=ds_launcher_ccr\n"
        "stack=0\n" /* a leaf */
        "work=0\n"
        "leaves=nothing\n"
        "desc=ds_launcher_ccr: read SCB CCR now (caches unchanged)\n");

u32 ds_launcher_ccr(void)
{
    return DS_REG32(DS_SCB_CCR);
}
