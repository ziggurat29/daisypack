/* Self-test app, layout "mixed": the vector table, reset handler and check
 * code run in place at XIP_BASE (given with --defsym; the packer patches the
 * vector table). Around them: a function in ITCM, a compressible table in AXI
 * SRAM, a random table in D2 SRAM, a NOBITS section the packer zero-fills,
 * and ordinary .data (load image in the XIP region) and .bss. */
ENTRY(Reset_Handler)

MEMORY
{
    XIP  (rx)  : ORIGIN = XIP_BASE, LENGTH = 64K
    ITCM (rwx) : ORIGIN = 0x00000000, LENGTH = 64K
    AXI  (rwx) : ORIGIN = 0x24000000, LENGTH = 512K
    D2   (rwx) : ORIGIN = 0x30000000, LENGTH = 288K
    DTCM (rwx) : ORIGIN = 0x20000000, LENGTH = 64K  /* low half: the top holds the stack */
}

SECTIONS
{
    .isr_vector : ALIGN(512)
    {
        KEEP(*(.isr_vector))
    } > XIP

    .text : ALIGN(4)
    {
        *(.text*)
        *(.rodata*)
        . = ALIGN(4);
    } > XIP

    /* VMA == LMA in RAM: the stub loads these before the app starts. */
    .itcm_text : ALIGN(4)
    {
        *(.itcm_text*)
        . = ALIGN(4);
    } > ITCM AT> ITCM

    .comp_table : ALIGN(4)
    {
        *(.comp_table)
    } > AXI AT> AXI

    .rand_table : ALIGN(4)
    {
        *(.rand_table)
    } > D2 AT> D2

    /* NOBITS; the app config opts it into zero-fill. */
    .zero_buf (NOLOAD) : ALIGN(4)
    {
        *(.bss.zero_buf)
    } > AXI

    _sidata = LOADADDR(.data);
    .data : ALIGN(4)
    {
        _sdata = .;
        *(.data*)
        . = ALIGN(4);
        _edata = .;
    } > DTCM AT> XIP

    .bss (NOLOAD) : ALIGN(4)
    {
        _sbss = .;
        *(.bss*)
        *(COMMON)
        . = ALIGN(4);
        _ebss = .;
    } > DTCM

    /DISCARD/ :
    {
        *(.ARM.exidx*)
        *(.ARM.extab*)
        *(.comment)
        *(.note*)
    }
}
