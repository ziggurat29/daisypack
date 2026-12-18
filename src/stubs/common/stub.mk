# Make fragment for a board's stub Makefile.
#
# Before including, set:
#   STUB_NAME   output base name, e.g. "template"
#   STUB_SRCS   the board's own .c/.S files (paths relative to the Makefile)
# Optional:
#   STUB_BUILD  build directory (default ../../../build/stubs/$(STUB_NAME))
#   STUB_EXTRA_CFLAGS  extra compiler flags (e.g. -D defines of a variant)
#
# Provides: $(STUB_BUILD)/$(STUB_NAME).elf (linked at 0), the variables
# STUB_OBJS, STUB_LDFLAGS and STUB_CC, and the targets "all" and "clean".

STUB_COMMON := $(patsubst %/,%,$(dir $(lastword $(MAKEFILE_LIST))))
STUB_BUILD  ?= ../../../build/stubs/$(STUB_NAME)
STUB_CC     ?= arm-none-eabi-gcc

STUB_COMMON_SRCS := core.c lz4.c crc32.c head.S
STUB_ALL_SRCS    := $(addprefix $(STUB_COMMON)/,$(STUB_COMMON_SRCS)) $(STUB_SRCS)
STUB_OBJS        := $(addprefix $(STUB_BUILD)/,$(addsuffix .o,$(notdir $(basename $(STUB_ALL_SRCS)))))

STUB_CFLAGS := -mcpu=cortex-m7 -mthumb -mfloat-abi=soft -Os -ffreestanding \
    -nostdlib -fno-builtin -fno-tree-loop-distribute-patterns \
    -ffunction-sections -fdata-sections -fno-unwind-tables \
    -fno-asynchronous-unwind-tables -fstack-usage -Wall -Wextra -Werror \
    -I$(STUB_COMMON) -MMD -MP

STUB_CFLAGS += $(STUB_EXTRA_CFLAGS)

# -q is --emit-relocs: the packer rebases the stub from those relocations.
STUB_LDFLAGS := -mcpu=cortex-m7 -mthumb -mfloat-abi=soft -nostdlib \
    -Wl,-q -Wl,--gc-sections -T $(STUB_COMMON)/stub.ld

vpath %.c $(STUB_COMMON) $(sort $(dir $(STUB_SRCS)))
vpath %.S $(STUB_COMMON) $(sort $(dir $(STUB_SRCS)))

.PHONY: all clean
all: $(STUB_BUILD)/$(STUB_NAME).elf

$(STUB_BUILD):
	mkdir -p $@

$(STUB_BUILD)/%.o: %.c | $(STUB_BUILD)
	$(STUB_CC) $(STUB_CFLAGS) -c $< -o $@

$(STUB_BUILD)/%.o: %.S | $(STUB_BUILD)
	$(STUB_CC) $(STUB_CFLAGS) -c $< -o $@

$(STUB_BUILD)/$(STUB_NAME).elf: $(STUB_OBJS) $(STUB_COMMON)/stub.ld
	$(STUB_CC) $(STUB_LDFLAGS) -Wl,-Map=$(STUB_BUILD)/$(STUB_NAME).map $(STUB_OBJS) -o $@
	arm-none-eabi-size $@

clean:
	rm -rf $(STUB_BUILD)

-include $(STUB_OBJS:.o=.d)
