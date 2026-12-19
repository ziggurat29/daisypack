/* Failure, with the stock Daisy bootloader as host: leave the reason in the
 * diagnostic word, set boot_info so the bootloader stays in DFU (NOTES.md
 * section 7.3), and reset. One of the alternatives of daisypack_fail; there
 * is no default, the platform kit picks by host. */
#define DP_COMP_NAME "ds_fail_dfu"
#include "ds_comp.h"

DP_COMP("version=1\n"
        "provides=daisypack_fail\n"
        /* -fstack-usage: daisypack_fail 8 + ds_dcache_clean_all 0 +
         * ds_dcache_setway 16, in ds_cache_handoff */
        "stack=24\n"
        "work=0\n"
        "leaves=does not return: system reset into the stock bootloader's "
        "DFU\n"
        "desc=failure: diagnostic word, INF_TIMEOUT magic, reset\n");

void daisypack_fail(u32 reason)
{
    ds_bkp_enable();
    DS_DIAG_FAIL = DS_DIAG_FAIL_BASE | reason;
    DS_BOOT_INFO_STATUS = DS_BOOT_STATUS_INF_TIMEOUT;
    /* The two words above are in cacheable backup SRAM: get them out of a
     * D-cache that may be on, before the reset loses them. */
    ds_dcache_clean_all();
    dsb();
    DS_REG32(DS_SCB_AIRCR) = DS_AIRCR_SYSRESETREQ;
    for (;;) {
        dsb();
    }
}
