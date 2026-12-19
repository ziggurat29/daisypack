/* L1 cache helpers shared by the cache components. */
#define DP_COMP_NAME "ds_cache_util"
#include "ds_comp.h"

DP_COMP("version=1\n"
        "stack=24\n" /* -fstack-usage: ds_caches_on 8 + ds_dcache_setway 16 */
        "work=0\n"
        "leaves=nothing (the callers say what they change)\n"
        "desc=D-cache set/way walk and cache enable helpers\n");

/* Run `op` (a set/way maintenance register) over every line of the L1
 * D-cache. */
void ds_dcache_setway(u32 op)
{
    u32 ccsidr, sets, ways;

    DS_REG32(DS_SCB_CSSELR) = 0; /* level 1 data cache */
    dsb();
    ccsidr = DS_REG32(DS_SCB_CCSIDR);
    for (sets = (ccsidr >> 13) & 0x7FFFu;; sets--) {
        for (ways = (ccsidr >> 3) & 0x3FFu;; ways--) {
            DS_REG32(op) = ((sets & 0x1FFu) << 5) | ((ways & 3u) << 30);
            if (!ways) {
                break;
            }
        }
        if (!sets) {
            break;
        }
    }
    dsb();
}

/* Turn the requested caches on (also used to fake a launcher that left
 * them on). */
void ds_caches_on(int ic, int dc)
{
    if (ic && !(DS_REG32(DS_SCB_CCR) & DS_SCB_CCR_IC)) {
        dsb();
        isb();
        DS_REG32(DS_SCB_ICIALLU) = 0;
        dsb();
        isb();
        DS_REG32(DS_SCB_CCR) |= DS_SCB_CCR_IC;
        dsb();
        isb();
    }
    if (dc && !(DS_REG32(DS_SCB_CCR) & DS_SCB_CCR_DC)) {
        ds_dcache_setway(DS_SCB_DCISW);
        DS_REG32(DS_SCB_CCR) |= DS_SCB_CCR_DC;
        dsb();
        isb();
    }
}
