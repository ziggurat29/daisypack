/* QSPI is mapped by the stock bootloader, or not needed. D2 SRAM
 * (0x30000000) is clocked off after reset, and stores to it are silently
 * lost [measured], so turn its three banks on; libDaisy's SystemInit does
 * the same, so leaving them on is harmless. An SDRAM component would start
 * FMC at this phase too. */
#define DP_COMP_NAME "ds_d2sram_clock"
#include "ds_comp.h"

DP_COMP("version=1\n"
        "stack=0\n" /* a leaf, no stack */
        "work=0\n"
        "leaves=D2 SRAM1..3 clocks on\n"
        "state=d2sram-clocks\n"
        "desc=enable the D2 SRAM clocks before the load\n");

static void d2sram_clock(void)
{
    DS_REG32(DS_RCC_AHB2ENR) |= DS_RCC_AHB2ENR_D2SRAM_ALL;
    (void)DS_REG32(DS_RCC_AHB2ENR); /* read back: the clocks are up */
    dsb();
}

DP_HOOK_BRINGUP(DP_ORD_BRINGUP_WORK, d2sram_clock);
