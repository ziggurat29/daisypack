/* Self-test app, layout "ram": like libDaisy's BOOT_SRAM link. Vectors, code
 * and read-only data in AXI SRAM; .data runs in DTCM with its load image in
 * AXI SRAM (copied by the app's own startup); .bss in DTCM. No bytes outside
 * RAM, so the packer synthesises the entry vector. */
ENTRY(Reset_Handler)

MEMORY
{
    AXI  (rx)  : ORIGIN = 0x24000000, LENGTH = 512K
    DTCM (rwx) : ORIGIN = 0x20000000, LENGTH = 64K  /* low half: the top holds the stack */
}

SECTIONS
{
    .isr_vector : ALIGN(512)
    {
        KEEP(*(.isr_vector))
    } > AXI

    .text : ALIGN(4)
    {
        *(.text*)
        *(.rodata*)
        . = ALIGN(4);
    } > AXI

    .comp_table : ALIGN(4)
    {
        *(.comp_table)
    } > AXI

    .rand_table : ALIGN(4)
    {
        *(.rand_table)
    } > AXI

    _sidata = LOADADDR(.data);
    .data : ALIGN(4)
    {
        _sdata = .;
        *(.data*)
        . = ALIGN(4);
        _edata = .;
    } > DTCM AT> AXI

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
