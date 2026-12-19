/* The Daisy Seed stubs' self-description, read by the packer (not loaded).
 * The Makefile compiles it once per variant, with DS_STUB_ID the variant name
 * (the provenance string). */
#include "daisypack_stub.h"

#ifndef DS_STUB_ID
#error "define DS_STUB_ID to the variant's name"
#endif

#define METHODS ((1u << DP_METHOD_IN_PLACE) | (1u << DP_METHOD_STORED) | \
                 (1u << DP_METHOD_LZ4) | (1u << DP_METHOD_ZERO))

__attribute__((section(".daisypack.info"), used))
const struct daisypack_info daisypack_info = {
    .magic = DP_INFO_MAGIC,
    .abi = DP_INFO_ABI,
    .size = sizeof(struct daisypack_info),
    .methods = METHODS,
    /* From the -fstack-usage (.su) files, and the components' `stack` keys.
     * The hooks are called from daisypack_core (16) through the table
     * dispatch (dp_run_entry 8) and use at most 32 (the cache hooks): 56
     * bytes, the deepest chain. The decode path is daisypack_core (16) ->
     * dp_decode (4) -> decode_lz4 (8) -> dp_lz4 (24) = 52; the failure path
     * 16 + 24 = 40. Plus 32 for a fault exception frame: 88. The packer's
     * linker computes the same 88 by rule (core + dispatch + deepest
     * component + 32); 96 is kept here as 8 bytes of slack. */
    .stack = 96,
    .work = {0},
    .id = DS_STUB_ID,
};
