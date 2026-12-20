/* daisypack self-test app: a bare-metal check that the stub loaded everything.
 *
 * No libDaisy, no HAL, reset clocks. It checks each loaded region against
 * values computed at build time (gen_tables.py), writes the verdict to the
 * diagnostic word in backup SRAM, then blinks the LED (PC7): 1 Hz on pass,
 * 5 Hz on fail.
 *
 * Three layouts, chosen by -DLAYOUT_MIXED or -DLAYOUT_REGIONS (see ram.ld,
 * mixed.ld and regions.ld):
 *   ram      everything in AXI SRAM, .data copied from AXI SRAM to DTCM
 *   mixed    vectors and code run in place; functions in ITCM, a table in D2
 *            SRAM, one in AXI SRAM, and a section the stub must zero-fill
 *   regions  vectors and code run in place; ten rows that between them reach
 *            ITCM, DTCM and D2 SRAM1/2/3, rows at the very end of ITCM and
 *            D2 SRAM3, rows at odd addresses with odd sizes, and zero-filled
 *            rows (gen_tables.py lists them)
 *
 *   deflate  vectors and code run in place; five rows the config packs as raw
 *            deflate (gen_tables.py lists them): with matches, at an odd
 *            address, incompressible, larger than the 32 KiB window, in D2
 *
 *   sdram    vectors and code run in place; rows in the 64 MiB SDRAM at
 *            0xC0000000 (first byte, last byte, odd address and size, 1 MiB
 *            zero-filled), one row in DTCM. The SDRAM is Device memory (the
 *            MPU is off): this app touches it only with byte accesses, and is
 *            built with -mno-unaligned-access. -DSDRAM_REINIT (layout
 *            "sdram-reinit") makes it initialise the SDRAM again, at register
 *            level, as an app would, and check again.
 *
 * Check numbers (0 is a pass; the first failing check is reported):
 *   1 .data   2 .bss   3 compressible table   4 incompressible table
 *   5-7 ITCM functions (mixed)   8 zero-filled section (mixed)
 *   regions: 1 and 2 as above, then
 *   9 SRAM2 stored   10 SRAM3 lz4, ends at the last byte   11 DTCM stored
 *   12 ITCM big lz4, ends at the last byte   13 ITCM zero   14 DTCM zero
 *   15 SRAM2 zero   16 odd stored   17 odd lz4   18 odd zero
 *   sdram: 1 and 2 as above, then
 *   19 SDRAM lz4, first byte   20 SDRAM stored   21 SDRAM odd lz4
 *   22 SDRAM zero, 1 MiB   23 SDRAM lz4, ends at the last byte   24 DTCM stored
 *   sdram-reinit: 100 + n is check n failing only after the SDRAM was
 *   initialised again (the first pass, with the stub's initialisation, passed).
 *   deflate: 1 and 2 as above, then
 *   25 mixed row   26 odd address and size   27 incompressible (stored blocks)
 *   28 row larger than the 32 KiB window   29 D2 SRAM row
 *
 * After a pass the sdram layouts overwrite the first, last and (for rows of
 * 4 KiB or more) middle bytes of every SDRAM row with 0xDEADBEEF, so that the
 * next run cannot pass on what this run left (the runner cannot poison SDRAM:
 * the FMC is off before the reset, and unrefreshed SDRAM keeps data for
 * seconds).
 */
#include <stdint.h>

#include "daisy_seed_diag.h"
#include "tables.h"
#ifdef LAYOUT_REGIONS
#include "regions.h"
#endif
#ifdef LAYOUT_SDRAM
#include "sdram.h"
#endif
#ifdef LAYOUT_DEFLATE
#include "deflate.h"
#endif

extern uint32_t _sidata, _sdata, _edata, _sbss, _ebss;
extern void (*const g_pfnVectors[])(void);

static volatile uint32_t bss_probe[64];

#ifdef LAYOUT_MIXED
/* NOBITS section the packer config opts into zero-fill; the app must NOT
 * clear it itself. */
