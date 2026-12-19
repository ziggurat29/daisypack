/* Test only: pretend the launcher left both caches on. Poison the start of
 * AXI SRAM first (caches still off, so it reaches memory): otherwise the
 * previous run's identical bytes would hide a missing clean. */
#define DP_COMP_NAME "ds_sim_launcher_caches"
#include "ds_comp.h"

/* stack, from -fstack-usage: sim_launcher_caches 8 + ds_caches_on 8 +
 * ds_dcache_setway 16 = 32 */
DP_COMP("version=1\n"
        "stack=32\n"
        "work=0\n"
        "leaves=first 128 KiB of AXI SRAM poisoned; I-cache and D-cache on, "
        "as a launcher might leave them\n"
        "desc=test only: simulate a launcher that left both caches on\n");

static u32 sim_launcher_caches(void)
{
    volatile u32 *p = (volatile u32 *)DS_SIM_POISON_BASE;
    u32 n;

    for (n = DS_SIM_POISON_WORDS; n; n--) {
        *p++ = DS_SIM_POISON;
    }
    dsb();
    ds_caches_on(1, 1);
    return 0;
}

DP_HOOK_ENTRY(DP_ORD_ENTRY_STATE, sim_launcher_caches);
