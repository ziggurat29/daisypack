/* Experiment aid: record the state the launcher left (clocks, caches, MPU,
 * QSPI) in backup SRAM, so cycle counts can be read as time. Runs after a
 * simulated launcher (if any) and before anything changes the state. */
#define DP_COMP_NAME "ds_probe"
#include "ds_comp.h"

/* stack, from -fstack-usage: probe_entry 8 (ds_bkp_enable is a leaf, 0) */
DP_COMP("version=1\n"
        "stack=8\n"
        "work=0\n"
        "leaves=backup SRAM enabled; 16 registers saved from 0x38800F00\n"
        "desc=save clock, cache, MPU and QSPI registers at entry\n");

static u32 probe_entry(void)
{
    static const u32 regs[DS_PROBE_COUNT] = DS_PROBE_REGS;
    volatile u32 *out = (volatile u32 *)DS_PROBE_ADDR;
    u32 i;

    ds_bkp_enable();
    for (i = 0; i < DS_PROBE_COUNT; i++) {
        out[i] = DS_REG32(regs[i]);
    }
    dsb();
    return 0;
}

DP_HOOK_ENTRY(DP_ORD_ENTRY_PROBE, probe_entry);
