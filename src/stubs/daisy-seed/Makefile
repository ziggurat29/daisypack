# The Daisy Seed stubs. From the repo root:
#   make -C src/stubs/daisy-seed               the archive, and the four
#                                              shipped variants
#   make -C src/stubs/daisy-seed experiments   the experiment variants
#
# Every component (src/stubs/common/*.c, components/*.c) is compiled once,
# into build/stubs/daisy-seed/obj/, and archived as
# build/stubs/daisy-seed/daisy-seed.a (the platform kit; the objects carry
# their own metadata, see daisypack_comp.h). The archive is checked with
# `daisypack check-library` as soon as it is built, so a collision between
# components is found without linking every configuration.
#
# The packer links stubs from the archive itself (pack --stub-library). The
# variants here are the reference: each is a named component list
# (variants.mk, which the host tests read too), linked by plain ld with
# stub.ld into build/stubs/daisy-seed/<variant>/<variant>.elf. A variant is a
# list of components: in or out, no #ifdef feature selection.

include ../common/stub-flags.mk
include variants.mk

BUILD   := ../../../build/stubs/daisy-seed
OBJDIR  := $(BUILD)/obj
ARCHIVE := $(BUILD)/daisy-seed.a
PYTHON  ?= python3
DAISYPACK := ../../tool/daisypack.py

STUB_CFLAGS += -I. -Icomponents

# ---------------------------------------------------------------------------
# Components

COMMON_COMPS := $(basename $(STUB_COMMON_SRCS) $(STUB_OPTIONAL_SRCS))
DS_COMPS := ds_bkp ds_d2sram_clock ds_cache_util ds_cache_handoff ds_ccr_now \
            ds_cache_enable ds_boot_info ds_fpu_enable ds_timing ds_fail_dfu \
            ds_fail_blink ds_probe ds_sim_launcher_caches ds_nomaint \
            ds_sdram_16mx32
ALL_COMPS := $(COMMON_COMPS) $(DS_COMPS)
ALL_OBJS  := $(addprefix $(OBJDIR)/,$(addsuffix .o,$(ALL_COMPS)))

# ---------------------------------------------------------------------------
# Rules

vpath %.c ../common components
vpath %.S ../common

.PHONY: all clean experiments check-library $(VARIANTS) $(EXPERIMENTS)
all: $(ARCHIVE) $(VARIANTS)
experiments: $(ARCHIVE) $(EXPERIMENTS)

$(OBJDIR):
	mkdir -p $@

$(OBJDIR)/%.o: %.c | $(OBJDIR)
	$(STUB_CC) $(STUB_CFLAGS) -c $< -o $@

$(OBJDIR)/%.o: %.S | $(OBJDIR)
	$(STUB_CC) $(STUB_CFLAGS) -c $< -o $@

$(ARCHIVE): $(ALL_OBJS) $(DAISYPACK)
	rm -f $@
	$(STUB_AR) rcs $@ $(ALL_OBJS)
	@if command -v $(PYTHON) >/dev/null 2>&1; then \
	    echo "$(PYTHON) $(DAISYPACK) check-library $@"; \
	    $(PYTHON) $(DAISYPACK) check-library $@ || { rm -f $@; exit 1; }; \
	else \
	    echo "check-library skipped: no $(PYTHON)"; \
	fi

check-library: $(ARCHIVE)
	$(PYTHON) $(DAISYPACK) check-library $(ARCHIVE)

# One variant: a private build directory, its info.o (the id), and the link
# of its component list. A variant with parameter values (PARAMS_<variant>)
# compiles its components privately with -DDP_PARAM_<name>=<value>, the
# parameters' compile-time defaults; the packer patches the same values into
# its own link instead.
define VARIANT_RULES
PRIVFLAGS_$(1) := $$(foreach p,$$(PARAMS_$(1)),-DDP_PARAM_$$(subst =,=,$$(p)))
OBJS_$(1) := $$(if $$(PARAMS_$(1)),$$(patsubst %,$$(BUILD)/$(1)/%.o,$$(COMPS_$(1))),$$(patsubst %,$$(OBJDIR)/%.o,$$(COMPS_$(1)))) \
             $$(BUILD)/$(1)/info.o

$(1): $$(BUILD)/$(1)/$(1).elf

$$(BUILD)/$(1):
	mkdir -p $$@

$$(BUILD)/$(1)/info.o: info.c | $$(BUILD)/$(1)
	$$(STUB_CC) $$(STUB_CFLAGS) '-DDS_STUB_ID="$(1)"' $$(if $$(filter dec_deflate,$$(COMPS_$(1))),-DDS_STUB_DEFLATE) $$(if $$(filter dec_deflate_tab,$$(COMPS_$(1))),-DDS_STUB_DEFLATE_TAB) -c $$< -o $$@

$$(BUILD)/$(1)/%.o: %.c | $$(BUILD)/$(1)
	$$(STUB_CC) $$(STUB_CFLAGS) $$(PRIVFLAGS_$(1)) -c $$< -o $$@

$$(BUILD)/$(1)/%.o: %.S | $$(BUILD)/$(1)
	$$(STUB_CC) $$(STUB_CFLAGS) $$(PRIVFLAGS_$(1)) -c $$< -o $$@

$$(BUILD)/$(1)/$(1).elf: $$(OBJS_$(1)) $$(STUB_COMMON)/stub.ld variants.mk
	$$(STUB_CC) $$(STUB_LDFLAGS) -Wl,-Map=$$(BUILD)/$(1)/$(1).map $$(OBJS_$(1)) -o $$@
	arm-none-eabi-size $$@
endef

$(foreach v,$(VARIANTS) $(EXPERIMENTS),$(eval $(call VARIANT_RULES,$(v))))

clean:
	rm -rf $(BUILD)

-include $(wildcard $(OBJDIR)/*.d $(BUILD)/*/*.d)
