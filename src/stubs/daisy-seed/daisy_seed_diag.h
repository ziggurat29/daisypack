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
#define DS_DIAG_RESERVED_ADDR 0x38800FFCu /* reserved, 0 */
#define DS_DIAG_FAIL DS_REG32(DS_DIAG_FAIL_ADDR)
#define DS_DIAG_CYCLES DS_REG32(DS_DIAG_CYCLES_ADDR)
#define DS_DIAG_APP_RESULT DS_REG32(DS_DIAG_APP_ADDR)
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

/* DWT cycle counter */
#define DS_DEMCR 0xE000EDFCu
#define DS_DEMCR_TRCENA (1u << 24)
#define DS_DWT_CTRL 0xE0001000u
#define DS_DWT_CYCCNT 0xE0001004u
#define DS_DWT_LAR 0xE0001FB0u
#define DS_DWT_LAR_UNLOCK 0xC5ACCE55u

#endif
