/* Self-test app, layout "regions": the vector table, reset handler and check
 * code run in place at XIP_BASE (given with --defsym; the packer patches the
 * vector table). Every other row sits at an address made by gen_tables.py
 * (regions_syms.ld), so as to reach each RAM the stub may load, and its
 * edges: ITCM, the low part of DTCM, D2 SRAM1, SRAM2 and SRAM3. Some rows
 * start or end exactly at the edge of a RAM, some start at an odd address and
 * have an odd size; some are NOBITS sections the packer zero-fills. */
ENTRY(Reset_Handler)

MEMORY
{
    XIP  (rx)  : ORIGIN = XIP_BASE, LENGTH = 64K
    ITCM (rwx) : ORIGIN = 0x00000000, LENGTH = 64K
    DTCM (rwx) : ORIGIN = 0x20000000, LENGTH = 64K  /* low half: the top holds the stack */
    D2S1 (rwx) : ORIGIN = 0x30000000, LENGTH = 128K
    D2S2 (rwx) : ORIGIN = 0x30020000, LENGTH = 128K
    D2S3 (rwx) : ORIGIN = 0x30040000, LENGTH = 32K
}

INCLUDE regions_syms.ld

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
    .r_itcm_big R_ITCM_BIG : AT(R_ITCM_BIG) { KEEP(*(.r_itcm_big)) } > ITCM
    .r_dtcm_tbl R_DTCM_TBL : AT(R_DTCM_TBL) { KEEP(*(.r_dtcm_tbl)) } > DTCM
    .r_s2_tbl R_S2_TBL : AT(R_S2_TBL) { KEEP(*(.r_s2_tbl)) } > D2S2
    .r_s3_tbl R_S3_TBL : AT(R_S3_TBL) { KEEP(*(.r_s3_tbl)) } > D2S3
    .r_odd_stored R_ODD_STORED : AT(R_ODD_STORED) { KEEP(*(.r_odd_stored)) } > D2S1
    .r_odd_lz4 R_ODD_LZ4 : AT(R_ODD_LZ4) { KEEP(*(.r_odd_lz4)) } > D2S1

    /* NOBITS; the app config opts each into zero-fill. */
    .z_itcm_zero R_ITCM_ZERO (NOLOAD) : { *(.bss.z_itcm_zero) } > ITCM
    .z_dtcm_zero R_DTCM_ZERO (NOLOAD) : { *(.bss.z_dtcm_zero) } > DTCM
    .z_s2_zero R_S2_ZERO (NOLOAD) : { *(.bss.z_s2_zero) } > D2S2
    .z_odd_zero R_ODD_ZERO (NOLOAD) : { *(.bss.z_odd_zero) } > D2S1

    _sidata = LOADADDR(.data);
    /* At the bottom of DTCM, clear of the rows above. */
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

    /* The rows must be where gen_tables.py says, and end where intended. */
    ASSERT(ADDR(.r_itcm_big) + SIZEOF(.r_itcm_big) == 0x10000, "itcm_big must end at the last byte of ITCM")
    ASSERT(ADDR(.r_s3_tbl) + SIZEOF(.r_s3_tbl) == 0x30048000, "s3_tbl must end at the last byte of D2 SRAM3")
    ASSERT(ADDR(.r_odd_stored) == R_ODD_STORED && (R_ODD_STORED & 1) == 1, "odd_stored address")
    ASSERT(ADDR(.r_odd_lz4) == R_ODD_LZ4 && (R_ODD_LZ4 & 1) == 1, "odd_lz4 address")
    ASSERT(ADDR(.z_odd_zero) == R_ODD_ZERO && (R_ODD_ZERO & 1) == 1, "odd_zero address")
    ASSERT((SIZEOF(.r_odd_stored) & 1) == 1 && (SIZEOF(.r_odd_lz4) & 1) == 1 && (SIZEOF(.z_odd_zero) & 1) == 1, "the odd rows must have an odd size")

    /DISCARD/ :
    {
        *(.ARM.exidx*)
        *(.ARM.extab*)
        *(.comment)
        *(.note*)
    }
}
