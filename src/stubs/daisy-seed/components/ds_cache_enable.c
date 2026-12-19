/* Experiment: turn the L1 caches on for the load, and keep the launcher's
 * CCR (in backup SRAM, since a stub has no .bss) for the hand-off to restore.
 * ds_launcher_ccr is the alternative to ds_ccr_now's. */
#define DP_COMP_NAME "ds_cache_enable"
#include "ds_comp.h"

/* Parameters: which caches to turn on. Defaults: both. The packer sets them
 * (--stub-param); an ld-built variant that wants another value compiles a
 * private copy with -DDP_PARAM_<name>=<value> (the Makefile's PARAMS_*), a
 * default value, not a feature switch. */
#ifndef DP_PARAM_ds_cache_ic
#define DP_PARAM_ds_cache_ic 1
#endif
#ifndef DP_PARAM_ds_cache_dc
#define DP_PARAM_ds_cache_dc 1
#endif
const volatile u32 ds_cache_ic = DP_PARAM_ds_cache_ic;
const volatile u32 ds_cache_dc = DP_PARAM_ds_cache_dc;

/* stack, from -fstack-usage: cache_enable 8 + ds_caches_on 8 +
 * ds_dcache_setway 16 = 32 */
DP_COMP("version=1\n"
        "provides=ds_launcher_ccr\n"
        "stack=32\n"
        "work=0\n"
        "params=ds_cache_ic,ds_cache_dc\n"
        "leaves=I-cache and/or D-cache on during the load; the hand-off "
        "restores the launcher's state; backup SRAM word 0x38800FEC holds "
        "the launcher's CCR\n"
        "desc=enable the L1 caches for the load, remember the launcher's "
        "CCR\n");

u32 ds_launcher_ccr(void)
{
    return DS_CACHE_CCR_SAVE;
}

static u32 cache_enable(void)
{
    ds_bkp_enable();
    DS_CACHE_CCR_SAVE = DS_REG32(DS_SCB_CCR);
    ds_caches_on((int)ds_cache_ic, (int)ds_cache_dc);
    return 0;
}

DP_HOOK_ENTRY(DP_ORD_ENTRY_CACHE, cache_enable);
