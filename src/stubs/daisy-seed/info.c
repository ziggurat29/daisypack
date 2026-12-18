/* The Daisy Seed stubs' self-description, read by the packer (not loaded). */
#include "daisypack_stub.h"

#ifdef DS_HOST_STOCK_BL
#define ID_HOST "daisy-seed-stock-bl"
#else
#define ID_HOST "daisy-seed-no-bl"
#endif
#ifdef DS_TIMING
#define ID_TIMING "-timing"
#else
#define ID_TIMING ""
#endif

#define METHODS ((1u << DP_METHOD_IN_PLACE) | (1u << DP_METHOD_STORED) | \
                 (1u << DP_METHOD_LZ4) | (1u << DP_METHOD_ZERO))

__attribute__((section(".daisypack.info"), used))
const struct daisypack_info daisypack_info = {
    .magic = DP_INFO_MAGIC,
    .abi = DP_INFO_ABI,
    .size = sizeof(struct daisypack_info),
    .methods = METHODS,
    /* From the -fstack-usage (.su) files. The deepest decode chain is
     * daisypack_core (16) -> decode (8) -> dp_lz4 (24) = 48 bytes. The hooks
     * are called from daisypack_core, at depth 16, and use at most 8 (the
     * failure and hand-off hooks), so the decode chain is the deepest.
     * Plus 32 for a fault exception frame, rounded up to 8. */
    .stack = 96,
    .work = {0},
    .id = ID_HOST ID_TIMING,
};
