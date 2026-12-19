/* daisypack stub SDK: image layout, hook interface, self-description.
 *
 * The SLI header and row layouts must match the packer's HEADER_FMT and
 * ROW_FMT (src/tool/daisypack.py) and docs/self-loading-image.md 5.3.
 * All fields are little-endian and naturally aligned.
 */
#ifndef DAISYPACK_STUB_H
#define DAISYPACK_STUB_H

#include <stdint.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;

#define DP_SLI_MAGIC 0x31494C53u /* 'SLI1', little-endian */
#define DP_SLI_VERSION 1u
#define DP_HEADER_MIN 36u
#define DP_ROW_MIN 24u
#define DP_ROW_FLAG_VERIFY 1u

struct dp_header {
    u32 magic;
    u16 version;
    u16 header_size;
    u32 app_vectors;
    u32 app_reset;
    u32 flags;
    u16 seg_count;
    u16 seg_size;
    u32 image_size;
    u32 image_crc;
    u32 table_crc;
};

struct dp_row {
    u32 lma;
    u32 size;
    u32 src;
    u32 src_size;
    u8 method;
    u8 flags;
    u16 reserved;
    u32 crc;
};

_Static_assert(sizeof(struct dp_header) == 36, "SLI header must be 36 bytes");
_Static_assert(sizeof(struct dp_row) == 24, "SLI row must be 24 bytes");

/* Storage method ids (format.md section 4). */
enum {
    DP_METHOD_IN_PLACE = 0,
    DP_METHOD_STORED = 1,
    DP_METHOD_LZ4 = 2,
    DP_METHOD_DEFLATE = 3,
    DP_METHOD_ZERO = 4
};

/* Reason codes passed to the failure hook. */
enum {
    DP_FAIL_MAGIC = 1,     /* bad magic */
    DP_FAIL_VERSION = 2,   /* unsupported version */
    DP_FAIL_HDR_SIZE = 3,  /* header_size < 36 */
    DP_FAIL_SEG_SIZE = 4,  /* seg_size < 24 */
    DP_FAIL_TABLE_CRC = 5, /* header + table CRC mismatch */
    DP_FAIL_METHOD = 6,    /* unknown or unsupported method id */
    DP_FAIL_DECODE = 7,    /* payload malformed, or wrong decoded size */
    DP_FAIL_ROW_CRC = 8    /* a verify-flagged row's CRC mismatched */
};

/* Hook tables and decoders. A stub is a set of components (see
 * daisypack_comp.h). Each component's hooks and decoders are collected by the
 * linker script (stub.ld) into 0-terminated tables, in section-name order:
 *
 *   dp_entry_fns    runs first. Returns nonzero: "already loaded", stop
 *                   running entry hooks and skip to the app (no bring-up, no
 *                   load, no hand-off).
 *   dp_bringup_fns  before the header is read: clocks, external RAM, ...
 *   dp_handoff_fns  after the rows are loaded; the last one may be the
 *                   cache maintenance (order DP_ORD_HANDOFF_CACHE)
 *   dp_decoders     storage method id -> decoder (method 0, in place, is in
 *                   the core)
 */
typedef u32 (*dp_entry_fn)(void);
typedef void (*dp_fn)(void);
/* Returns 0 on success, else a DP_FAIL_* reason. `work` is the decoder work
 * area (daisypack_work). */
typedef u32 (*dp_decode_fn)(const struct dp_row *row, u8 *work);

/* dp_decoders ends with a word 0 (method 0 is never in the table). */

struct dp_decoder {
    u32 method;
    dp_decode_fn fn;
};

extern const dp_entry_fn dp_entry_fns[];
extern const dp_fn dp_bringup_fns[];
extern const dp_fn dp_handoff_fns[];
extern const struct dp_decoder dp_decoders[];

/* Dispatch: the core calls these four, never the tables. The component
 * `dispatch` (dispatch.c) defines them by walking the tables above; that is
 * what an ld-built stub uses. The packer's own linker instead generates them
 * as straight-line code for the hooks and decoders it selected (or binds a
 * phase with one hook straight to that hook), and leaves the tables out.
 *
 *   dp_run_entry    the entry hooks in order; nonzero as soon as one returns
 *                   nonzero ("already loaded"), else 0
 *   dp_run_bringup  the bring-up hooks in order
 *   dp_run_handoff  the hand-off hooks in order
 *   dp_decode       0 for method 0 (in place), the decoder's result for a
 *                   method the stub has, else DP_FAIL_METHOD */
u32 dp_run_entry(void);
void dp_run_bringup(void);
void dp_run_handoff(void);
u32 dp_decode(const struct dp_row *row, u8 *work);

/* Called on any failure; never returns. Exactly one component defines it (a
 * declared alternative: ds_fail_dfu or ds_fail_blink on the Daisy). */
void daisypack_fail(u32 reason) __attribute__((noreturn));

/* Helpers (crc32.c, fill.c, dec_lz4.c). */

/* LZ4 block decode. Returns 0 only if exactly dst_size bytes were produced
 * from the whole of src; nonzero on any malformed or overrunning input. */
int dp_lz4(const u8 *src, u32 src_size, u8 *dst, u32 dst_size);
/* zlib-style CRC-32: dp_crc32(0, p, n) starts fresh, and chaining works. */
u32 dp_crc32(u32 crc, const u8 *p, u32 n);
/* Copy n bytes from src to dst, or zero-fill dst if `zero`; whole words when
 * everything is aligned. */
void dp_fill(u32 dst, u32 src, u32 n, int zero);

/* Self-description, in the non-loaded section .daisypack.info.
 * Python: struct.unpack("<4sHHII8I32s", ...) */
#define DP_INFO_MAGIC "DPKI"
#define DP_INFO_ABI 1u
struct daisypack_info {
    char magic[4];  /* "DPKI" */
    u16 abi;        /* 1 */
    u16 size;       /* sizeof(struct daisypack_info) */
    u32 methods;    /* bit n set: the stub decodes method id n */
    u32 stack;      /* bytes of stack the stub needs, worst case */
    u32 work[8];    /* decoder work-area bytes, per method id 0..7 */
    char id[32];    /* provenance string, NUL padded */
};

_Static_assert(sizeof(struct daisypack_info) == 80, "info must be 80 bytes");

/* Scratch symbols: absolute, value 0 in the linked stub; the packer
 * rebases them (see stub.ld). */
extern u8 daisypack_work[];

#endif
