/* libDaisy's BOOT_SRAM/BOOT_QSPI startup skips SystemInit, trusting the
 * bootloader to have run it; without this the app's first FPU instruction
 * takes a NOCP UsageFault [measured]. Needed with no bootloader. */
#define DP_COMP_NAME "ds_fpu_enable"
#include "ds_comp.h"

DP_COMP("version=1\n"
        "stack=0\n" /* a leaf */
        "work=0\n"
        "leaves=CP10 and CP11 full access (FPU enabled)\n"
        "state=fpu\n"
        "desc=enable the FPU before the app, as SystemInit would\n");

static void fpu_enable(void)
{
    DS_REG32(DS_SCB_CPACR) |= DS_CPACR_CP10_CP11_FULL;
    dsb();
    isb();
}

/* Ordinary work, after ds_boot_info (500): the two are independent, but a
 * library may not leave two components' order to their names. */
DP_HOOK_HANDOFF(00510, fpu_enable);
