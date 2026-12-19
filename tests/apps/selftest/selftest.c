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
 * Check numbers (0 is a pass; the first failing check is reported):
 *   1 .data   2 .bss   3 compressible table   4 incompressible table
 *   5-7 ITCM functions (mixed)   8 zero-filled section (mixed)
 *   regions: 1 and 2 as above, then
 *   9 SRAM2 stored   10 SRAM3 lz4, ends at the last byte   11 DTCM stored
 *   12 ITCM big lz4, ends at the last byte   13 ITCM zero   14 DTCM zero
 *   15 SRAM2 zero   16 odd stored   17 odd lz4   18 odd zero
 */
#include <stdint.h>

#include "daisy_seed_diag.h"
#include "tables.h"
#ifdef LAYOUT_REGIONS
#include "regions.h"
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
