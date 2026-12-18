# The template stub. Build from the repo root, for example:
#   make -C src/stubs/template
STUB_NAME := template
STUB_SRCS := hooks.c info.c

include ../common/stub.mk

# A reference link of the same objects, placed by ld at a chosen address.
# The tests compare the packer's rebase of template.elf against it.
REF_ELF := $(STUB_BUILD)/$(STUB_NAME)-ref.elf
REF_BASE  := 0x90041234
REF_STACK := 0x20020000
REF_WORK  := 0x2001F700

all: $(REF_ELF)

$(REF_ELF): $(STUB_OBJS) $(STUB_COMMON)/stub.ld
	$(STUB_CC) $(STUB_LDFLAGS) -Wl,--defsym,DAISYPACK_BASE=$(REF_BASE) \
	    -Wl,--defsym,daisypack_stack_top=$(REF_STACK) \
	    -Wl,--defsym,daisypack_work=$(REF_WORK) \
	    -Wl,-Map=$(STUB_BUILD)/$(STUB_NAME)-ref.map $(STUB_OBJS) -o $@
