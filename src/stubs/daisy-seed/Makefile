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

# Experiment variants: built only by "make experiments", named by no profile.
# For measurements with pack --stub (see NOTES.md).
EXPERIMENTS := daisy-seed-stock-bl-probe daisy-seed-stock-bl-ic \
               daisy-seed-stock-bl-icdc daisy-seed-no-bl-probe \
               daisy-seed-no-bl-ic daisy-seed-no-bl-icdc \
               daisy-seed-stock-bl-simlc daisy-seed-no-bl-simlc \
               daisy-seed-stock-bl-icdc-simlc daisy-seed-no-bl-simlc-nomaint

ifndef VARIANT

.PHONY: all clean experiments $(VARIANTS) $(EXPERIMENTS)
all: $(VARIANTS)
experiments: $(EXPERIMENTS)

$(VARIANTS) $(EXPERIMENTS):
	$(MAKE) --no-print-directory VARIANT=$@ all

clean:
	rm -rf ../../../build/stubs/daisy-seed

else

HOST_FLAGS_daisy-seed-stock-bl         := -DDS_HOST_STOCK_BL
HOST_FLAGS_daisy-seed-no-bl            := -DDS_HOST_NO_BL
HOST_FLAGS_daisy-seed-stock-bl-timing  := -DDS_HOST_STOCK_BL -DDS_TIMING
HOST_FLAGS_daisy-seed-no-bl-timing     := -DDS_HOST_NO_BL -DDS_TIMING
HOST_FLAGS_daisy-seed-stock-bl-probe   := -DDS_HOST_STOCK_BL -DDS_TIMING -DDS_PROBE
HOST_FLAGS_daisy-seed-stock-bl-ic      := -DDS_HOST_STOCK_BL -DDS_TIMING -DDS_ICACHE
HOST_FLAGS_daisy-seed-stock-bl-icdc    := -DDS_HOST_STOCK_BL -DDS_TIMING -DDS_ICACHE -DDS_DCACHE
HOST_FLAGS_daisy-seed-no-bl-probe      := -DDS_HOST_NO_BL -DDS_TIMING -DDS_PROBE
HOST_FLAGS_daisy-seed-no-bl-ic         := -DDS_HOST_NO_BL -DDS_TIMING -DDS_ICACHE
HOST_FLAGS_daisy-seed-no-bl-icdc       := -DDS_HOST_NO_BL -DDS_TIMING -DDS_ICACHE -DDS_DCACHE
# launcher-left-caches-on tests (simlc), and a negative control
HOST_FLAGS_daisy-seed-stock-bl-simlc   := -DDS_HOST_STOCK_BL -DDS_TIMING -DDS_SIM_LAUNCHER_CACHES
HOST_FLAGS_daisy-seed-no-bl-simlc      := -DDS_HOST_NO_BL -DDS_TIMING -DDS_SIM_LAUNCHER_CACHES
HOST_FLAGS_daisy-seed-stock-bl-icdc-simlc := -DDS_HOST_STOCK_BL -DDS_TIMING -DDS_ICACHE -DDS_DCACHE -DDS_SIM_LAUNCHER_CACHES
HOST_FLAGS_daisy-seed-no-bl-simlc-nomaint := -DDS_HOST_NO_BL -DDS_TIMING -DDS_SIM_LAUNCHER_CACHES -DDS_TEST_SKIP_HANDOFF_MAINT

STUB_NAME  := $(VARIANT)
STUB_SRCS  := hooks.c info.c
STUB_BUILD := ../../../build/stubs/daisy-seed/$(VARIANT)
STUB_EXTRA_CFLAGS := $(HOST_FLAGS_$(VARIANT))

include ../common/stub.mk

endif
