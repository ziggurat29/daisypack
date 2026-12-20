# Compiler and linker flags for a daisypack stub, shared by stub.mk (one stub
# built from a source list) and a board Makefile that builds components once
# into an archive (src/stubs/daisy-seed/Makefile).
#
# Provides: STUB_COMMON (the directory of this file), STUB_CC, STUB_AR,
# STUB_CFLAGS, STUB_LDFLAGS, STUB_COMMON_SRCS (the components every stub has).

STUB_COMMON := $(patsubst %/,%,$(dir $(lastword $(MAKEFILE_LIST))))
STUB_CC     ?= arm-none-eabi-gcc
STUB_AR     ?= arm-none-eabi-ar

# The generic components: the head, the core, and what the core calls. A
# stub also needs a component that defines daisypack_fail, and any hooks and
# further decoders it wants. `dispatch` is the table-walking dispatch an
# ld-built stub uses (the packer's own linker generates its own instead).
STUB_COMMON_SRCS := head.S core.c crc32.c fill.c dec_stored.c dec_zero.c \
    dec_lz4.c dispatch.c

# Common components a stub may add to its list, but which are not in every
# stub (a board that builds a component archive compiles them too).
STUB_OPTIONAL_SRCS := dec_deflate.c dec_deflate_tab.c irq_quiesce.c

STUB_CFLAGS := -mcpu=cortex-m7 -mthumb -mfloat-abi=soft -Os -ffreestanding \
    -nostdlib -fno-builtin -fno-tree-loop-distribute-patterns \
    -ffunction-sections -fdata-sections -fno-unwind-tables \
    -fno-asynchronous-unwind-tables -fstack-usage -Wall -Wextra -Werror \
    -I$(STUB_COMMON) -MMD -MP

# -q is --emit-relocs: the packer rebases the stub from those relocations.
STUB_LDFLAGS := -mcpu=cortex-m7 -mthumb -mfloat-abi=soft -nostdlib \
    -Wl,-q -Wl,--gc-sections -T $(STUB_COMMON)/stub.ld
