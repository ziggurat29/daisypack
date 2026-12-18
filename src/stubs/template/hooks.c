/* Template hooks: the minimal generic stub. Copy and fill in per board. */
#include "daisypack_stub.h"

/* Nonzero: the image is already loaded; skip straight to the hand-off. */
__attribute__((noinline, used)) u32 daisypack_hook_entry(void)
{
    return 0;
}

/* Bring up whatever the load destinations need (external RAM, clocks). */
__attribute__((noinline, used)) void daisypack_hook_bringup(void)
{
}

/* Undo what the stub changed that the app assumes is at reset values. */
__attribute__((noinline, used)) void daisypack_hook_handoff(void)
{
}

/* Show the failure however the board can; never return. */
__attribute__((noinline, used, noreturn)) void daisypack_hook_failure(u32 reason)
{
    (void)reason;
    for (;;) {
    }
}
