/* The stub core loop (docs/self-loading-image.md section 6).
 *
 * Entered from head.S with r0 = address of the SLI header, r1 = the
 * launcher's PRIMASK (restored just before the jump to the app, so the app
 * starts with interrupts as the launcher left them), and the stack set.
 * Never returns.
 */
#include "daisypack_stub.h"

#define SCB_VTOR (*(volatile u32 *)0xE000ED08u)

static u32 crc_region(u32 crc, u32 addr, u32 n)
{
    return dp_crc32(crc, (const u8 *)addr, n);
}

/* Copy or zero-fill; whole words when everything is aligned. */
static void fill(u32 dst, u32 src, u32 n, int zero)
{
    u8 *d = (u8 *)dst;
    const u8 *s = (const u8 *)src;

    if (((dst | src | n) & 3u) == 0) {
        u32 *dw = (u32 *)d;
        const u32 *sw = (const u32 *)s;
        for (n >>= 2; n; n--) {
            *dw++ = zero ? 0u : *sw++;
        }
        return;
    }
    while (n--) {
        *d++ = zero ? 0u : *s++;
    }
}

/* Returns 0 on success, else a failure reason. `work` is the decoder work
 * area (unused by the methods here); the asm keeps the relocated symbol
 * load alive so the scratch-symbol relocation is always exercised. */
static __attribute__((noinline)) u32 decode(const struct dp_row *r, u8 *work)
{
    __asm__ volatile("" : : "r"(work));
    switch (r->method) {
    case DP_METHOD_IN_PLACE:
        return 0;
    case DP_METHOD_STORED:
        if (r->src_size != r->size) {
            return DP_FAIL_DECODE;
        }
        fill(r->lma, r->src, r->size, 0);
        return 0;
    case DP_METHOD_LZ4:
        return dp_lz4((const u8 *)r->src, r->src_size, (u8 *)r->lma, r->size)
                   ? DP_FAIL_DECODE
                   : 0;
    case DP_METHOD_ZERO:
        fill(r->lma, 0, r->size, 1);
        return 0;
    default: /* includes 3 (deflate): not built into this stub */
        return DP_FAIL_METHOD;
    }
}

void daisypack_core(const struct dp_header *h, u32 primask)
    __attribute__((noreturn));
void daisypack_core(const struct dp_header *h, u32 primask)
{
    u32 reason;

    if (!daisypack_hook_entry()) {
        const struct dp_row *r;
        u32 i, crc, zero = 0;

        daisypack_hook_bringup();

        if (h->magic != DP_SLI_MAGIC) {
            daisypack_hook_failure(DP_FAIL_MAGIC);
        }
        if (h->version != DP_SLI_VERSION) {
            daisypack_hook_failure(DP_FAIL_VERSION);
        }
        if (h->header_size < DP_HEADER_MIN) {
            daisypack_hook_failure(DP_FAIL_HDR_SIZE);
        }
        if (h->seg_size < DP_ROW_MIN) {
            daisypack_hook_failure(DP_FAIL_SEG_SIZE);
        }

        /* table_crc: header with its own field read as 0, then the table */
        crc = crc_region(0, (u32)h, 32);
        crc = dp_crc32(crc, (const u8 *)&zero, 4);
        crc = crc_region(crc, (u32)h + 36, h->header_size - 36u);
        r = (const struct dp_row *)((u32)h + h->header_size);
        crc = crc_region(crc, (u32)r, (u32)h->seg_count * h->seg_size);
        if (crc != h->table_crc) {
            daisypack_hook_failure(DP_FAIL_TABLE_CRC);
        }

        for (i = h->seg_count; i; i--) {
            reason = decode(r, daisypack_work);
            if (reason) {
                daisypack_hook_failure(reason);
            }
            if ((r->flags & DP_ROW_FLAG_VERIFY) &&
                crc_region(0, r->lma, r->size) != r->crc) {
                daisypack_hook_failure(DP_FAIL_ROW_CRC);
            }
            r = (const struct dp_row *)((u32)r + h->seg_size);
        }

        __asm__ volatile("dsb\n\tisb" : : : "memory");
        daisypack_hook_handoff();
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
