/* Bring up the FMC and the 64 MB SDRAM at 0xC0000000, so that rows can load
 * there. Linked only when a row loads into the profile's [memory.sdram]
 * (`requires`). Register-level code of our own: no HAL, no vendor code; the
 * values come from RM0433 (FMC) and the parts' datasheets.
 *
 * Named for the chip class it drives, not one part: a 16M x 32 SDR SDRAM
 * (4 banks of 8192 rows by 512 columns by 32 bits; 13 row and 9 column
 * address bits), CAS latency 3, 8192 refreshes in 64 ms, and datasheet
 * minimums no larger than what the counts below give at 100 MHz SDCLK:
 * tRP and tRCD 30 ns, tWR 20 ns (the count is 30 ns, less the clock the
 * write needs), tRAS 60 ns, tRC 80 ns, tXSR 100 ns. Parts known to fit:
 *   IS42SM32160E-6 (ISSI)     fitted on the board tested [hardware]
 *   AS4C16M32MSA-6 (Alliance) the part the vendor library names [paper:
 *                             same geometry, CAS and refresh; its tRAS 48 ns
 *                             and tRC 60 ns, as the vendor library quotes
 *                             them, fit; the rest not checked]
 * A part outside that class needs its own component, and the board's profile
 * names it in [memory.sdram] requires. The pin table is the Daisy Seed's
 * wiring (hence ds_).
 *
 * Every value is a compile-time constant. The stub runs on the launcher's
 * clocks: HSI 64 MHz, prescalers at reset, so HCLK is 64 MHz and the FMC
 * kernel clock (RCC_D1CCIPR.FMCSEL reset value) is HCLK. SDCLK is HCLK/2,
 * 32 MHz. Measured on the board [2026-12-19]: the stock bootloader hands over
 * with the FMC clock off and every FMC register zero (RCC_AHB3ENR = 0x4000,
 * QSPI only); with no bootloader it is the reset state.
 *
 * Timings (RM0433 FMC_SDTR1: every field is cycles minus one; these are
 * cycles). They are chosen to meet the part at 100 MHz SDCLK (10 ns), not
 * only at 32 MHz, so that they stay legal if an app raises the clock without
 * initialising the SDRAM again:
 *   TMRD 2   2 clocks (load mode register to next command)
 *   TXSR 10  100 ns (exit self-refresh; the part needs 70 ns)
 *   TRAS 6   60 ns (the part needs 42 ns)
 *   TRC  8   80 ns (60 ns)
 *   TWR  3   30 ns (15 ns + a clock); RM0433 also wants TWR >= TRAS - TRCD
 *            (3 >= 3) and TWR >= TRC - TRCD - TRP (3 >= 2)
 *   TRP  3   30 ns (18 ns)
 *   TRCD 3   30 ns (18 ns); TWR is not above TRCD, so there is no tRCD clamp
 * Refresh: 8192 rows in 64 ms is one row per 7.8125 us = 250 clocks at
 * 32 MHz; COUNT = 250 - 20 (the RM's margin) = 230. If an app raises SDCLK
 * without reprogramming it, the refresh only becomes more frequent, which is
 * safe.
 *
 * The core's default memory map has 0xC0000000 as Device memory (the MPU is
 * off): unaligned accesses fault, and it is not cached. The stub's decoders
 * and fill use bytes or aligned words, so that is fine here.
 *
 * Board revisions differ on the write enable: PC0 on some, PH5 on others
 * (SDNWE). Both are configured, as the vendor library does.
 *
 * Pins, all AF12, push-pull (reset state), very high speed, no pull (reset
 * state). GPIO port index 0 is C:
 *   C:0  D:0,1,8,9,10,14,15  E:0,1,7..15  F:0..5,11..15
 *   G:0,1,2,4,5,8,15  H:2,3,5,8..15  I:0..7,9,10 */
#define DP_COMP_NAME "ds_sdram_16mx32"
#include "ds_comp.h"

/* stack, from -fstack-usage: sdram_up 32 (sdram_cmd is inlined, 0) */
DP_COMP("version=1\n"
        "stack=32\n"
        "work=0\n"
        "leaves=FMC and SDRAM up (32 MHz SDCLK), GPIO C..I clocks on, "
        "FMC pins in AF12\n"
        "state=sdram\n"
        "desc=bring up the FMC and the SDRAM so that rows can load there\n");

