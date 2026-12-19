/* TEST ONLY: the negative control's stand-in for ds_cache_handoff. With no
 * cache maintenance at the hand-off, the failure path's clean helper must not
 * bring it back, so this provides ds_dcache_clean_all as a no-op. Used by
 * daisy-seed-no-bl-simlc-nomaint, which must fail the self-test. */
#define DP_COMP_NAME "ds_nomaint"
#include "ds_comp.h"

DP_COMP("version=1\n"
        "provides=ds_dcache_clean_all\n"
        "stack=0\n"
        "work=0\n"
        "leaves=nothing: no cache maintenance anywhere\n"
        "desc=test only: no-op ds_dcache_clean_all in place of "
        "ds_cache_handoff\n");

void ds_dcache_clean_all(void)
{
}
