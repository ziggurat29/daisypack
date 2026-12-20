/* Count DWT cycles from the end of the entry hooks to the hand-off, and leave
 * the count in the diagnostic word DS_DIAG_CYCLES (backup SRAM). The capture
 * is just before the cache maintenance (which is last), so the count does not
 * include it. */
#define DP_COMP_NAME "ds_timing"
#include "ds_comp.h"

DP_COMP("version=1\n"
        "stack=8\n" /* the hooks; ds_bkp_enable is a leaf */
        "work=0\n"
        "leaves=DWT cycle counter running, DEMCR.TRCENA set; DS_DIAG_CYCLES "
        "written\n"
        "state=dwt\n"
        "desc=DWT cycle count from entry to hand-off\n");

static u32 timing_start(void)
{
    DS_REG32(DS_DEMCR) |= DS_DEMCR_TRCENA;
    DS_REG32(DS_DWT_LAR) = DS_DWT_LAR_UNLOCK;
    DS_REG32(DS_DWT_CYCCNT) = 0;
    DS_REG32(DS_DWT_CTRL) |= 1u;
    return 0;
}

static void timing_capture(void)
{
    ds_bkp_enable();
    DS_DIAG_CYCLES = DS_REG32(DS_DWT_CYCCNT);
    dsb();
}

DP_HOOK_ENTRY(DP_ORD_ENTRY_TIMING, timing_start);
DP_HOOK_HANDOFF(DP_ORD_HANDOFF_TIMING, timing_capture);
