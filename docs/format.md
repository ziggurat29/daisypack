# daisypack image format

Status: **partial**. Sections 1 and 4 are complete, and sections 2, 3 and 5
now carry the field tables and the CRC convention as the packer writes them
(format version 1). `self-loading-image.md` section 5.3 holds the reasons.
Section 6 is still an outline.

This file is for anything that reads a packed image without running its
stub: a bootloader verifying the image, `daisypack info` and `daisypack
unpack`, and the host tests.

## 1. Finding the header: the stub head **[decided, 0.5]**

Every stub begins with a fixed *head*. `src/stubs/common/` emits it, so stub
authors never write it. Word 1 of the vector at the region base always
points at the stub entry, whether that vector was synthesised or patched.
So any reader finds the head the same way: read word 1, and clear the Thumb
bit.

The stub entry `A` is 4-byte aligned. The head is laid out like this:

| Offset | Field | Meaning |
|---|---|---|
| +0 | `B.N` | `0xE000 \| imm11`; branches to `A + 4 + 2*imm11`, the first real instruction, skipping the head |
| +2 | `reserved` u16 | 0; fills the halfword after the branch so the words below are aligned |
| +4 | `magic` u32 | `'DPAK'` |
| +8 | `header` u32 | absolute address of the SLI header |

**The head's length is the branch [decided, 0.5].** It is
`4 + 2*imm11` bytes, so a separate size field would only repeat it.

**The head has no version of its own [decided, 0.5].** There is exactly one
format version: `version` in the SLI header, which `header` points to.
- **Compatible change.** The head grows only by appending fields. Its
  length is the branch, so readers skip what they do not know.
- **Incompatible change.** An incompatible change to the head itself gets a
  new magic.
- **The stub's own ABI** is recorded in the ELF (`.daisypack.info`) for the
  packer, and does not need to be in the flashed bytes.

`header` is a `.word daisypack_end` in the stub source: an `R_ARM_ABS32`
relocation, filled in by the packer's ordinary rebase. Nothing is patched
specially. The stub itself finds the header through the same word.

A reader validates the head by checking:
1. word 1 is odd (Thumb);
2. the halfword at `A` is a `B.N` (top 5 bits `11100`) whose target is at
   least 12 bytes past `A`;
3. `magic` matches;
4. `header` lies inside the image.

It then checks the SLI header's own `magic` and `version`.

A raw `.bin` carries no addresses. To turn word 1 into a file offset, a
reader of one needs the region base: a bootloader knows it (the base is
`0x90040000` for the stock-bootloader Daisy profile, `0x08000000` for the
no-bootloader one). `daisypack info` reads ELFs only, and a reader of the
output ELF needs neither, since the ELF has the addresses.

Who uses this:
- a bootloader that verifies the image before jumping;
- `daisypack info` on an image read back from a board;
- any host tool that has only the `.bin`.

The stub does not need any of them.

## 2. Header

Little-endian, naturally aligned, 36 bytes:

| Field | Type | Meaning |
|---|---|---|
| `magic` | u32 | `'SLI1'` |
| `version` | u16 | format version, 1 |
| `header_size` | u16 | bytes (36); readers skip any extra |
| `app_vectors` | u32 | the app's vector table, for VTOR and the initial MSP |
| `app_reset` | u32 | the app's original reset handler (Thumb bit set) |
| `flags` | u32 | reserved, 0 |
| `seg_count` | u16 | rows in the table |
| `seg_size` | u16 | bytes per row (24) |
| `image_size` | u32 | bytes from the region base to the end of the last payload |
| `image_crc` | u32 | CRC-32 of the whole image |
| `table_crc` | u32 | CRC-32 of the header and the table |

- `image_size` and `image_crc` **[decided, 0.5]** cover the whole image from
  the region base, XIP parts and `0xFF` fill included.
- To verify `image_crc`, read both CRC fields (`image_crc` and `table_crc`)
  as 0. The packer computes `image_crc` first, then `table_crc`, so that
  neither depends on the other.

## 3. Segment rows

The table follows the header. Each row is 24 bytes:

| Field | Type | Meaning |
|---|---|---|
| `lma` | u32 | where the bytes must exist after loading |
| `size` | u32 | bytes at `lma` once loaded |
| `src` | u32 | absolute address of the stored payload (`lma` for in place) |
| `src_size` | u32 | stored bytes |
| `method` | u8 | see section 4 |
| `flags` | u8 | bit 0: the stub checks `crc` after loading |
| `reserved` | u16 | 0 |
| `crc` | u32 | CRC-32 of the `size` bytes at `lma` after loading |

In-place rows (method 0) appear only when a section asks for `verify`;
otherwise in-place content has no row. Sections linked in place are never
compressed.

## 4. Methods

| id | name | stream format |
|---|---|---|
| 0 | in place | none |
| 1 | stored | raw bytes |
| 2 | LZ4 | LZ4 block format, no frame and no size prefix |
| 3 | deflate | raw deflate (RFC 1951), no zlib or gzip wrapper |
| 4 | zero-fill | none: `src` and `src_size` are 0; write `size` zero bytes at `lma` |

## 5. CRC

- CRC-32 is the standard reflected IEEE variant, as `zlib.crc32` computes it
  (initial value and final XOR as in zlib; chaining works).

## 6. Versioning

- `version` and `header_size`, and the rules for adding fields.
