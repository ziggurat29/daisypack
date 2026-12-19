# Fixtures for the stub linker's host tests (tests/host/test_stublink.py).
# From the repo root, in the toolchain container:
#   make -C tests/stublink
#
# A small component library: the generic components, the template's failure
# component, and reloc_probe.S, which uses every relocation type the packer's
# linker supports. Plus two ld links of the list below, the reference: one at
# 0, and one at a chosen base with chosen scratch addresses. Outputs go in
# build/tests/stublink/.

include ../../src/stubs/common/stub-flags.mk

OUT     := ../../build/tests/stublink
ARCHIVE := $(OUT)/fixture.a
TEMPLATE := ../../src/stubs/template

# the link order of the reference (the host test passes the same list)
COMPS := head core crc32 fill dec_stored dec_zero dec_lz4 dispatch fail reloc_probe
OBJS  := $(addprefix $(OUT)/,$(addsuffix .o,$(COMPS)))

REF_BASE  := 0x90041234
REF_STACK := 0x20020000
REF_WORK  := 0x2001F700

vpath %.c $(STUB_COMMON) $(TEMPLATE)
vpath %.S $(STUB_COMMON) .

.PHONY: all clean
all: $(ARCHIVE) $(OUT)/fixture.elf $(OUT)/fixture-ref.elf

$(OUT):
	mkdir -p $@

$(OUT)/%.o: %.c | $(OUT)
	$(STUB_CC) $(STUB_CFLAGS) -c $< -o $@

$(OUT)/%.o: %.S | $(OUT)
	$(STUB_CC) $(STUB_CFLAGS) -c $< -o $@

$(ARCHIVE): $(OBJS)
	rm -f $@
	$(STUB_AR) rcs $@ $^

# ld links with no .daisypack.info: the tests compare loadable bytes only
$(OUT)/fixture.elf: $(OBJS) $(STUB_COMMON)/stub.ld
	$(STUB_CC) $(STUB_LDFLAGS) -Wl,-Map=$(OUT)/fixture.map $(OBJS) -o $@

$(OUT)/fixture-ref.elf: $(OBJS) $(STUB_COMMON)/stub.ld
	$(STUB_CC) $(STUB_LDFLAGS) -Wl,--defsym,DAISYPACK_BASE=$(REF_BASE) \
	    -Wl,--defsym,daisypack_stack_top=$(REF_STACK) \
	    -Wl,--defsym,daisypack_work=$(REF_WORK) $(OBJS) -o $@

clean:
	rm -rf $(OUT)