#define RCC_AHB3ENR 0x580244D4u
#define AHB3ENR_FMCEN (1u << 12)
#define AHB4ENR_GPIOC_I (0x7Fu << 2) /* GPIOC..GPIOI: bits 2..8 */
#define GPIOC_BASE 0x58020800u
#define GPIO_STRIDE 0x400u

#define FMC_BASE 0x52004000u
#define FMC_BCR1 (FMC_BASE + 0x000u)
#define FMC_SDCR1 (FMC_BASE + 0x140u)
#define FMC_SDTR1 (FMC_BASE + 0x148u)
#define FMC_SDCMR (FMC_BASE + 0x150u)
#define FMC_SDRTR (FMC_BASE + 0x154u)
#define FMC_SDSR (FMC_BASE + 0x158u)

#define SDSR_BUSY (1u << 5)

/* NC 9 bits (1), NR 13 bits (2 << 2), MWID 32 (2 << 4), 4 banks (1 << 6),
 * CAS 3 (3 << 7), write protect off, SDCLK = HCLK/2 (2 << 10), RBURST (1 << 12),
 * RPIPE 0 */
#define SDCR1_VALUE 0x19E9u
/* TMRD 1, TXSR 9, TRAS 5, TRC 7, TWR 2, TRP 2, TRCD 2 (cycles minus one) */
#define SDTR1_VALUE 0x02227591u

/* FMC_SDCMR: MODE | CTB1 (bit 4) | NRFS (count - 1, bits 5..8) | MRD (bits 9..) */
#define CMD_CLK_ENABLE (1u | (1u << 4))
#define CMD_PALL (2u | (1u << 4))
#define CMD_AUTO_REFRESH_8 (3u | (1u << 4) | (7u << 5))
/* mode register 0x232: burst length 4, sequential, CAS 3, single-location
 * write burst */
#define CMD_LOAD_MODE (4u | (1u << 4) | (0x232u << 9))

#define REFRESH_COUNT 230u
/* More than 100 us at 64 MHz even at one cycle per iteration */
#define DELAY_ITERS 8192u

static const u16 fmc_pins[7] = {0x0001u, 0xC703u, 0xFF83u, 0xF83Fu,
                                0x8137u, 0xFF2Cu, 0x06FFu};

static void sdram_cmd(u32 cmd)
{
    while (DS_REG32(FMC_SDSR) & SDSR_BUSY) {
    }
    DS_REG32(FMC_SDCMR) = cmd;
}

static void sdram_up(void)
{
    u32 port, pin, n = DELAY_ITERS;

    DS_REG32(RCC_AHB3ENR) |= AHB3ENR_FMCEN;
    DS_REG32(DS_RCC_AHB4ENR) |= AHB4ENR_GPIOC_I;
    (void)DS_REG32(DS_RCC_AHB4ENR); /* read back: the clocks are up */
    dsb();

    for (port = 0; port < 7; port++) {
        volatile u32 *g = (volatile u32 *)(GPIOC_BASE + port * GPIO_STRIDE);

        for (pin = 0; pin < 16; pin++) {
            u32 sh = 4u * (pin & 7u);

            if (!(fmc_pins[port] >> pin & 1u)) {
                continue;
            }
            g[0] = (g[0] & ~(3u << 2 * pin)) | (2u << 2 * pin); /* MODER: AF */
            g[2] |= 3u << 2 * pin;                              /* OSPEEDR: very high */
            g[8 + (pin >> 3)] = (g[8 + (pin >> 3)] & ~(0xFu << sh)) |
                                (0xCu << sh);                   /* AFRL/AFRH: AF12 */
        }
    }

    DS_REG32(FMC_BCR1) |= 1u << 31; /* FMCEN: the whole FMC is off until set */
    DS_REG32(FMC_SDCR1) = SDCR1_VALUE;
    DS_REG32(FMC_SDTR1) = SDTR1_VALUE;

    sdram_cmd(CMD_CLK_ENABLE);
    __asm__ volatile("1: subs %0, %0, #1\n\tbne 1b" : "+r"(n) : : "cc");
    sdram_cmd(CMD_PALL);
    sdram_cmd(CMD_AUTO_REFRESH_8);
    sdram_cmd(CMD_LOAD_MODE);
    while (DS_REG32(FMC_SDSR) & SDSR_BUSY) {
    }
    DS_REG32(FMC_SDRTR) = REFRESH_COUNT << 1;
    dsb();
}

DP_HOOK_BRINGUP(DP_ORD_BRINGUP_SDRAM, sdram_up);
