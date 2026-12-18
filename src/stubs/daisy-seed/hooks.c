/* Daisy Seed stub hooks. One source, built once per variant; the variant is
 * chosen by -D defines (see the Makefile):
 *
 *   exactly one host:
 *     DS_HOST_STOCK_BL  the stock Daisy bootloader loaded us and mapped QSPI
 *     DS_HOST_NO_BL     no bootloader: we are at 0x08000000
 *   optional features:
 *     DS_TIMING         count DWT cycles from entry to hand-off
 *   experiment features (not in the default variants):
 *     DS_PROBE          save clock, cache, MPU and QSPI registers at entry
 *     DS_ICACHE         I-cache on during the load, launcher's state after
 *     DS_DCACHE         D-cache likewise
 *   test features:
 *     DS_SIM_LAUNCHER_CACHES     poison AXI SRAM, then turn both caches on
 *                                at entry, as if the launcher left them on
 *     DS_TEST_SKIP_HANDOFF_MAINT negative control: no cache maintenance at
 *                                the hand-off (must fail with the above)
 *
 * Every variant cleans the D-cache (if on) and invalidates the I-cache at
 * the hand-off, whoever turned them on (caches_handoff).
 *
 * The stub runs at the launcher's clocks (the stock bootloader and reset
 * both leave 64 MHz HSI, caches off) and no HAL.
 * See NOTES.md sections 3, 4 and 7, and daisy_seed_diag.h.
 */
#include "daisy_seed_diag.h"
#include "daisypack_stub.h"

#if defined(DS_HOST_STOCK_BL) == defined(DS_HOST_NO_BL)
#error "define exactly one of DS_HOST_STOCK_BL, DS_HOST_NO_BL"
#endif

#define dsb() __asm__ volatile("dsb" : : : "memory")

/* Enable backup SRAM: its bus clock, and write access to the backup domain. */
static void bkp_enable(void)
{
    DS_REG32(DS_RCC_AHB4ENR) |= DS_RCC_AHB4ENR_BKPRAMEN;
    (void)DS_REG32(DS_RCC_AHB4ENR); /* read back: the clock is up */
    DS_REG32(DS_PWR_CR1) |= DS_PWR_CR1_DBP;
    (void)DS_REG32(DS_PWR_CR1);
    dsb();
}

#ifdef DS_TIMING
/* Cycle counter on from here to the hand-off. */
static void timing_start(void)
{
    DS_REG32(DS_DEMCR) |= DS_DEMCR_TRCENA;
    DS_REG32(DS_DWT_LAR) = DS_DWT_LAR_UNLOCK;
    DS_REG32(DS_DWT_CYCCNT) = 0;
    DS_REG32(DS_DWT_CTRL) |= 1u;
}
#endif

#ifdef DS_PROBE
/* Experiment aid: record the state the launcher left (clocks, caches, MPU,
 * QSPI) in backup SRAM, so cycle counts can be read as time. */
static void probe_entry(void)
{
    static const u32 regs[DS_PROBE_COUNT] = DS_PROBE_REGS;
    volatile u32 *out = (volatile u32 *)DS_PROBE_ADDR;
    u32 i;

    bkp_enable();
    for (i = 0; i < DS_PROBE_COUNT; i++) {
        out[i] = DS_REG32(regs[i]);
    }
    dsb();
}
#endif

#define isb() __asm__ volatile("isb" : : : "memory")

/* Run `op` (a set/way maintenance register) over every line of the L1
 * D-cache. */
static void dcache_setway(u32 op)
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

/* Cache maintenance at every hand-off, in every variant. The loaded bytes
 * may sit dirty in the write-back D-cache (if anyone turned it on), while
 * the app's instruction fetches, its DMA, and a CMSIS SCB_EnableDCache
 * (which invalidates) all see memory. So: clean and invalidate the D-cache
 * if it is on, invalidate the I-cache, and leave CCR with the cache enables
 * in `ccr` (the launcher's). Disabling the D-cache comes before the clean,
 * as in CMSIS, so nothing new is allocated after it. The stub's stack is in
 * DTCM, which the L1 caches do not cover. */
static void caches_handoff(u32 ccr)
{
    u32 now = DS_REG32(DS_SCB_CCR);

    if (now & DS_SCB_CCR_DC) {
        if (!(ccr & DS_SCB_CCR_DC)) {
            DS_REG32(DS_SCB_CCR) = now & ~DS_SCB_CCR_DC;
            dsb();
            isb();
        }
        dcache_setway(DS_SCB_DCCISW);
    }
    if ((now & DS_SCB_CCR_IC) && !(ccr & DS_SCB_CCR_IC)) {
        dsb();
        isb();
        DS_REG32(DS_SCB_CCR) &= ~DS_SCB_CCR_IC;
    }
    DS_REG32(DS_SCB_ICIALLU) = 0;
    dsb();
    isb();
}

#if defined(DS_ICACHE) || defined(DS_DCACHE) || defined(DS_SIM_LAUNCHER_CACHES)
/* Turn the requested caches on (also used to fake a launcher that left
 * them on). */
static void caches_on(int ic, int dc)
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
        dcache_setway(DS_SCB_DCISW);
        DS_REG32(DS_SCB_CCR) |= DS_SCB_CCR_DC;
        dsb();
        isb();
    }
}
#endif

