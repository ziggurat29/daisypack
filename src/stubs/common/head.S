/* The stub head and reset entry (docs/format.md section 1).
 *
 *   +0  B.N over the head   (0xE000 | imm11)
 *   +2  reserved halfword, 0
 *   +4  'DPAK'
 *   +8  address of the SLI header (daisypack_end; R_ARM_ABS32)
 *  +12  first real instruction
 *
 * The entry is 4-byte aligned. The head's length is the branch.
 */
    .syntax unified
    .cpu cortex-m7
    .thumb

    .section .daisypack.head, "ax", %progbits
    .balign 4
    .global daisypack_entry
    .thumb_func
    .type daisypack_entry, %function
daisypack_entry:
    b.n     start
    .hword  0
    .ascii  "DPAK"
head_hdr:
    .word   daisypack_end
start:
    mrs     r1, primask             /* r1 = the launcher's PRIMASK, restored */
    cpsid   i                       /*      at the hand-off                  */
    ldr     r0, =daisypack_stack_top
    mov     sp, r0
    ldr     r0, head_hdr            /* r0 = SLI header address */
    bl      daisypack_core          /* never returns */
    .ltorg
    .size daisypack_entry, . - daisypack_entry
