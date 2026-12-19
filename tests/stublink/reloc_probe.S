/* A test component that uses every relocation type the stub linker
 * supports, each against a symbol in another section (so the assembler must
 * leave it to the linker). Linked, never run: the host tests compare the
 * packer's link of it with ld's, at 0 and rebased. */
    .syntax unified
    .cpu cortex-m7
    .thumb

    .section .text.rp_main, "ax", %progbits
    .balign 4
    .global rp_main
    .thumb_func
    .type rp_main, %function
rp_main:
    push    {r4, lr}
    bl      rp_far              /* R_ARM_THM_CALL, BL to Thumb */
    blx     rp_far              /* R_ARM_THM_CALL, BLX: the linker makes it BL */
    movw    r0, #:lower16:rp_data   /* R_ARM_THM_MOVW_ABS_NC */
    movt    r0, #:upper16:rp_data   /* R_ARM_THM_MOVT_ABS */
    movw    r1, #:lower16:rp_far    /* ... of a Thumb function: bit 0 set */
    movt    r1, #:upper16:rp_far
    movw    r2, #:lower16:daisypack_work   /* ... of a scratch symbol */
    movt    r2, #:upper16:daisypack_work
    cmp     r0, r1
    beq.w   rp_far              /* R_ARM_THM_JUMP19 */
    bne.n   rp_near             /* R_ARM_THM_JUMP8 */
    b.n     rp_near             /* R_ARM_THM_JUMP11 */
    b.w     rp_far              /* R_ARM_THM_JUMP24 */
    .balign 4
    .word   rp_data             /* R_ARM_ABS32 to data */
    .word   rp_far              /* R_ARM_ABS32 to a Thumb function: bit 0 */
    .word   rp_data + 6         /* R_ARM_ABS32 with an addend */
    .word   rp_data - .         /* R_ARM_REL32 */
    .word   daisypack_work + 16 /* R_ARM_ABS32, scratch symbol with addend */
    .size rp_main, . - rp_main

    .section .text.rp_near, "ax", %progbits
    .global rp_near
    .thumb_func
    .type rp_near, %function
rp_near:
    pop     {r4, pc}
    .size rp_near, . - rp_near

    .section .text.rp_far, "ax", %progbits
    .global rp_far
    .thumb_func
    .type rp_far, %function
rp_far:
    bx      lr
    .size rp_far, . - rp_far

    .section .rodata.rp_data, "a", %progbits
    .balign 4
    .global rp_data
    .type rp_data, %object
rp_data:
    .word   0x11223344, 0x55667788
    .size rp_data, . - rp_data

    /* never referenced: --gc-sections (and the packer) drop it */
    .section .text.rp_unused, "ax", %progbits
    .global rp_unused
    .thumb_func
    .type rp_unused, %function
rp_unused:
    bl      rp_far
    bx      lr

    .section .daisypack.fn.bringup.00500.reloc_probe, "a", %progbits
    .balign 4
    .word   rp_main

    .section .daisypack.comp, "a", %progbits
    .asciz "name=reloc_probe\nversion=1\nstack=8\nwork=0\nleaves=nothing\ndesc=test: every supported relocation type\n"
    .asciz "name=reloc_probe\nphase=bringup\norder=00500\n"
