/* Daisy Seed stubs: registers, the diagnostic words, and libDaisy's
 * boot_info. Shared by the stubs (hooks.c) and by test apps that read or
 * write the diagnostic words. Plain C, no other includes but <stdint.h>.
 *
 * The diagnostic words are a fixed contract with the hardware test runner,
 * which reads them back (e.g. with a debug probe) after a reset.
 */
#ifndef DAISY_SEED_DIAG_H
#define DAISY_SEED_DIAG_H

#include <stdint.h>

#define DS_REG32(a) (*(volatile uint32_t *)(a))

/* Backup SRAM (4 KB at 0x38800000) and the registers that unlock it. */
#define DS_BKPSRAM_BASE 0x38800000u
#define DS_RCC_AHB4ENR 0x580244E0u
#define DS_RCC_AHB4ENR_GPIOCEN (1u << 2)
#define DS_RCC_AHB4ENR_BKPRAMEN (1u << 28)
/* D2 SRAM1..3 clocks (0x30000000..), off after reset. */
#define DS_RCC_AHB2ENR 0x580244DCu
#define DS_RCC_AHB2ENR_D2SRAM_ALL (7u << 29)
#define DS_PWR_CR1 0x58024800u
#define DS_PWR_CR1_DBP (1u << 8)

/* libDaisy's boot_info: { u32 status; u32 data; u32 version; } at the base
 * of backup SRAM (src/sys/system.h). */
#define DS_BOOT_INFO_STATUS DS_REG32(DS_BKPSRAM_BASE + 0x0u)
#define DS_BOOT_INFO_DATA DS_REG32(DS_BKPSRAM_BASE + 0x4u)
#define DS_BOOT_INFO_VERSION DS_REG32(DS_BKPSRAM_BASE + 0x8u)
#define DS_BOOT_STATUS_INVALID 0x00000000u
#define DS_BOOT_STATUS_INF_TIMEOUT 0xB0074EFAu
#define DS_BOOT_VERSION_V6_1 3u

/* Diagnostic words, the top 16 bytes of backup SRAM. */
#define DS_DIAG_FAIL_ADDR 0x38800FF0u   /* stub failure hook: FAIL_BASE | reason */
#define DS_DIAG_CYCLES_ADDR 0x38800FF4u /* timing stubs: DWT cycles, entry to hand-off */
#define DS_DIAG_APP_ADDR 0x38800FF8u    /* selftest app: APP_PASS, or APP_FAIL_BASE | check */
#define DS_DIAG_APP_IRQ_ADDR 0x38800FFCu /* selftest app: IRQ_BASE | the interrupt state it was handed */
#define DS_DIAG_FAIL DS_REG32(DS_DIAG_FAIL_ADDR)
#define DS_DIAG_CYCLES DS_REG32(DS_DIAG_CYCLES_ADDR)
#define DS_DIAG_APP_RESULT DS_REG32(DS_DIAG_APP_ADDR)
#define DS_DIAG_APP_IRQ DS_REG32(DS_DIAG_APP_IRQ_ADDR)
/* DIAG_APP_IRQ: IRQ_BASE | bits. The bits are what the app found at its first
 * instruction (the stub's hand-off), or an exception taken before that. */
#define DS_DIAG_IRQ_BASE 0x1A000000u
#define DS_DIAG_IRQ_SYSTICK 0x1u /* SYST_CSR.ENABLE was set */
#define DS_DIAG_IRQ_ENABLED 0x2u /* some NVIC_ISER word was nonzero */
#define DS_DIAG_IRQ_PENDING 0x4u /* some NVIC_ISPR word was nonzero */
#define DS_DIAG_IRQ_EARLY 0x8u   /* an exception handler ran before Reset_Handler */
#define DS_DIAG_FAIL_BASE 0xFA110000u
#define DS_DIAG_APP_PASS 0x600DF00Du
#define DS_DIAG_APP_FAIL_BASE 0xBAD00000u

/* The user LED, PC7. */
#define DS_GPIOC_BASE 0x58020800u
#define DS_GPIOC_MODER DS_REG32(DS_GPIOC_BASE + 0x00u)
#define DS_GPIOC_BSRR DS_REG32(DS_GPIOC_BASE + 0x18u)
#define DS_LED_PIN 7u

/* System control */
#define DS_SCB_AIRCR 0xE000ED0Cu
#define DS_AIRCR_SYSRESETREQ 0x05FA0004u
#define DS_SCB_CPACR 0xE000ED88u
#define DS_CPACR_CP10_CP11_FULL (0xFu << 20)

/* L1 caches (experiment variants) */
#define DS_SCB_CCR 0xE000ED14u
#define DS_SCB_CCR_DC (1u << 16)
#define DS_SCB_CCR_IC (1u << 17)
#define DS_SCB_CCSIDR 0xE000ED80u
#define DS_SCB_CSSELR 0xE000ED84u
#define DS_SCB_ICIALLU 0xE000EF50u
#define DS_SCB_DCISW 0xE000EF60u
#define DS_SCB_DCCSW 0xE000EF6Cu
#define DS_SCB_DCCISW 0xE000EF74u
/* CCR as the launcher left it, for the restore at hand-off. */
#define DS_CACHE_CCR_SAVE DS_REG32(0x38800FECu)

/* Test variants (DS_SIM_LAUNCHER_CACHES): poison the first 128 KiB of AXI
 * SRAM, where the self-test and real apps load. */
#define DS_SIM_POISON_BASE 0x24000000u
#define DS_SIM_POISON_WORDS (0x20000u / 4u)
#define DS_SIM_POISON 0xDEADBEEFu

/* Probe (experiment variants): registers saved at stub entry, in order,
 * from DS_PROBE_ADDR. */
#define DS_PROBE_ADDR 0x38800F00u
#define DS_PROBE_REGS                                                         \
    {                                                                         \
        0x58024400u, /* RCC_CR */                                             \
        0x58024410u, /* RCC_CFGR (SWS: system clock source) */                \
        0x58024418u, /* RCC_D1CFGR (core and AHB prescalers) */               \
        0x58024428u, /* RCC_PLLCKSELR */                                      \
        0x5802442Cu, /* RCC_PLLCFGR */                                        \
        0x58024430u, /* RCC_PLL1DIVR */                                       \
        0x5802444Cu, /* RCC_D1CCIPR (QSPI kernel clock source) */             \
        0x52002000u, /* FLASH_ACR (wait states) */                            \
        0xE000ED14u, /* SCB_CCR (caches) */                                   \
        0xE000ED94u, /* MPU_CTRL */                                           \
        0x52005000u, /* QUADSPI_CR (prescaler) */                             \
        0x52005004u, /* QUADSPI_DCR */                                        \
        0x52005014u, /* QUADSPI_CCR (mode) */                                 \
        0x58024818u, /* PWR_D3CR (VOS) */                                     \
        0x58024434u, /* RCC_PLL1FRACR */                                      \
        0x58024438u, /* RCC_PLL2DIVR */                                       \
    }
#define DS_PROBE_COUNT 16u

/* DWT cycle counter */
#define DS_DEMCR 0xE000EDFCu
#define DS_DEMCR_TRCENA (1u << 24)
#define DS_DWT_CTRL 0xE0001000u
#define DS_DWT_CYCCNT 0xE0001004u
#define DS_DWT_LAR 0xE0001FB0u
#define DS_DWT_LAR_UNLOCK 0xC5ACCE55u

#endif