volatile uint8_t zero_buf[ZERO_SIZE]
    __attribute__((section(".bss.zero_buf"), aligned(4), used));

__attribute__((section(".itcm_text"), noinline)) uint32_t itcm_mix(uint32_t x)
{
    x = x * 0x9E3779B1u + 12345u;
    return (x << 7) | (x >> 25);
}

__attribute__((section(".itcm_text"), noinline)) uint32_t itcm_hash(
    const uint8_t *p, uint32_t n)
{
    uint32_t h = 0;
    while (n--) {
        h = h * 31u + *p++;
    }
    return h;
}
#endif

static uint32_t crc32(const uint8_t *p, uint32_t n)
{
    uint32_t c = 0xFFFFFFFFu;
    int k;

    while (n--) {
        c ^= *p++;
        for (k = 0; k < 8; k++) {
            c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u)));
        }
    }
    return ~c;
}

#ifdef LAYOUT_REGIONS
static int all_zero(const volatile uint8_t *p, uint32_t n)
{
    while (n--) {
        if (*p++ != 0) {
            return 0;
        }
    }
    return 1;
}
#endif

#ifdef LAYOUT_SDRAM
/* all_zero for a word-aligned row of a multiple of four bytes, by aligned
 * words: the 1 MiB zero row read bytewise takes seconds (uncached, from QSPI
 * [measured]). Aligned word reads are fine in Device memory. */
static int all_zero_words(const volatile uint8_t *p, uint32_t n)
{
    const volatile uint32_t *w = (const volatile uint32_t *)p;

    for (n /= 4; n; n--) {
        if (*w++ != 0) {
            return 0;
        }
    }
    return 1;
}

/* Checks 19 to 24; 0 if all is well. Bytes (and aligned words for the big
 * zero row) only, for the SDRAM rows. */
static uint32_t check_sdram(void)
{
    if (crc32(r_sd_lz4, R_SD_LZ4_SIZE) != R_SD_LZ4_CRC) {
        return 19;
    }
    if (crc32(r_sd_stored, R_SD_STORED_SIZE) != R_SD_STORED_CRC) {
        return 20;
    }
    if (crc32(r_sd_odd, R_SD_ODD_SIZE) != R_SD_ODD_CRC) {
        return 21;
    }
    if (!all_zero_words(z_sd_zero, R_SD_ZERO_SIZE)) {
        return 22;
    }
    if (crc32(r_sd_end, R_SD_END_SIZE) != R_SD_END_CRC) {
        return 23;
    }
    if (crc32(r_sd_dtcm, R_SD_DTCM_SIZE) != R_SD_DTCM_CRC) {
        return 24;
    }
    return 0;
}

/* Overwrite n bytes at a with 0xDE 0xAD 0xBE 0xEF by address (little-endian
 * 0xDEADBEEF at an aligned address is EF BE AD DE, so index from the top). */
static void poison_bytes(uint32_t a, uint32_t n)
{
    static const uint8_t pat[4] = {0xEFu, 0xBEu, 0xADu, 0xDEu};
    volatile uint8_t *d = (volatile uint8_t *)a;
    uint32_t i;

    for (i = 0; i < n; i++) {
        d[i] = pat[(a + i) & 3u];
    }
}

/* The first, last and (4 KiB or more) middle four bytes of each SDRAM row,
 * the row's own bytes only. */
static void poison_sdram(void)
{
    uint32_t i;

    for (i = 0; i < SDRAM_ROW_COUNT; i++) {
        uint32_t a = sdram_rows[i].addr, n = sdram_rows[i].size;

        poison_bytes(a, 4);
        poison_bytes(a + n - 4, 4);
        if (n >= 4096u) {
            poison_bytes(a + n / 2, 4);
        }
    }
    __asm__ volatile("dsb" : : : "memory");
}
#endif

