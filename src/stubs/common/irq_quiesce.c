/* The `quiesce` interrupt policy (design 13.6): at the hand-off, stop the
 * interrupt sources the launcher may have left live, so the app does not take
 * an exception before it has set up its vector table and handlers.
 *
 * Architectural Cortex-M (ARMv7-M), so any platform can use it. SysTick is
 * stopped and its pending bit cleared; a pending PendSV is cleared; every
 * NVIC line is disabled and its pending bit cleared (the line count comes
 * from ICTR, so no more words are touched than the chip has). It does not
 * touch PRIMASK: the core restores the launcher's, as in every stub.
 *
 * Not in any prebuilt variant; a stub gets it from the policy `irq =
 * "quiesce"` (profile [handoff] or app [stub]) or from --stub-add. */
#define DP_COMP_NAME "irq_quiesce"
#include "daisypack_comp.h"

DP_COMP("version=1\n"
        "stack=0\n" /* a leaf */
        "work=0\n"
        "leaves=SysTick stopped, every NVIC line disabled and cleared, "
        "SysTick and PendSV pending cleared\n"
        "state=irq-quiet\n"
        "desc=stop SysTick and disable and clear every NVIC line at the "
        "hand-off\n");

/* The registers, as word indexes from the System Control Space base, so the
 * compiler keeps one base register (size matters: this is for a stub). */
#define SCS ((volatile u32 *)0xE000E000u)
#define SCS_ICTR 1              /* 0xE000E004 */
#define SCS_SYST_CSR 4          /* 0xE000E010 */
#define SCS_NVIC_ICER 0x60      /* 0xE000E180 */
#define SCS_NVIC_ICPR 0xA0      /* 0xE000E280 */
#define SCS_ICSR 0x341          /* 0xE000ED04 */

#define ICSR_PENDSVCLR (1u << 27)
#define ICSR_PENDSTCLR (1u << 25)

static void irq_quiesce(void)
{
    volatile u32 *p = SCS;
    p[SCS_SYST_CSR] = 0;
    p[SCS_ICSR] = ICSR_PENDSVCLR | ICSR_PENDSTCLR;
    /* INTLINESNUM (ICTR[3:0]): 32 lines per word, words - 1, at most 15 */
    u32 n = p[SCS_ICTR] & 0xFu;
    do {
        p[SCS_NVIC_ICER + n] = ~0u;
        p[SCS_NVIC_ICPR + n] = ~0u;
    } while (n--);
    __asm__ volatile("dsb\n\tisb" : : : "memory");
}

/* After the other ordinary work, before the timing capture and the cache
 * maintenance (which stays last). */
DP_HOOK_HANDOFF(DP_ORD_HANDOFF_IRQ, irq_quiesce);
