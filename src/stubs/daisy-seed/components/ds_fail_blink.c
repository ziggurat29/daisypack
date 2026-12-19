/* Failure with no bootloader to fall back on: leave the reason in the
 * diagnostic word, then blink the user LED `reason` times, pause, repeat. One
 * of the alternatives of daisypack_fail; there is no default, the platform
 * kit picks by host. */
#define DP_COMP_NAME "ds_fail_blink"
#include "ds_comp.h"

/* Constants, not parameters: the Daisy Seed's user LED is fixed at PC7, so
 * nothing here needs deciding after the build and the compiler folds it all.
 * A board with another LED uses its own fail component. DS_BLINK_UNIT is the
 * delay loop count per unit, about 250 ms at 64 MHz (the loop is two to three
 * cycles an iteration, so this is rough). GPIO register bases and AHB4ENR
 * bits follow the port number (0 = A, 2 = C, ...). */
#define DS_LED_PORT 2u
#define DS_BLINK_UNIT 5300000u

/* stack, from -fstack-usage: daisypack_fail 8 + ds_dcache_clean_all 0 +
 * ds_dcache_setway 16 (in ds_cache_handoff) = 24 */
DP_COMP("version=1\n"
        "provides=daisypack_fail\n"
        "stack=24\n"
        "work=0\n"
        "leaves=does not return: blinks the user LED (PC7 by default); the "
        "LED port clock is on\n"
        "desc=failure: diagnostic word, then blink the reason code\n");

static void delay(u32 units)
{
    while (units--) {
        u32 n = DS_BLINK_UNIT;
        __asm__ volatile("1: subs %0, %0, #1\n\tbne 1b" : "+r"(n) : : "cc");
    }
}

void daisypack_fail(u32 reason)
{
    const u32 pin = DS_LED_PIN;
    const u32 port = DS_LED_PORT;
    volatile u32 *moder = (volatile u32 *)(0x58020000u + (port << 10));
    volatile u32 *bsrr = moder + 6; /* +0x18 */

    ds_bkp_enable();
    DS_DIAG_FAIL = DS_DIAG_FAIL_BASE | reason;
    ds_dcache_clean_all(); /* the word above is in cacheable backup SRAM */
    DS_REG32(DS_RCC_AHB4ENR) |= 1u << port;
    (void)DS_REG32(DS_RCC_AHB4ENR);
    *moder = (*moder & ~(3u << (2 * pin))) | (1u << (2 * pin));
    for (;;) {
        u32 n;
        for (n = reason; n; n--) {
            *bsrr = 1u << pin;
            delay(1);
            *bsrr = 1u << (pin + 16);
            delay(1);
        }
        delay(6);
    }
}