#if defined(DS_ICACHE) || defined(DS_DCACHE)
#ifndef DS_ICACHE
#define DS_ICACHE 0
#else
#undef DS_ICACHE
#define DS_ICACHE 1
#endif
#ifndef DS_DCACHE
#define DS_DCACHE 0
#else
#undef DS_DCACHE
#define DS_DCACHE 1
#endif
#define DS_CACHES_CHANGED 1
#endif

/* Runs first. We never skip the load. */
__attribute__((noinline, used)) u32 daisypack_hook_entry(void)
{
#ifdef DS_SIM_LAUNCHER_CACHES
    /* Test only: pretend the launcher left both caches on. Poison the start
     * of AXI SRAM first (caches still off, so it reaches memory): otherwise
     * the previous run's identical bytes would hide a missing clean. */
    {
        volatile u32 *p = (volatile u32 *)DS_SIM_POISON_BASE;
        u32 n;

        for (n = DS_SIM_POISON_WORDS; n; n--) {
            *p++ = DS_SIM_POISON;
        }
        dsb();
    }
    caches_on(1, 1);
#endif
#ifdef DS_PROBE
    probe_entry();
#endif
#ifdef DS_CACHES_CHANGED
    /* The launcher's CCR, for the hand-off. Kept in backup SRAM because a
     * stub has no .bss. */
    bkp_enable();
    DS_CACHE_CCR_SAVE = DS_REG32(DS_SCB_CCR);
    caches_on(DS_ICACHE, DS_DCACHE);
#endif
#ifdef DS_TIMING
    timing_start();
#endif
    return 0;
}

/* QSPI is mapped by the stock bootloader, or not needed. D2 SRAM
 * (0x30000000) is clocked off after reset, and stores to it are silently
 * lost [measured], so turn its three banks on; libDaisy's SystemInit does
 * the same, so leaving them on is harmless. An SDRAM variant would start
 * FMC here. */
__attribute__((noinline, used)) void daisypack_hook_bringup(void)
{
    DS_REG32(DS_RCC_AHB2ENR) |= DS_RCC_AHB2ENR_D2SRAM_ALL;
    (void)DS_REG32(DS_RCC_AHB2ENR); /* read back: the clocks are up */
    dsb();
}

__attribute__((noinline, used)) void daisypack_hook_handoff(void)
{
#if defined(DS_TEST_SKIP_HANDOFF_MAINT)
    /* Negative control only: no cache maintenance. */
    (void)caches_handoff;
#elif defined(DS_CACHES_CHANGED)
    caches_handoff(DS_CACHE_CCR_SAVE);
#else
    caches_handoff(DS_REG32(DS_SCB_CCR)); /* enables unchanged */
#endif
#if defined(DS_HOST_NO_BL) || defined(DS_TIMING)
    bkp_enable();
#endif
#ifdef DS_HOST_NO_BL
    /* What the Daisy bootloader's startup does, so that libDaisy in a RAM
     * app sees a bootloader (NOTES.md section 7.4). */
    DS_BOOT_INFO_VERSION = DS_BOOT_VERSION_V6_1;
    DS_BOOT_INFO_STATUS = DS_BOOT_STATUS_INVALID;
    /* libDaisy's BOOT_SRAM/BOOT_QSPI startup skips SystemInit, trusting
     * the bootloader to have run it; without this the app's first FPU
     * instruction takes a NOCP UsageFault [measured]. */
    DS_REG32(DS_SCB_CPACR) |= DS_CPACR_CP10_CP11_FULL;
    dsb();
    __asm__ volatile("isb" : : : "memory");
#endif
#ifdef DS_TIMING
    DS_DIAG_CYCLES = DS_REG32(DS_DWT_CYCCNT);
    dsb();
#endif
}

#ifdef DS_HOST_NO_BL
/* About 250 ms per unit at 64 MHz: the loop is two to three cycles an
 * iteration, so this is rough. */
#define DS_DELAY_UNIT 5300000u

static void delay(u32 units)
{
    while (units--) {
        u32 n = DS_DELAY_UNIT;
        __asm__ volatile("1: subs %0, %0, #1\n\tbne 1b" : "+r"(n) : : "cc");
    }
}

static void led(int on)
{
    DS_GPIOC_BSRR = on ? (1u << DS_LED_PIN) : (1u << (DS_LED_PIN + 16));
}
#endif

__attribute__((noinline, used, noreturn)) void daisypack_hook_failure(u32 reason)
{
    bkp_enable();
    DS_DIAG_FAIL = DS_DIAG_FAIL_BASE | reason;
#ifdef DS_HOST_STOCK_BL
    /* Recovery path: stay in the bootloader's DFU (NOTES.md section 7.3). */
    DS_BOOT_INFO_STATUS = DS_BOOT_STATUS_INF_TIMEOUT;
    dsb();
    DS_REG32(DS_SCB_AIRCR) = DS_AIRCR_SYSRESETREQ;
    for (;;) {
        dsb();
    }
#else
    /* No bootloader to fall back on: blink `reason` times, pause, repeat. */
    DS_REG32(DS_RCC_AHB4ENR) |= DS_RCC_AHB4ENR_GPIOCEN;
    (void)DS_REG32(DS_RCC_AHB4ENR);
    DS_GPIOC_MODER = (DS_GPIOC_MODER & ~(3u << (2 * DS_LED_PIN))) |
                     (1u << (2 * DS_LED_PIN));
    for (;;) {
        u32 n;
        for (n = reason; n; n--) {
            led(1);
            delay(1);
            led(0);
            delay(1);
        }
        delay(6);
    }
#endif
}
