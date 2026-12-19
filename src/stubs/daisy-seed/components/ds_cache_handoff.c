/* Cache maintenance at the hand-off, and a clean helper for the failure path.
 *
 * The loaded bytes may sit dirty in the write-back D-cache (if anyone turned
 * it on), while the app's instruction fetches, its DMA, and a CMSIS
 * SCB_EnableDCache (which invalidates) all see memory. So: clean and
 * invalidate the D-cache if it is on, invalidate the I-cache, and leave CCR
 * with the cache enables in `ccr` (the launcher's, from ds_launcher_ccr).
 * Disabling the D-cache comes before the clean, as in CMSIS, so nothing new is
 * allocated after it. The stub's stack is in DTCM, which the L1 caches do not
 * cover.
 *
 * It is the last hand-off hook (DP_ORD_HANDOFF_CACHE), so the boot_info and
 * diagnostic writes to backup SRAM (cacheable under the default memory map)
 * made by the other hand-off hooks are cleaned out too. */
#define DP_COMP_NAME "ds_cache_handoff"
#include "ds_comp.h"

/* stack, from -fstack-usage: caches_handoff 16 + ds_dcache_setway 16 = 32
 * (ds_launcher_ccr is a leaf, 0); ds_dcache_clean_all is shallower. */
DP_COMP("version=1\n"
        "role=cache-maintenance\n"
        "provides=ds_dcache_clean_all\n"
        "default=ds_dcache_clean_all\n"
        "stack=32\n"
        "work=0\n"
        "leaves=D-cache cleaned and off unless the launcher had it on, "
        "I-cache invalidated, CCR cache enables as the launcher left them\n"
        "desc=hand-off cache maintenance; ds_dcache_clean_all for the "
        "failure path\n");

/* Clean (not invalidate) the whole D-cache if it is on: used by the failure
 * components so that the reset magic and diagnostic word they just wrote to
 * backup SRAM reach memory before a reset or a debug probe looks. */
void ds_dcache_clean_all(void)
{
    if (DS_REG32(DS_SCB_CCR) & DS_SCB_CCR_DC) {
        ds_dcache_setway(DS_SCB_DCCSW);
    }
}

static void caches_handoff(void)
{
    u32 ccr = ds_launcher_ccr();
    u32 now = DS_REG32(DS_SCB_CCR);

    if (now & DS_SCB_CCR_DC) {
        if (!(ccr & DS_SCB_CCR_DC)) {
            DS_REG32(DS_SCB_CCR) = now & ~DS_SCB_CCR_DC;
            dsb();
            isb();
        }
        ds_dcache_setway(DS_SCB_DCCISW);
    }
    if ((now & DS_SCB_CCR_IC) && !(ccr & DS_SCB_CCR_IC)) {
        dsb();
        isb();
        DS_REG32(DS_SCB_CCR) &= ~DS_SCB_CCR_IC;
    }
    DS_REG32(DS_SCB_ICIALLU) = 0;
    dsb();
    isb();
}

DP_HOOK_HANDOFF(DP_ORD_HANDOFF_CACHE, caches_handoff);
