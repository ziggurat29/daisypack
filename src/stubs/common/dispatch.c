/* Table dispatch: the four functions the core calls (daisypack_stub.h),
 * walking the 0-terminated tables that stub.ld builds from the components'
 * hook and decoder sections. This is what an ld-built stub uses. The
 * packer's own linker leaves this component out and generates the same four
 * functions as straight-line code for the hooks and decoders it selected
 * (role=dispatch says so), so a packed stub carries no tables. */
#define DP_COMP_NAME "dispatch"
#include "daisypack_comp.h"

DP_COMP("version=1\n"
        "role=dispatch\n"
        "stack=8\n" /* -fstack-usage: dp_run_entry 8, the others less */
        "work=0\n"
        "leaves=nothing\n"
        "desc=hook and decoder dispatch by table walk (ld-built stubs)\n");

static void run_hooks(const dp_fn *t)
{
    for (; *t; t++) {
        (*t)();
    }
}

u32 dp_run_entry(void)
{
    const dp_entry_fn *t;

    for (t = dp_entry_fns; *t; t++) {
        if ((*t)()) {
            return 1;
        }
    }
    return 0;
}

void dp_run_bringup(void)
{
    run_hooks(dp_bringup_fns);
}

void dp_run_handoff(void)
{
    run_hooks(dp_handoff_fns);
}

u32 dp_decode(const struct dp_row *r, u8 *work)
{
    const struct dp_decoder *d;

    if (r->method == DP_METHOD_IN_PLACE) {
        return 0;
    }
    for (d = dp_decoders; d->method; d++) {
        if (d->method == r->method) {
            return d->fn(r, work);
        }
    }
    return DP_FAIL_METHOD; /* includes 3 (deflate) unless a component adds it */
}
