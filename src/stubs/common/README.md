# stubs/common: the stub SDK

This directory is shared by every board's stub. Nothing here may refer to a
particular board. See `docs/stub-authoring.md`.

| File | Purpose |
|---|---|
| `daisypack_stub.h` | SLI header and row structs (they match the packer's `HEADER_FMT` and `ROW_FMT`), method ids, failure reasons, the hook prototypes, and the `.daisypack.info` struct |
| `head.S` | the stub head and reset entry `daisypack_entry` (`format.md` section 1): masks interrupts, sets MSP to `daisypack_stack_top`, and calls the core with r0 = header address |
| `core.c` | the stub behaviour of design section 6 |
| `lz4.c` | the LZ4 block decoder, `dp_lz4()`: bounds-safe, accepts exactly what the packer's reference decoder accepts |
| `crc32.c` | zlib-compatible CRC-32 with a 16-entry nibble table, `dp_crc32()` |
| `stub.ld` | linker-script template: linked at 0 (or `DAISYPACK_BASE`), one loadable segment, scratch symbols |
| `stub.mk` | make fragment a board's Makefile includes: flags, rules, and `--emit-relocs` |

A board supplies the four hooks (`daisypack_hook_entry`, `_bringup`,
`_handoff`, `_failure`) and one `struct daisypack_info` in the section
`.daisypack.info`. The template in `../template/` is the smallest example.

## Failure reasons

Passed to `daisypack_hook_failure(reason)`:

| Code | Name | Meaning |
|---|---|---|
| 1 | `DP_FAIL_MAGIC` | header magic is not `SLI1` |
| 2 | `DP_FAIL_VERSION` | header version is not 1 |
| 3 | `DP_FAIL_HDR_SIZE` | `header_size` < 36 |
| 4 | `DP_FAIL_SEG_SIZE` | `seg_size` < 24 |
| 5 | `DP_FAIL_TABLE_CRC` | header and table CRC mismatch |
| 6 | `DP_FAIL_METHOD` | unknown or unsupported method id |
| 7 | `DP_FAIL_DECODE` | malformed payload, or it does not decode to exactly `size` bytes |
| 8 | `DP_FAIL_ROW_CRC` | a verify-flagged row's CRC mismatched |

## Stack

The stub's own deepest call chain is `daisypack_core` -> `decode` ->
`dp_lz4`. The `-fstack-usage` figures are 16 + 8 + 24 = 48 bytes. A board's
hooks are called from `daisypack_core`, so a hook that needs `N` bytes
raises the worst case to at least `16 + N`. The `stack` field in the
board's info must cover the total.
