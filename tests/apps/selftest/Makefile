# The self-test app, six ELFs: selftest-<layout>-<profile>.elf. From the repo
# root, in the same container as the stubs:
#   make -C tests/apps/selftest
# Outputs go to build/apps/selftest/. Pack them with the matching
# <layout>-<profile>.toml next to this Makefile.

OUT := ../../../build/apps/selftest
CC  := arm-none-eabi-gcc

LAYOUTS  := ram mixed regions
PROFILES := stock-bl no-bl
XIP_BASE_stock-bl := 0x90040000
XIP_BASE_no-bl    := 0x08000000

CFLAGS := -mcpu=cortex-m7 -mthumb -mfloat-abi=soft -Os -ffreestanding \
    -nostdlib -fno-builtin -fno-tree-loop-distribute-patterns -Wall -Wextra \
    -Werror -I../../../src/stubs/daisy-seed -I$(OUT)/gen -MMD -MP
LDFLAGS := -mcpu=cortex-m7 -mthumb -nostdlib -Wl,--gc-sections \
    -Wl,--no-warn-rwx-segments -Wl,-L$(OUT)/gen

# Objects a layout links besides its own and tables.o
EXTRA_regions := $(OUT)/gen/regions.o

ELFS := $(foreach l,$(LAYOUTS),$(foreach p,$(PROFILES),$(OUT)/selftest-$(l)-$(p).elf))

.PHONY: all clean
all: $(ELFS)

GEN := $(OUT)/gen/tables.c $(OUT)/gen/tables.h $(OUT)/gen/regions.c \
    $(OUT)/gen/regions.h $(OUT)/gen/regions_syms.ld
$(GEN): gen_tables.py
	mkdir -p $(OUT)/gen
	python3 gen_tables.py $(OUT)/gen

$(OUT)/gen/%.o: $(OUT)/gen/%.c
	$(CC) $(CFLAGS) -c $< -o $@

$(OUT)/selftest-ram.o: selftest.c $(OUT)/gen/tables.h
	$(CC) $(CFLAGS) -c $< -o $@

$(OUT)/selftest-mixed.o: selftest.c $(OUT)/gen/tables.h
	$(CC) $(CFLAGS) -DLAYOUT_MIXED -c $< -o $@

$(OUT)/selftest-regions.o: selftest.c $(OUT)/gen/tables.h $(OUT)/gen/regions.h
	$(CC) $(CFLAGS) -DLAYOUT_REGIONS -c $< -o $@

define LINK
$(OUT)/selftest-$(1)-$(2).elf: $(OUT)/selftest-$(1).o $(OUT)/gen/tables.o $(EXTRA_$(1)) $(1).ld $(OUT)/gen/regions_syms.ld
	$(CC) $(LDFLAGS) -Wl,--defsym,XIP_BASE=$(XIP_BASE_$(2)) \
	    -Wl,-Map=$(OUT)/selftest-$(1)-$(2).map -T $(1).ld \
	    $(OUT)/selftest-$(1).o $(OUT)/gen/tables.o $(EXTRA_$(1)) -o $$@
	arm-none-eabi-size $$@
endef
$(foreach l,$(LAYOUTS),$(foreach p,$(PROFILES),$(eval $(call LINK,$(l),$(p)))))

clean:
	rm -rf $(OUT)

-include $(OUT)/selftest-ram.d $(OUT)/selftest-mixed.d \
    $(OUT)/selftest-regions.d $(OUT)/gen/tables.d $(OUT)/gen/regions.d
