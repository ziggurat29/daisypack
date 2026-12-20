/* Self-test app, layout "deflate": the vector table, reset handler and check
 * code run in place at XIP_BASE (given with --defsym; the packer patches the
 * vector table). The other rows load into RAM at addresses made by
 * gen_tables.py (deflate_syms.ld), and the config packs them as raw deflate:
 * a row with matches in AXI SRAM, one at an odd address with an odd size, an
 * incompressible one (zlib writes it as stored blocks), one larger than the
 * 32 KiB window, and one in D2 SRAM1. */
ENTRY(Reset_Handler)

MEMORY
{
    XIP  (rx)  : ORIGIN = XIP_BASE, LENGTH = 64K
    DTCM (rwx) : ORIGIN = 0x20000000, LENGTH = 64K  /* low half: the top holds the stack */
    AXI  (rwx) : ORIGIN = 0x24000000, LENGTH = 512K
    D2S1 (rwx) : ORIGIN = 0x30000000, LENGTH = 128K
}

INCLUDE deflate_syms.ld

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

    /* Initialised rows: VMA == LMA in RAM, the stub loads them before the
     * app starts. */
    .r_df_mixed R_DF_MIXED : AT(R_DF_MIXED) { KEEP(*(.r_df_mixed)) } > AXI
    .r_df_odd R_DF_ODD : AT(R_DF_ODD) { KEEP(*(.r_df_odd)) } > AXI
    .r_df_stored R_DF_STORED : AT(R_DF_STORED) { KEEP(*(.r_df_stored)) } > AXI
    .r_df_big R_DF_BIG : AT(R_DF_BIG) { KEEP(*(.r_df_big)) } > AXI
    .r_df_d2 R_DF_D2 : AT(R_DF_D2) { KEEP(*(.r_df_d2)) } > D2S1

    _sidata = LOADADDR(.data);
    .data 0x20000000 :
    {
        _sdata = .;
        *(.data*)
        . = ALIGN(4);
        _edata = .;
    } > DTCM AT> XIP

    .bss 0x20001000 (NOLOAD) :
    {
        _sbss = .;
        *(.bss*)
        *(COMMON)
        . = ALIGN(4);
        _ebss = .;
    } > DTCM

    /* The rows must be where gen_tables.py says: one at an odd address with
     * an odd size, one over the window size. */
    ASSERT(ADDR(.r_df_odd) == R_DF_ODD && (R_DF_ODD & 1) == 1, "df_odd address")
    ASSERT((SIZEOF(.r_df_odd) & 1) == 1, "df_odd must have an odd size")
    ASSERT(SIZEOF(.r_df_big) > 32768, "df_big must be larger than the window")
    ASSERT(ADDR(.r_df_mixed) == R_DF_MIXED && ADDR(.r_df_stored) == R_DF_STORED &&
           ADDR(.r_df_big) == R_DF_BIG && ADDR(.r_df_d2) == R_DF_D2, "row addresses")

    /DISCARD/ :
    {
        *(.ARM.exidx*)
        *(.ARM.extab*)
        *(.comment)
        *(.note*)
    }
}
