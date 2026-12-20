# The Daisy Seed stub variants: named component lists, and parameter values.
#
# The one source of truth for both builders: the Makefile includes it (ld
# links each list), and the host tests read it to link the same lists with
# the packer's own linker and compare (tests/host/test_stublink.py). Keep it
# to the subset both understand:
#   NAME := words            words may use $(NAME) of an earlier line
#   VARIANTS := ...          the shipped variants
#   EXPERIMENTS := ...       built by "make experiments" only
#   COMPS_<variant> := ...   the variant's component list
#   PARAMS_<variant> := p=v  parameter values other than the defaults
# Comments start with #; no other make syntax.
#
# Multiply-defined symbols are allowed only as declared alternatives (the
# `provides` and `default` keys): a list takes exactly one definer of each
# group, here
#   daisypack_fail       ds_fail_dfu | ds_fail_blink   (by host; no default)
#   ds_launcher_ccr      ds_ccr_now (default) | ds_cache_enable
#   ds_dcache_clean_all  ds_cache_handoff (default) | ds_nomaint (test only)

VARIANTS := daisy-seed-stock-bl daisy-seed-no-bl daisy-seed-stock-bl-timing daisy-seed-no-bl-timing

# Experiment variants: named by no profile. For measurements with pack
# --stub (see NOTES.md).
EXPERIMENTS := daisy-seed-stock-bl-probe daisy-seed-stock-bl-ic daisy-seed-stock-bl-icdc daisy-seed-no-bl-probe daisy-seed-no-bl-ic daisy-seed-no-bl-icdc daisy-seed-stock-bl-simlc daisy-seed-no-bl-simlc daisy-seed-stock-bl-icdc-simlc daisy-seed-no-bl-simlc-nomaint daisy-seed-stock-bl-sdram daisy-seed-no-bl-sdram daisy-seed-stock-bl-deflate daisy-seed-no-bl-deflate daisy-seed-stock-bl-deflate-bit daisy-seed-no-bl-deflate-bit

# The generic components every ld-built stub has (stub-flags.mk's
# STUB_COMMON_SRCS), with the table dispatch.
GENERIC := head core crc32 fill dec_stored dec_zero dec_lz4 dispatch

BASE := $(GENERIC) ds_bkp ds_d2sram_clock ds_cache_util
# hand-off cache maintenance, the caches left as the launcher had them
MAINT := ds_cache_handoff ds_ccr_now
# hand-off cache maintenance, after ds_cache_enable (which remembers the CCR)
MAINT_CE := ds_cache_handoff ds_cache_enable
STOCK := $(BASE) ds_fail_dfu
# no bootloader: libDaisy's boot_info, the FPU, an LED blink on failure
NOBL := $(BASE) ds_boot_info ds_fpu_enable ds_fail_blink

COMPS_daisy-seed-stock-bl := $(STOCK) $(MAINT)
COMPS_daisy-seed-no-bl := $(NOBL) $(MAINT)
COMPS_daisy-seed-stock-bl-timing := $(STOCK) $(MAINT) ds_timing
COMPS_daisy-seed-no-bl-timing := $(NOBL) $(MAINT) ds_timing
COMPS_daisy-seed-stock-bl-probe := $(STOCK) $(MAINT) ds_timing ds_probe
COMPS_daisy-seed-no-bl-probe := $(NOBL) $(MAINT) ds_timing ds_probe
COMPS_daisy-seed-stock-bl-ic := $(STOCK) $(MAINT_CE) ds_timing
COMPS_daisy-seed-stock-bl-icdc := $(STOCK) $(MAINT_CE) ds_timing
COMPS_daisy-seed-no-bl-ic := $(NOBL) $(MAINT_CE) ds_timing
COMPS_daisy-seed-no-bl-icdc := $(NOBL) $(MAINT_CE) ds_timing
# launcher-left-caches-on tests (simlc), and a negative control
COMPS_daisy-seed-stock-bl-simlc := $(STOCK) $(MAINT) ds_timing ds_sim_launcher_caches
COMPS_daisy-seed-no-bl-simlc := $(NOBL) $(MAINT) ds_timing ds_sim_launcher_caches
COMPS_daisy-seed-stock-bl-icdc-simlc := $(STOCK) $(MAINT_CE) ds_timing ds_sim_launcher_caches
# No cache maintenance at all: ds_nomaint stands in for ds_cache_handoff so
# that the failure path's ds_dcache_clean_all does not pull it back.
COMPS_daisy-seed-no-bl-simlc-nomaint := $(NOBL) ds_nomaint ds_timing ds_sim_launcher_caches

# The shipped variants plus ds_sdram_16mx32: what a linked stub gets when a row loads
# into SDRAM (the profiles' [memory.sdram] requires), for prebuilt-stub tests
COMPS_daisy-seed-stock-bl-sdram := $(STOCK) $(MAINT) ds_sdram_16mx32
COMPS_daisy-seed-no-bl-sdram := $(NOBL) $(MAINT) ds_sdram_16mx32

# The shipped variants plus dec_deflate_tab, the table-driven default decoder:
# what a linked stub gets when a row uses method 3, for prebuilt-stub tests
COMPS_daisy-seed-stock-bl-deflate := $(STOCK) $(MAINT) dec_deflate_tab
COMPS_daisy-seed-no-bl-deflate := $(NOBL) $(MAINT) dec_deflate_tab

# The same with dec_deflate, the smaller bit-at-a-time decoder, in its place
COMPS_daisy-seed-stock-bl-deflate-bit := $(STOCK) $(MAINT) dec_deflate
COMPS_daisy-seed-no-bl-deflate-bit := $(NOBL) $(MAINT) dec_deflate

# The -ic variants turn on the I-cache only.
PARAMS_daisy-seed-stock-bl-ic := ds_cache_dc=0
PARAMS_daisy-seed-no-bl-ic := ds_cache_dc=0
