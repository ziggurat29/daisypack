/* The stub core loop (docs/self-loading-image.md section 6).
 *
 * Entered from head.S with r0 = address of the SLI header, r1 = the
 * launcher's PRIMASK (restored just before the jump to the app, so the app
 * starts with interrupts as the launcher left them), and the stack set.
 * Never returns.
 *
 * It owns the header checks, the table CRC, the row loop, the CRC verify and
 * the jump. Everything else is a component: the hooks and decoders are
 * reached through the four dispatch functions (daisypack_stub.h), which the
 * component `dispatch` provides as table walks, or the packer's linker
 * generates; any failure goes to daisypack_fail.
 */
#define DP_COMP_NAME "core"
#include "daisypack_comp.h"

#define SCB_VTOR (*(volatile u32 *)0xE000ED08u)

DP_COMP("version=2\n"
        "stack=16\n" /* -fstack-usage: daisypack_core 16 */
        "work=0\n"
        "leaves=VTOR set to the app's vector table, MSP and PRIMASK as the "
        "app expects\n"
        "state=vtor, msp\n"
        "desc=header checks, row loop, CRC checks, the jump to the app\n");

static u32 crc_region(u32 crc, u32 addr, u32 n)
{
    return dp_crc32(crc, (const u8 *)addr, n);
}

void daisypack_core(const struct dp_header *h, u32 primask)
    __attribute__((noreturn));
void daisypack_core(const struct dp_header *h, u32 primask)
{
    u32 reason;

    if (!dp_run_entry()) {
        const struct dp_row *r;
        u32 i, crc, zero = 0;

        dp_run_bringup();

        if (h->magic != DP_SLI_MAGIC) {
            daisypack_fail(DP_FAIL_MAGIC);
        }
        if (h->version != DP_SLI_VERSION) {
            daisypack_fail(DP_FAIL_VERSION);
        }
        if (h->header_size < DP_HEADER_MIN) {
            daisypack_fail(DP_FAIL_HDR_SIZE);
        }
        if (h->seg_size < DP_ROW_MIN) {
            daisypack_fail(DP_FAIL_SEG_SIZE);
        }

        /* table_crc: header with its own field read as 0, then the table */
        crc = crc_region(0, (u32)h, 32);
        crc = dp_crc32(crc, (const u8 *)&zero, 4);
        crc = crc_region(crc, (u32)h + 36, h->header_size - 36u);
        r = (const struct dp_row *)((u32)h + h->header_size);
        crc = crc_region(crc, (u32)r, (u32)h->seg_count * h->seg_size);
        if (crc != h->table_crc) {
            daisypack_fail(DP_FAIL_TABLE_CRC);
        }

        for (i = h->seg_count; i; i--) {
            /* daisypack_work is a scratch symbol: an R_ARM_ABS32 literal the
             * packer points at the placed work area */
            reason = dp_decode(r, daisypack_work);
            if (reason) {
                daisypack_fail(reason);
            }
            if ((r->flags & DP_ROW_FLAG_VERIFY) &&
                crc_region(0, r->lma, r->size) != r->crc) {
                daisypack_fail(DP_FAIL_ROW_CRC);
            }
            r = (const struct dp_row *)((u32)r + h->seg_size);
        }

        __asm__ volatile("dsb\n\tisb" : : : "memory");
        dp_run_handoff();
    }

    SCB_VTOR = h->app_vectors;
    __asm__ volatile("dsb\n\tisb\n\t"
                     "msr msp, %0\n\t"
                     "msr primask, %2\n\t"
                     "bx %1"
                     :
                     : "r"(*(const u32 *)h->app_vectors), "r"(h->app_reset),
                       "r"(primask)
                     : "memory");
    __builtin_unreachable();
}
