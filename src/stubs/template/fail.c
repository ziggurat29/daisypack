/* Template failure component: the minimal generic stub. Copy and fill in per
 * board. Every other part of the stub is optional: add components that
 * register hooks (DP_HOOK_ENTRY, DP_HOOK_BRINGUP, DP_HOOK_HANDOFF) to bring up
 * clocks or external RAM, or to undo what the stub changed that the app
 * assumes is at reset values; see src/stubs/common/daisypack_comp.h. */
#define DP_COMP_NAME "template_fail"
#include "daisypack_comp.h"

DP_COMP("version=1\n"
        "provides=daisypack_fail\n"
        "stack=0\n"
        "work=0\n"
        "leaves=does not return\n"
        "desc=template failure: spin\n");

/* Show the failure however the board can; never return. */
void daisypack_fail(u32 reason)
{
    (void)reason;
    for (;;) {
    }
}
