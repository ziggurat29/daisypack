# The Daisy Seed stubs: one source, one ELF per variant. From the repo root:
#   make -C src/stubs/daisy-seed
#
# A variant is the host plus optional features, each a -D define for
# hooks.c and info.c (see hooks.c). Adding a feature (say DS_SDRAM) means
# adding its define to a variant's flags below and its code to hooks.c.
#
# The top level runs this Makefile again once per variant, with VARIANT set.

VARIANTS := daisy-seed-stock-bl daisy-seed-no-bl \
            daisy-seed-stock-bl-timing daisy-seed-no-bl-timing

ifndef VARIANT

.PHONY: all clean $(VARIANTS)
all: $(VARIANTS)

$(VARIANTS):
	$(MAKE) --no-print-directory VARIANT=$@ all

clean:
	rm -rf ../../../build/stubs/daisy-seed

else

HOST_FLAGS_daisy-seed-stock-bl         := -DDS_HOST_STOCK_BL
HOST_FLAGS_daisy-seed-no-bl            := -DDS_HOST_NO_BL
HOST_FLAGS_daisy-seed-stock-bl-timing  := -DDS_HOST_STOCK_BL -DDS_TIMING
HOST_FLAGS_daisy-seed-no-bl-timing     := -DDS_HOST_NO_BL -DDS_TIMING

STUB_NAME  := $(VARIANT)
STUB_SRCS  := hooks.c info.c
STUB_BUILD := ../../../build/stubs/daisy-seed/$(VARIANT)
STUB_EXTRA_CFLAGS := $(HOST_FLAGS_$(VARIANT))

include ../common/stub.mk

endif