#ifdef LAYOUT_DEFLATE
/* Checks 25 to 29; 0 if all is well. */
static uint32_t check_deflate(void)
{
    if (crc32(r_df_mixed, R_DF_MIXED_SIZE) != R_DF_MIXED_CRC) {
        return 25;
    }
    if (crc32(r_df_odd, R_DF_ODD_SIZE) != R_DF_ODD_CRC) {
        return 26;
    }
    if (crc32(r_df_stored, R_DF_STORED_SIZE) != R_DF_STORED_CRC) {
        return 27;
    }
    if (crc32(r_df_big, R_DF_BIG_SIZE) != R_DF_BIG_CRC) {
        return 28;
    }
    if (crc32(r_df_d2, R_DF_D2_SIZE) != R_DF_D2_CRC) {
        return 29;
    }
    return 0;
}
#endif

#ifdef LAYOUT_REGIONS
/* Checks 9 to 18; 0 if all is well. */
static uint32_t check_regions(void)
{
    if (crc32(r_s2_tbl, R_S2_TBL_SIZE) != R_S2_TBL_CRC) {
        return 9;
    }
    if (crc32(r_s3_tbl, R_S3_TBL_SIZE) != R_S3_TBL_CRC) {
        return 10;
    }
    if (crc32(r_dtcm_tbl, R_DTCM_TBL_SIZE) != R_DTCM_TBL_CRC) {
        return 11;
    }
    if (crc32(r_itcm_big, R_ITCM_BIG_SIZE) != R_ITCM_BIG_CRC) {
        return 12;
    }
    if (!all_zero(z_itcm_zero, R_ITCM_ZERO_SIZE)) {
        return 13;
    }
    if (!all_zero(z_dtcm_zero, R_DTCM_ZERO_SIZE)) {
        return 14;
    }
    if (!all_zero(z_s2_zero, R_S2_ZERO_SIZE)) {
        return 15;
    }
    if (crc32(r_odd_stored, R_ODD_STORED_SIZE) != R_ODD_STORED_CRC) {
        return 16;
    }
    if (crc32(r_odd_lz4, R_ODD_LZ4_SIZE) != R_ODD_LZ4_CRC) {
        return 17;
    }
    if (!all_zero(z_odd_zero, R_ODD_ZERO_SIZE)) {
        return 18;
    }
    return 0;
}
#endif

/* Returns 0 if all is well, else the number of the first failing check. */
static uint32_t run_checks(void)
{
    uint32_t i;

    if (crc32(tbl_data, sizeof(tbl_data)) != TBL_DATA_CRC) {
        return 1; /* .data */
    }
    for (i = 0; i < 64; i++) {
        if (bss_probe[i] != 0) {
            return 2; /* .bss */
        }
    }
#ifdef LAYOUT_REGIONS
    return check_regions();
#elif defined(LAYOUT_SDRAM)
    return check_sdram();
#elif defined(LAYOUT_DEFLATE)
    return check_deflate();
#else
    if (crc32(tbl_comp, TBL_COMP_SIZE) != TBL_COMP_CRC) {
        return 3; /* compressible table */
    }
    if (crc32(tbl_rand, TBL_RAND_SIZE) != TBL_RAND_CRC) {
        return 4; /* incompressible table */
    }
#ifdef LAYOUT_MIXED
    {
        uint32_t (*volatile mix)(uint32_t) = itcm_mix;
        uint32_t (*volatile hash)(const uint8_t *, uint32_t) = itcm_hash;

        if (mix(MIX_IN_A) != MIX_OUT_A) {
            return 5; /* ITCM function */
        }
        if (mix(MIX_IN_B) != MIX_OUT_B) {
            return 6;
        }
        if (hash(tbl_comp, TBL_COMP_SIZE) != HASH_COMP_EXPECT) {
            return 7; /* ITCM function reading a loaded table */
        }
        for (i = 0; i < ZERO_SIZE; i++) {
            if (zero_buf[i] != 0) {
                return 8; /* zero-filled section */
            }
        }
    }
#endif
    return 0;
#endif
}

