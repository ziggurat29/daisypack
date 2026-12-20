/* daisypack stub SDK: component metadata and hook/decoder registration.
 *
 * A component is one .c (or .S) file compiled to one object. Before including
 * this header, define DP_COMP_NAME to the component's name (a string literal;
 * it is also the tie-break of the hook sort order). Then:
 *
 *   DP_COMP("version=1\n" "desc=...\n" ...);   its metadata record
 *   DP_HOOK_ENTRY(order, fn);                  register hooks ...
 *   DP_HOOK_BRINGUP(order, fn);
 *   DP_HOOK_HANDOFF(order, fn);
 *   DP_DECODER(key2, method_id, fn);           ... or a decoder
 *
 * METADATA. Everything that describes a component is in the object file's
 * non-loaded section .daisypack.comp, as NUL-terminated records of
 * newline-separated key=value lines. It never reaches the stub image (stub.ld
 * discards it); the stub builder reads it from the component's .o. An object
 * has one main record (DP_COMP) and one extra record per hook or decoder
 * (written by DP_HOOK_* / DP_DECODER, which repeat `name`). The keys:
 *
 *   name      component name (written by every record; from DP_COMP_NAME)
 *   version   integer, bumped when behaviour changes
 *   phase     entry | bringup | handoff            (hook records)
 *   order     the 5-digit sort key of the hook     (hook records)
 *   method    storage method, 2 digits             (decoder records)
 *   provides  comma list of exported symbols that are part of an alternatives
 *             group: other components may define the same symbol
 *   default   the symbol(s) of `provides` for which this component is the
 *             default provider (exactly one definer per group says so)
 *   requires  comma list of component names needed for a reason other than a
 *             plain call or table reference (calls are found from symbols)
 *   stack     bytes of stack this component's hook or entry points need below
 *             their caller, worst case, counting callees inside the component
 *             and the helpers it calls. Derived from the -fstack-usage (.su)
 *             files: the frame of the function plus the deepest chain under it
 *   work      decoder work-area bytes (0 if none)
 *   params    comma list of parameter symbols: const volatile u32 with a
 *             default, in .rodata, which the packer may patch
 *   leaves    free text: what the component leaves changed for the app
 *   state     optional comma list of short tags (a-z, 0-9, '-', starting
 *             with a letter or digit) naming state the app inherits from the
 *             stub, not transient state the stub restores. The packer checks
 *             an app's declared needs against the tags (design 13.6a)
 *   desc      one line of text
 *   alt_decoder  1: a second decoder for a method that has an ordinary one.
 *             The packer never picks it by itself; a stub has it only when
 *             asked for by name (--stub-add), instead of the ordinary one
 *   role      what the stub builder must treat specially, if anything:
 *               cache-maintenance  the hand-off cache maintenance; the only
 *                         role that may register a hook at handoff 99999,
 *                         and leaving it out of a stub needs an explicit
 *                         unsafe flag
 *               dispatch  defines the core's dispatch functions by table
 *                         walk (dispatch.c); the packer's linker replaces it
 *                         with generated code
 *
 * Multiply-defined symbols are allowed only as declared alternatives: every
 * definer lists the symbol in `provides`, and at most one says `default`.
 * `daisypack check-library LIB.a` checks these rules, and the others below,
 * over a whole component library without linking any configuration.
 *
 * HOOK ORDER. The linker script collects the hooks of each phase into a
 * 0-terminated table, in the order of the section names
 *
 *   .daisypack.fn.<phase>.<order5>.<component name>
 *
 * so equal orders would fall back to the component name; but two components
 * of one library may not share a (phase, order) unless they are alternatives
 * of each other (check-library refuses it), so that the order is always
 * stated, never an accident of naming. The order is a 5-digit, zero-padded
 * key; the conventions (use these names, DP_ORD_*):
 *
 *   entry    00100  capture state: a simulated launcher, then a probe (00110)
 *            00200  cache enable
 *            00500  ordinary work
 *            00900  timing start
 *   bringup  00500  ordinary work
 *            00600  RAM controller bring-up (after the bank clocks of 00500)
 *   handoff  00500  ordinary work
 *            00800  interrupt quiesce (irq_quiesce), after the ordinary work
 *            00900  timing capture, near the end
 *            99999  RESERVED for the cache maintenance, which must be last:
 *                   only the core's barrier and jump follow it, so writes
 *                   made by earlier handoff hooks are never left dirty
 *                   in a D-cache
 */
#ifndef DAISYPACK_COMP_H
#define DAISYPACK_COMP_H

#include "daisypack_stub.h"

#ifndef DP_COMP_NAME
#error "define DP_COMP_NAME (a string literal) before including daisypack_comp.h"
#endif

#define DP_STR_(x) #x
#define DP_STR(x) DP_STR_(x)

/* Sort keys. Plain numbers, written with five digits: they are only ever
 * stringized (DP_STR), never used as C values. */
#define DP_ORD_ENTRY_STATE 00100
#define DP_ORD_ENTRY_PROBE 00110
#define DP_ORD_ENTRY_CACHE 00200
#define DP_ORD_ENTRY_WORK 00500
#define DP_ORD_ENTRY_TIMING 00900
#define DP_ORD_BRINGUP_WORK 00500
#define DP_ORD_BRINGUP_SDRAM 00600
#define DP_ORD_HANDOFF_WORK 00500
#define DP_ORD_HANDOFF_IRQ 00800
#define DP_ORD_HANDOFF_TIMING 00900
#define DP_ORD_HANDOFF_CACHE 99999

#define DP_RECORD_ __attribute__((used, section(".daisypack.comp")))

/* The main record. `kv` is a string literal of "key=value\n" lines. */
#define DP_COMP(kv) \
    static const char dp_comp_record[] DP_RECORD_ = "name=" DP_COMP_NAME "\n" kv

#define DP_HOOK_(phase, type, order, fn)                                       \
    static const char dp_rec_##fn[] DP_RECORD_ =                               \
        "name=" DP_COMP_NAME "\nphase=" #phase "\norder=" DP_STR(order) "\n";  \
    static const type dp_hook_##fn                                             \
        __attribute__((used, section(".daisypack.fn." #phase "." DP_STR(order) \
                                     "." DP_COMP_NAME))) = fn

#define DP_HOOK_ENTRY(order, fn) DP_HOOK_(entry, dp_entry_fn, order, fn)
#define DP_HOOK_BRINGUP(order, fn) DP_HOOK_(bringup, dp_fn, order, fn)
#define DP_HOOK_HANDOFF(order, fn) DP_HOOK_(handoff, dp_fn, order, fn)

/* A decoder for storage method `id` (DP_METHOD_*); `key2` is the same number
 * as two digits, which orders the table. */
#define DP_DECODER(key2, id, fn)                                               \
    _Static_assert(key2 == (id), "decoder key does not match its method id");  \
    static const char dp_rec_##fn[] DP_RECORD_ =                               \
        "name=" DP_COMP_NAME "\nmethod=" #key2 "\n";                           \
    static const struct dp_decoder dp_dec_##fn                                 \
        __attribute__((used, section(".daisypack.dec." #key2))) = {id, fn}

#endif
