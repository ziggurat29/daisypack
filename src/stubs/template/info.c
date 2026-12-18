/* The stub's self-description, read by the packer (not loaded). */
#include "daisypack_stub.h"

#define METHODS ((1u << DP_METHOD_IN_PLACE) | (1u << DP_METHOD_STORED) | \
                 (1u << DP_METHOD_LZ4) | (1u << DP_METHOD_ZERO))

__attribute__((section(".daisypack.info"), used))
const struct daisypack_info daisypack_info = {
    .magic = DP_INFO_MAGIC,
    .abi = DP_INFO_ABI,
    .size = sizeof(struct daisypack_info),
    .methods = METHODS,
    /* From the -fstack-usage (.su) files: the deepest chain is
     * daisypack_core (16) -> decode (8) -> dp_lz4 (24) = 48 bytes, and the
     * template hooks use none. Plus 32 for a fault exception frame, rounded
     * up to 8. A board whose hooks use stack must raise this to cover the
     * deepest hook (hooks are called from daisypack_core, at depth 16). */
    .stack = 96,
    .work = {0},
    .id = "template",
};
