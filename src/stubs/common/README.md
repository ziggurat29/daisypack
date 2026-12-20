# stubs/common: the stub SDK

This directory is shared by every board's stub. Nothing here may refer to a
particular board. See `docs/stub-authoring.md`.

| File | Purpose |
|---|---|
| `daisypack_stub.h` | SLI header and row structs (they match the packer's `HEADER_FMT` and `ROW_FMT`), method ids, failure reasons, the hook-table and decoder types, `daisypack_fail`, and the `.daisypack.info` struct |
| `daisypack_comp.h` | the component SDK: metadata macro `DP_COMP`, hook and decoder registration (`DP_HOOK_ENTRY`, `DP_HOOK_BRINGUP`, `DP_HOOK_HANDOFF`, `DP_DECODER`), the sort-key constants `DP_ORD_*` |
| `head.S` | the stub head and reset entry `daisypack_entry` (`format.md` section 1): masks interrupts, sets MSP to `daisypack_stack_top`, and calls the core with r0 = header address |
| `core.c` | the stub behaviour of design section 6: header checks, row loop, CRC checks and the jump; reaches the hooks and decoders through the four dispatch functions |
| `dispatch.c` | the dispatch functions `dp_run_entry`, `dp_run_bringup`, `dp_run_handoff`, `dp_decode` as table walks (`role=dispatch`): what an `ld`-built stub uses; the packer's linker generates them instead |
| `crc32.c` | zlib-compatible CRC-32 with a 16-entry nibble table, `dp_crc32()` |
| `fill.c` | `dp_fill()`, copy or zero-fill (word at a time when aligned) |
| `dec_stored.c`, `dec_zero.c`, `dec_lz4.c` | the decoders for methods 1, 4 and 2; `dp_lz4()` is bounds-safe and accepts exactly what the packer's reference decoder accepts |
| `irq_quiesce.c` | the `quiesce` interrupt policy (an optional component, in no stub unless asked for): stops SysTick and disables and clears every NVIC line at the hand-off, for any Cortex-M |
| `stub.ld` | linker-script template: linked at 0 (or `DAISYPACK_BASE`), one loadable segment, scratch symbols, the hook and decoder tables; discards `.daisypack.comp` |
| `stub-flags.mk` | compiler and linker flags, and the list of generic components |
| `stub.mk` | make fragment for a board whose stub is one source list: flags, rules, and `--emit-relocs` (`../template/` uses it); `../daisy-seed/Makefile` instead builds the components once into an archive and links lists of them |

A stub is a set of components (one object each). There are two ways to link
one. The packer's is the default and the one that ships; `ld` is the reference
it is tested against, and the override (`pack --stub PREBUILT.elf`):

- **By `ld`**, with `stub.ld`, plus one `struct daisypack_info` in the section
  `.daisypack.info` (the board's `info.c`). The generic components above are
  always present; a board adds one that defines `daisypack_fail`, and any
  hooks it needs. The template in `../template/` is the smallest example.
- **By the packer**, at pack time, from an archive of the components
  (`pack --stub-library LIB.a`, or a profile's `stub_library`). It selects
  what the profile and the image need, lays the stub out, applies the
  relocations and writes the info itself; no ARM toolchain at pack time. With
  the same components and `--stub-table --stub-all-decoders --stub-ld-order`
  its output is byte-identical to `ld`'s (a host test checks every Daisy
  Seed variant). By default it makes three offline decisions that `ld`
  cannot: it generates the dispatch as straight-line code (no tables, no
  `dispatch.c`), keeps only the decoders of the methods the rows use, and
  orders sections to waste the least alignment padding. An image with no rows
  at all gets no stub: the packer writes the app unchanged.

`daisypack check-library LIB.a` checks a whole library statically (below),
with no configuration linked; the Daisy Seed Makefile runs it on every
archive build.

## Components

A component is a `.c` file that defines `DP_COMP_NAME` and includes
`daisypack_comp.h`. It carries its own metadata and registers its hooks:

    #define DP_COMP_NAME "ds_d2sram_clock"
    #include "ds_comp.h"
    DP_COMP("version=1\n" "stack=0\n" "work=0\n" "leaves=...\n" "desc=...\n");
    static void d2sram_clock(void) { ... }
    DP_HOOK_BRINGUP(DP_ORD_BRINGUP_WORK, d2sram_clock);

**Hooks and dispatch.** The core calls four functions, `dp_run_entry`,
`dp_run_bringup`, `dp_run_handoff` and `dp_decode`. Each phase's hooks are
ordered by their section names

    .daisypack.fn.<phase>.<order5>.<component name>

(the idiom of `.init_array.NNNNN`), so link order does not matter. In an
`ld`-built stub, `stub.ld` collects them into the 0-terminated tables
`dp_entry_fns`, `dp_bringup_fns` and `dp_handoff_fns`, and `dispatch.c` walks
them. The packer's linker instead generates each dispatch function: a phase
with no hooks binds to a `return 0`, a phase with one hook binds straight to
it, and a phase with more is a push, a `bl` per hook, a pop. An entry hook
returns `u32`; if one returns nonzero the load is skipped, and the remaining
entry hooks, the bring-up, the load and the hand-off do not run. Bring-up and
hand-off hooks return `void`. Decoders are `{method, fn}` pairs in the
sections `.daisypack.dec.<method2digits>` (the table `dp_decoders`, or a
generated compare-and-branch chain); an unknown id fails with
`DP_FAIL_METHOD`. Method 0, in place, needs no decoder.

**Sort keys**, five digits. Within one library no two components may share
a (phase, order) unless they are alternatives of each other: the order is
stated, never left to the component names (check-library).

| Phase | Key | Use |
|---|---|---|
| entry | 00100 | capture state: a simulated launcher (00100), then a probe (00110) |
| entry | 00200 | cache enable |
| entry | 00500 | ordinary work |
| entry | 00900 | timing start |
| bringup | 00500 | ordinary work |
| handoff | 00500 | ordinary work (and 00510, ... for more than one) |
| handoff | 00800 | interrupt quiesce (`irq_quiesce`), after the ordinary work |
| handoff | 00900 | timing capture, near the end |
| handoff | 99999 | **reserved for the cache maintenance, which must be last**: only the core's barrier and jump follow it, so no earlier hook's write can be left dirty in a D-cache |

**Metadata.** The `DP_COMP` macro (and each `DP_HOOK_*`/`DP_DECODER`) puts
newline-separated `key=value` lines in the non-loaded section
`.daisypack.comp`, as NUL-terminated records; `stub.ld` discards it from the
linked stub, and a stub builder reads it from the components' `.o` files. The
keys are `name`, `version`, `phase`, `order`, `method`, `provides`, `default`,
`requires`, `stack`, `work`, `params`, `leaves`, `state`, `desc`, `role` and
`alt_decoder`; each is described in `daisypack_comp.h`. `state` is an
optional comma list of tags (`^[a-z0-9][a-z0-9-]*$`) naming state the app
inherits from the stub, for example `state=fpu`; `leaves` stays free text.
The packer checks the app's `needs` against these tags. `stack` is derived from `-fstack-usage`: the
frame of the component's function plus the deepest chain of frames below it.

**Roles.** `role=cache-maintenance` marks the hand-off cache maintenance:
only it may use hand-off order 99999, and the packer's linker refuses a stub
without it unless given `--unsafe-no-cache-maintenance` (and then says so in
capitals in the report and the output's record). `role=dispatch` marks
`dispatch.c`, which the packer's linker replaces with generated code.

**Alternatives.** A symbol may be defined by more than one component only if
every definer lists it in `provides` and at most one also lists it in
`default` (a group with no default is allowed when the platform must choose,
as with `daisypack_fail`). A stub takes one definer of each group; `ld`
refuses a list that takes two, and so does the packer's linker. When the
packer's linker needs a symbol, it takes the sole definer, else the one the
list names, else the group's default, else it fails naming every candidate.

**Parameters.** A parameter is a `const volatile u32` in `.rodata` with a
default value, listed in the `params` key, so that the packer can patch it in
the finished stub (`--stub-param NAME=VALUE`, a profile's or app config's
`[stub.params]`). An `ld`-built variant that wants another default compiles
the component privately with `-DDP_PARAM_<name>=<value>`. Use a parameter
only for a decision that really is the app's to make after the component is
built (the Daisy `ds_cache_enable` has two, which caches to turn on): each
one costs a literal word and the code to load it. A decision that is fixed
by the hardware (the Daisy Seed's user LED) is a compile-time constant, so
the compiler folds it; another board gets another component.

**check-library.** `daisypack check-library LIB.a` reports, and exits 1 on:
a member with no parseable record, or with unknown keys, writable data or a
relocation the linker does not support; a multiply defined symbol that some
definer does not declare in `provides`; a `provides` the component does not
define; a group with more than one default; `requires` naming a component
not in the library; two components sharing a (phase, order) that are not
alternatives; hand-off 99999 used by anything but `role=cache-maintenance`
(or that role without it); a parameter that is not a 4-byte `.rodata`
global; two decoders for one method; and no `head` or `core`.

## Failure reasons

Passed to `daisypack_fail(reason)`:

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

The decode chain is `daisypack_core` -> `dp_decode` -> `decode_lz4` ->
`dp_lz4`: 16 + 4 + 8 + 24 = 52 bytes by `-fstack-usage`. Hooks are called
from `daisypack_core` through the dispatch (8 bytes for `dispatch.c` or a
generated phase with several hooks; 0 when it binds straight to the hook),
and `daisypack_fail` directly, so a component whose `stack` key is `N` needs
`16 + 8 + N`. The info's `stack` covers the largest, plus 32 for a fault
exception frame. The packer's linker computes it by that rule: core +
dispatch frame + the largest `stack` key of the other components + 32,
rounded up to 8 (the decoders' keys include their helpers, so the decode
chain is covered too); the report shows the sum.