/* Roughly 1 ms per 21000 iterations at 64 MHz. */
static void delay_ms(uint32_t ms)
{
    while (ms--) {
        uint32_t n = 21000u;
        __asm__ volatile("1: subs %0, %0, #1\n\tbne 1b" : "+r"(n) : : "cc");
    }
}

#ifdef SDRAM_REINIT
/* The full SDRAM initialisation again, as an app (or a vendor library) would
 * do it on live hardware: RM0433's sequence at register level, with the same
 * values as the stub's ds_sdram_16mx32 (this copy is independent of it, on purpose). */
#define FMC_SDCR1 0x52004140u
#define FMC_SDTR1 0x52004148u
#define FMC_SDCMR 0x52004150u
#define FMC_SDRTR 0x52004154u
#define FMC_SDSR 0x52004158u

static void fmc_cmd(uint32_t cmd)
{
    while (DS_REG32(FMC_SDSR) & (1u << 5)) {
    }
    DS_REG32(FMC_SDCMR) = cmd;
}

static void sdram_reinit(void)
{
    DS_REG32(FMC_SDCR1) = 0x19E9u;
    DS_REG32(FMC_SDTR1) = 0x02227591u;
    fmc_cmd(0x11u);              /* clock configuration enable, bank 1 */
    delay_ms(1);                 /* well over 100 us */
    fmc_cmd(0x12u);              /* precharge all */
    fmc_cmd(0xF3u);              /* auto-refresh x8 */
    fmc_cmd(0x46414u);           /* load mode register 0x232 */
    while (DS_REG32(FMC_SDSR) & (1u << 5)) {
    }
    DS_REG32(FMC_SDRTR) = 230u << 1;
    __asm__ volatile("dsb" : : : "memory");
}
#endif

static void blink_forever(uint32_t half_period_ms)
{
    DS_REG32(DS_RCC_AHB4ENR) |= DS_RCC_AHB4ENR_GPIOCEN;
    (void)DS_REG32(DS_RCC_AHB4ENR);
    DS_GPIOC_MODER = (DS_GPIOC_MODER & ~(3u << (2 * DS_LED_PIN))) |
                     (1u << (2 * DS_LED_PIN));
    for (;;) {
        DS_GPIOC_BSRR = 1u << DS_LED_PIN;
        delay_ms(half_period_ms);
        DS_GPIOC_BSRR = 1u << (DS_LED_PIN + 16);
        delay_ms(half_period_ms);
    }
}

static void app_main(void)
{
    uint32_t bad = run_checks();

#ifdef SDRAM_REINIT
    if (!bad) {
        sdram_reinit();
        bad = check_sdram();
        if (bad) {
            bad += 100u; /* only the pass after the re-initialisation failed */
        }
    }
#endif
#ifdef LAYOUT_SDRAM
    if (!bad) {
        poison_sdram();
    }
#endif

    DS_REG32(DS_RCC_AHB4ENR) |= DS_RCC_AHB4ENR_BKPRAMEN;
    (void)DS_REG32(DS_RCC_AHB4ENR);
    DS_REG32(DS_PWR_CR1) |= DS_PWR_CR1_DBP;
    (void)DS_REG32(DS_PWR_CR1);
    __asm__ volatile("dsb" : : : "memory");

    DS_DIAG_APP_RESULT = bad ? (DS_DIAG_APP_FAIL_BASE | bad) : DS_DIAG_APP_PASS;
    __asm__ volatile("dsb" : : : "memory");
    blink_forever(bad ? 100u : 500u);
}

