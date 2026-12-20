/* What the Daisy bootloader's startup does, so that libDaisy in a RAM app
 * sees a bootloader (NOTES.md section 7.4). Only for a host with no
 * bootloader; under the stock bootloader it owns boot_info. */
#define DP_COMP_NAME "ds_boot_info"
#include "ds_comp.h"

DP_COMP("version=1\n"
        "stack=8\n" /* the hook; ds_bkp_enable is a leaf */
        "work=0\n"
        "leaves=backup SRAM enabled; libDaisy boot_info set to version v6_1, "
        "status INVALID\n"
        "state=bkpsram-access, boot-info\n"
        "desc=write libDaisy's boot_info as the bootloader would\n");

static void boot_info(void)
{
    ds_bkp_enable();
    DS_BOOT_INFO_VERSION = DS_BOOT_VERSION_V6_1;
    DS_BOOT_INFO_STATUS = DS_BOOT_STATUS_INVALID;
}

DP_HOOK_HANDOFF(DP_ORD_HANDOFF_WORK, boot_info);
