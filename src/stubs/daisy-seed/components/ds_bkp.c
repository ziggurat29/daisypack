/* Enable backup SRAM: its bus clock, and write access to the backup domain.
 * A helper the other components call before they touch 0x388xxxxx. */
#define DP_COMP_NAME "ds_bkp"
#include "ds_comp.h"

DP_COMP("version=1\n"
        "stack=0\n" /* ds_bkp_enable is a leaf and uses no stack */
        "work=0\n"
        "leaves=backup SRAM bus clock on, PWR_CR1.DBP set\n"
        "state=bkpsram-access\n"
        "desc=backup SRAM enable (ds_bkp_enable)\n");

void ds_bkp_enable(void)
{
    DS_REG32(DS_RCC_AHB4ENR) |= DS_RCC_AHB4ENR_BKPRAMEN;
    (void)DS_REG32(DS_RCC_AHB4ENR); /* read back: the clock is up */
    DS_REG32(DS_PWR_CR1) |= DS_PWR_CR1_DBP;
    (void)DS_REG32(DS_PWR_CR1);
    dsb();
}
