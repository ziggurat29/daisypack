# Make fragment for a board's stub Makefile, for a stub built from a list of
# source files (components) linked together by ld. A board with several
# variants may instead build its components once and link lists of them: see
# src/stubs/daisy-seed/Makefile, which uses stub-flags.mk alone.
#
# Before including, set:
#   STUB_NAME   output base name, e.g. "template"
#   STUB_SRCS   the board's own .c/.S files (paths relative to the Makefile)
# Optional:
#   STUB_BUILD  build directory (default ../../../build/stubs/$(STUB_NAME))
#   STUB_EXTRA_CFLAGS  extra compiler flags
#
# Provides: $(STUB_BUILD)/$(STUB_NAME).elf (linked at 0), the variables
# STUB_OBJS, STUB_LDFLAGS and STUB_CC, and the targets "all" and "clean".

include $(dir $(lastword $(MAKEFILE_LIST)))stub-flags.mk

STUB_BUILD  ?= ../../../build/stubs/$(STUB_NAME)

STUB_ALL_SRCS    := $(addprefix $(STUB_COMMON)/,$(STUB_COMMON_SRCS)) $(STUB_SRCS)
STUB_OBJS        := $(addprefix $(STUB_BUILD)/,$(addsuffix .o,$(notdir $(basename $(STUB_ALL_SRCS)))))

STUB_CFLAGS += $(STUB_EXTRA_CFLAGS)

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
