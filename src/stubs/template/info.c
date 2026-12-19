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
     * daisypack_core (16) -> dp_decode (4) -> decode_lz4 (8) -> dp_lz4 (24) =
     * 52 bytes, and the template has no hooks. Plus 32 for a fault exception
     * frame, rounded up to 8. A board whose components use stack must raise
     * this to cover the deepest hook (called from daisypack_core, 16, through
     * the table dispatch, 8): the largest `stack` key among the components,
     * plus 24, plus 32. The packer's linker applies that rule itself. */
    .stack = 96,
    .work = {0},
    .id = "template",
};
