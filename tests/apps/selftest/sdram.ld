/* Self-test app, layout "sdram": the vector table, reset handler and check
 * code run in place at XIP_BASE (given with --defsym; the packer patches the
 * vector table). The other rows load into the 64 MiB SDRAM at 0xC0000000
 * (the stub brings up the FMC for them): a compressible lz4 row at its first
 * byte, an incompressible stored row, an lz4 row at an odd address with an odd
 * size, a 1 MiB NOBITS row the packer zero-fills, and an lz4 row ending on its
 * last byte, 0xC3FFFFFF. One row is in DTCM, outside SDRAM. Addresses and
 * sizes are made by gen_tables.py (sdram_syms.ld). */
ENTRY(Reset_Handler)

MEMORY
{
    XIP   (rx)  : ORIGIN = XIP_BASE, LENGTH = 64K
    DTCM  (rwx) : ORIGIN = 0x20000000, LENGTH = 64K  /* low half: the top holds the stack */
    SDRAM (rwx) : ORIGIN = 0xC0000000, LENGTH = 64M
}

INCLUDE sdram_syms.ld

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
    .r_sd_lz4 R_SD_LZ4 : AT(R_SD_LZ4) { KEEP(*(.r_sd_lz4)) } > SDRAM
    .r_sd_stored R_SD_STORED : AT(R_SD_STORED) { KEEP(*(.r_sd_stored)) } > SDRAM
    .r_sd_odd R_SD_ODD : AT(R_SD_ODD) { KEEP(*(.r_sd_odd)) } > SDRAM
    .r_sd_end R_SD_END : AT(R_SD_END) { KEEP(*(.r_sd_end)) } > SDRAM
    .r_sd_dtcm R_SD_DTCM : AT(R_SD_DTCM) { KEEP(*(.r_sd_dtcm)) } > DTCM

    /* NOBITS; the app config opts it into zero-fill. */
    .z_sd_zero R_SD_ZERO (NOLOAD) : { *(.bss.z_sd_zero) } > SDRAM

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
    ASSERT(ADDR(.r_sd_lz4) == 0xC0000000, "sd_lz4 must start at the first byte of SDRAM")
    ASSERT(ADDR(.r_sd_end) + SIZEOF(.r_sd_end) == 0xC4000000, "sd_end must end at the last byte of SDRAM")
    ASSERT(ADDR(.r_sd_odd) == R_SD_ODD && (R_SD_ODD & 1) == 1, "sd_odd address")
    ASSERT((SIZEOF(.r_sd_odd) & 1) == 1, "sd_odd must have an odd size")
    ASSERT(ADDR(.z_sd_zero) == R_SD_ZERO && SIZEOF(.z_sd_zero) == 0x100000, "sd_zero is 1 MiB")
    ASSERT(ADDR(.r_sd_stored) == R_SD_STORED && ADDR(.r_sd_dtcm) == R_SD_DTCM, "row addresses")

    /DISCARD/ :
    {
        *(.ARM.exidx*)
        *(.ARM.extab*)
        *(.comment)
        *(.note*)
    }
}