/* The app's own startup: copies .data and zeroes .bss, nothing else. */
void Reset_Handler(void)
{
    uint32_t *s = &_sidata, *d = &_sdata;
    uint32_t irq = DS_DIAG_IRQ_BASE;

    /* What the stub handed over, before this app touches anything: recorded
     * in DIAG_APP_IRQ for the runner (the irq policies, design 13.6).
     * Quiet_Handler may already have set the early bit, so read-modify-write. */
    if (*(volatile uint32_t *)0xE000E010u & 1u) { /* SYST_CSR.ENABLE */
        irq |= DS_DIAG_IRQ_SYSTICK;
    }
    for (uint32_t i = 0; i < 8; i++) {
        if (((volatile uint32_t *)0xE000E100u)[i]) { /* NVIC_ISER */
            irq |= DS_DIAG_IRQ_ENABLED;
        }
        if (((volatile uint32_t *)0xE000E200u)[i]) { /* NVIC_ISPR */
            irq |= DS_DIAG_IRQ_PENDING;
        }
    }
    DS_DIAG_APP_IRQ |= irq;

    /* A launcher may hand over with interrupts unmasked, SysTick running and
     * peripheral IRQs enabled and pending (the stock Daisy bootloader does
     * [measured]). This app has a 16-entry vector table and no handlers, so
     * mask everything, stop SysTick and disable and clear every NVIC line. */
    __asm__ volatile("cpsid i" : : : "memory");
    *(volatile uint32_t *)0xE000E010u = 0;        /* SYST_CSR */
    *(volatile uint32_t *)0xE000ED04u = 1u << 25; /* ICSR.PENDSTCLR */
    for (uint32_t i = 0; i < 8; i++) {
        ((volatile uint32_t *)0xE000E180u)[i] = 0xFFFFFFFFu; /* NVIC_ICER */
        ((volatile uint32_t *)0xE000E280u)[i] = 0xFFFFFFFFu; /* NVIC_ICPR */
    }
    __asm__ volatile("dsb\n\tisb" : : : "memory");

    while (d < &_edata) {
        *d++ = *s++;
    }
    for (d = &_sbss; d < &_ebss;) {
        *d++ = 0;
    }
    app_main();
    for (;;) {
    }
}

void Default_Handler(void)
{
    for (;;) {
    }
}

/* SysTick and every peripheral IRQ: silence the source and return. A
 * launcher can hand over with interrupts unmasked, SysTick running and IRQs
 * enabled and pending (the stock Daisy bootloader does [measured]), so one
 * of these may be taken before Reset_Handler's first instruction. */
void Quiet_Handler(void)
{
    uint32_t ipsr;

    __asm__ volatile("mrs %0, ipsr" : "=r"(ipsr));
    ipsr &= 0x1FFu;
    DS_DIAG_APP_IRQ |= DS_DIAG_IRQ_BASE | DS_DIAG_IRQ_EARLY; /* see Reset_Handler */
    if (ipsr == 15u) {
        *(volatile uint32_t *)0xE000E010u = 0;        /* SYST_CSR */
        *(volatile uint32_t *)0xE000ED04u = 1u << 25; /* ICSR.PENDSTCLR */
    } else if (ipsr >= 16u) {
        uint32_t irq = ipsr - 16u;
        ((volatile uint32_t *)0xE000E180u)[irq >> 5] = 1u << (irq & 31u);
        ((volatile uint32_t *)0xE000E280u)[irq >> 5] = 1u << (irq & 31u);
    }
    __asm__ volatile("dsb\n\tisb" : : : "memory");
}

/* 16 system entries plus the H750's 150 IRQs. */
#define H Default_Handler
#define Q Quiet_Handler
#define Q10 Q, Q, Q, Q, Q, Q, Q, Q, Q, Q
__attribute__((section(".isr_vector"), used)) void (*const g_pfnVectors[16 + 150])(void) = {
    (void (*)(void))0x20020000u, /* initial SP: top of DTCM */
    Reset_Handler, H, H, H, H, H, 0, 0, 0, 0, H, H, 0, H, Q,
    Q10, Q10, Q10, Q10, Q10, Q10, Q10, Q10, Q10, Q10, Q10, Q10, Q10, Q10, Q10,
};
