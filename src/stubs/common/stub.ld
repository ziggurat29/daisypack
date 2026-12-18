/* Linker-script template for a daisypack stub.
 *
 * The stub is linked at address 0 (or at DAISYPACK_BASE if that is given
 * with --defsym) as one loadable segment of .text and .rodata. Link it with
 * --emit-relocs (-q): the packer reads the relocation sections to rebase the
 * stub to its final address (docs/self-loading-image.md section 5.2).
 *
 * Scratch symbols. daisypack_stack_top (the initial MSP) and daisypack_work
 * (the decoder work area) are absolute symbols with value 0 here, and the
 * packer assigns their real values. Each is referenced by one R_ARM_ABS32
 * literal. The packer tells those two literals apart from ordinary
 * stub-address literals by the relocation's symbol, so it must be kept:
 * see src/stubs/template/README.md for what the linker emits. A --defsym on
 * either name overrides the default below.
 */

OUTPUT_ARCH(arm)
ENTRY(daisypack_entry)

PROVIDE(daisypack_stack_top = 0);
PROVIDE(daisypack_work = 0);

PHDRS
{
    text PT_LOAD;
}

SECTIONS
{
    . = DEFINED(DAISYPACK_BASE) ? DAISYPACK_BASE : 0;

    .text : ALIGN(4)
    {
        KEEP(*(.daisypack.head))
        *(.text*)
        *(.rodata*)
        . = ALIGN(4);
        daisypack_end = .;
    } :text

    /* Self-description: read by the packer, never loaded. */
    .daisypack.info 0 (INFO) :
    {
        KEEP(*(.daisypack.info))
    } :NONE

    /* A stub has no writable or zero-initialised data: scratch is declared,
     * not allocated. Catch any that sneaks in. */
    .stray_data (NOLOAD) :
    {
        *(.data*)
        *(.bss*)
        *(COMMON)
    } :NONE

    /DISCARD/ :
    {
        *(.ARM.exidx*)
        *(.ARM.extab*)
        *(.comment)
        *(.note*)
        *(.eh_frame*)
    }
}

ASSERT(SIZEOF(.stray_data) == 0, "a daisypack stub may not have .data, .bss or COMMON")
ASSERT(daisypack_entry == ADDR(.text), "daisypack_entry must be at the start of the stub")
