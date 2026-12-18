# Self-loading application images (daisypack)

Status: **draft 0.6**, 2026-12-17. This is a living document for this repo
(`daisypack`, an interim name). It is revised as the implementation proves
or disproves it. It covers the design and its reasons. The user-facing
material is in `user-guide.md`, `stub-authoring.md` and `format.md`. The
first supported board's specifics are in `src/stubs/daisy-seed/NOTES.md`.

Each claim is marked **[verified]** (checked in source or measured, with the
provenance in section 12), **[decided]** (a design choice), or **[open]**
(section 10).

Pending for 0.7: section 13 proposes assembling the stub at pack time from
a library of components, chosen by per-platform logic. It is under review
and not yet implemented. Section 13.11 adds sources (for example an SD card)
as a later extension of it. Section 13.12 records how the format could
serve a resident loader that runs apps from a file system on board flash.

Changes since 0.5:
- This document is now platform- and project-neutral. The Daisy Seed
  profiles, its bootloader and the libDaisy notes moved to
  `src/stubs/daisy-seed/NOTES.md`. Notes about particular consumers left
  the repo.
- The stub head (a `B.N` over a magic and a header pointer) is added, and so
  are `image_size` and `image_crc` (sections 5.2, 5.3; `format.md`).

Earlier drafts:
- **0.5:**
  - the stub is rebased rather than position-independent;
  - the app is never relocated;
  - the stub ELF describes itself, and the TOML describes the board;
  - `[reserve]` and `--dry-run`;
  - LZ4 is hand-written and the tool uses only the stdlib;
  - the tool is vended as a release bundle.
- **0.4:**
  - the stub is injected;
  - the output is an ELF;
  - packing is per section;
  - the core/profile/app-config split;
  - the stub brings up only what the launcher has not.

## 1. Purpose

Let one firmware image put each of its parts where it should live, on a
Cortex-M with little internal flash, larger external or internal RAM, and
possibly external memory-mapped flash:

- code and data that must run from RAM are copied into RAM, optionally
  decompressed on the way;
- code and assets that may stay where they are stored are executed or read
  in place (XIP), and never copied;
- the same mechanism works with or without a bootloader in front of it.

The motivating case is firmware that does not fit the part's internal flash
as linked: around 146 KB at `-O2` against 128 KB. Compressed and expanded
into RAM at boot, it does fit. The second case is an app that wants
a few hot sections in tightly-coupled RAM, while the rest stays XIP.

The tool is generic Cortex-M. Everything specific to a board, its bootloader
or its runtime library lives in that board's target profiles (section 4.2).
The first board supported is the Daisy Seed (STM32H750).

## 2. Where the responsibility lives **[decided]**

**Self-loading is a fact of the application's startup, not a bootloader
feature.**
- To a bootloader, a self-loading image is an ordinary XIP app: its vector
  table and entry point are in non-volatile memory, and it is started like
  any other.
- The first code the image runs is a small *stub* that is part of the image.
- The stub executes in place, puts the image's sections where they belong,
  and hands off to the application proper.

Why there:

- The same stub works under any bootloader that can start an XIP app, and
  with no bootloader at all. A bootloader feature would cover only the
  bootloaders that implement it.
- The image format belongs to whoever builds the image. The packer runs as
  part of the app's build, so changing the format needs no bootloader
  update.
- Bootloaders already in the field can boot these images, as long as they
  start XIP apps. The Daisy Seed's stock bootloader does **[verified]**
  (`src/stubs/daisy-seed/NOTES.md`).

**The app does not know it is packed [decided].** The stub is injected by
the packer after linking (section 5). The app needs no stub object, no extra
linker-script lines and no symbols. Its linker script only decides which
sections run from RAM (section 3.1).

What still belongs to the bootloader, which the image must respect (these
are profile data, section 4.2):

- where the app region starts and how large it may be;
- how the bootloader writes the image (contiguous, from the region start);
- any hand-off state the app reads from the bootloader.

A bootloader *may* additionally read the header (`format.md`), verify the
image before jumping, and refuse to start a bad one. Nothing in the image
requires this.

## 3. Image model **[decided]**

The input is a normally linked ELF. Its linker script alone decides where
everything goes. Every allocated section has two addresses:
- a **load address** (LMA): where its bytes must be stored;
- a **run address** (VMA).

**The rule:** the stub makes each section's bytes exist at its LMA. Moving
anything from its LMA to its VMA is the application's own startup's job, as
it already is for `.data`.

| Section's LMA | Stub's action |
|---|---|
| RAM (per the profile's memory map) | copy or decompress the payload into it |
| non-volatile: XIP code, assets | nothing; the bytes are programmed in place. Optionally CRC-check |
| `> X AT> Y` (e.g. `.data`, `.itcm_text`) | as above, by LMA; app startup copies LMA to VMA |
| `NOBITS` (`.bss` and friends) | nothing by default; app startup zeroes it. Zero-filled if the app config opts the section in (section 3.2) |

So an app linked entirely to RAM gives only RAM rows, and an ordinary XIP
app gives none. Any mix is the same mechanism with more rows.

The packer reads **section headers, not program headers [decided]**. `ld`
may put several output sections in one `PT_LOAD`, so methods can be chosen
per section only from section headers. Adjacent sections with the same
method are merged into one row afterwards.

An ELF does not record which addresses are RAM: the linker's `MEMORY` block
is not kept. That is the first reason a target profile exists (section
4.2).

### 3.1 Linker decides placement; packer decides storage **[decided]**

The tool is a post-link **packager**. It cannot move code into RAM: code is
linked to run at its VMA, and the app refers to LMAs directly (e.g. startup
copies `.data` from `_sidata`). So the two jobs are split:

- **Link time (linker script): where each section runs.** A section to be
  expanded at startup is given an LMA in RAM and no flash copy, e.g.
  `.itcm_text : { *dsp_core.o(.text*) } > ITCMRAM`. It may be selected by
  object file, by input-section name, or by attribute
  (`__attribute__((section(".ramfunc")))`). Everything else is linked
  normally and stays in place (XIP code, consts, assets).
- **Pack time (packer): how RAM-LMA bytes are stored.** For each section
  whose LMA is in RAM, the packer chooses a method (stored, LZ4, deflate),
  places the payload after the non-volatile content, and writes a table
  row. It never touches a section whose LMA is non-volatile: that section is
  linked to run, or be read, at exactly that address.

Nothing in the app ever refers to the stored payloads (only the stub does),
so the packer is free to compress and place them.

Two uses of the same mechanism:

| Use | Linker script | Packer |
|---|---|---|
| Whole app | a script that links everything to RAM (e.g. libDaisy's `BOOT_SRAM`), **unmodified** | synthesises an entry vector, compresses everything |
| Partial | a normal XIP script, plus a few sections in tightly-coupled or other RAM | patches the app's reset vector, compresses those sections; the rest stays XIP |

### 3.2 What the app's startup still does **[decided]**

The stub makes bytes exist at each section's LMA, before the app's reset
handler runs. So a section linked straight into RAM, with initialised
contents and no flash copy, needs no copy loop in the app's startup:

```
.dtcm_data : { *(.dtcm_data*) } > DTCMRAM AT> DTCMRAM
```

This replaces the usual chore of adding a `_si`/`_s`/`_e` triple and a loop
to `startup.s` for each extra initialised RAM section. Two things are left
to the app:

- **`VMA != LMA` copies.** A section whose LMA is non-volatile (e.g. `.data`
  in an XIP link) or a different RAM address is copied by the app's startup,
  as before. Note GNU ld's trap: a section that names only a VMA region,
  following a section with `VMA != LMA`, inherits that offset and silently
  gets a flash LMA. Write `AT> REGION` explicitly.
- **Zeroing `NOBITS` sections.** C requires static objects without an
  initialiser to start at zero, and the app's startup clears `.bss` to do
  that. Extra `NOBITS` sections are not covered by C's rule: a toolchain
  only knows them as names, and the app decides what they mean. Some are
  meant to stay uninitialised: DMA buffers written before they are read,
  large buffers whose clearing costs boot time, `.noinit` state that must
  survive a warm reset, or memory another party owns (e.g. a bootloader's
  hand-off block).

  So zero-filling is **opt-in, per section [decided]**: `zero = true` in the
  section's `[sections."name"]` entry gives it a method-4 row (no payload;
  the stub writes `size` zero bytes at its address). There is no default
  and no wildcard. `zero` is refused on a section with contents, on TLS
  templates, in unavailable RAM, and when combined with `method`.

The layout report ends with a "left to app" line for every `VMA != LMA`
copy and every `NOBITS` section not opted in. It is information, not an
error: `.data` and `.bss` normally appear there, and the app's startup
handles them as it always has.

## 4. The tool: core, profiles, app config **[decided]**

There are three layers, each changing for a different reason.

### 4.1 Core: generic, never knows the board

- **ELF reading and writing**, with a small struct-based reader and writer.
  There is no `pyelftools` dependency, since `pyelftools` cannot write ELF
  anyway.
- **Packing:** classifying sections, choosing methods, compressing, laying
  out the output, and checking it (section 6, constraints).
- **Format and methods:** the header and table (section 5.3), and the
  methods.
  - The compressors are written into the tool (LZ4 by hand, deflate via
    `zlib`), so it is **one Python file using only the stdlib [decided]**.
  - Its output is therefore byte-identical on every machine.
- **Rebasing the stub** (section 5.2): a small "touch-up linker".
- **The stub's core loop** (section 6), as C sources in `src/stubs/common/`,
  compiled into every profile's stub.

Nothing in the core names a board, a memory technology, a bootloader or a
runtime library.

### 4.2 Target profile: facts about a chip, a board and a host

These do not change from one app to the next. A profile is **a TOML file
plus one prebuilt stub ELF** with the same base name. The stub is the core
loop and all of the profile's hooks in one ELF, built once when the profile
is built. Users therefore need no cross toolchain at pack time.

**Each fact lives in exactly one of the two files [decided]:**

- **The stub ELF describes itself.** Some facts are compiled into the stub,
  so it would be a lie to make them editable in a TOML. They live in a
  non-loaded `.daisypack.info` section (and symbols), and
  `daisypack info stub.elf` prints them:
  - the ABI (format) version;
  - the methods it decodes;
  - its scratch range (stack, decoder work area, any reset-trick marker),
    where no row may load;
  - its provenance (git hash, build date).
- **The TOML describes the board and the host.** It holds what the stub does
  not depend on, and stays freely editable:
  - **Memory map.** Named ranges, each RAM or non-volatile. A usable limit
    may be smaller than the part, to keep the image out of a hazardous or
    reserved area.
  - **Output region.** The base and limit the packed image must fit in,
    e.g. a bootloader's app region, or the internal flash with no
    bootloader.
  - **Host acceptance rules**, checked at pack time: e.g. the address ranges
    a bootloader accepts for the entry vector's words 0 and 1.
  - **The default app-vectors symbol** (e.g. `g_pfnVectors`).
  - **The stub's file name** (`stub = "<profile>.elf"`).

The stub's hooks are:
  - *entry*, first thing after reset: may decide the image is already
    loaded and start the app at once (the reset-trick hand-off, section 6);
  - *bring-up*, before loading: whatever loading needs that the launcher
    has not already done, e.g. an external-RAM controller for an
    external-RAM destination;
  - *hand-off*, after loading: e.g. writing state that the app's runtime
    expects a bootloader to have left;
  - *failure*, if the image is bad: e.g. reset into the bootloader's update
    mode.

**The stub brings up only what the launcher has not [decided].**
- Whatever started the stub has already set up the memory the stub runs
  from. A stub executing from external memory-mapped flash finds that flash
  mapped.
- A layout that needs more than the profile's stub provides is a pack-time
  error. An example is payloads in external flash while the stub runs from
  internal flash with nothing to map the external one. The stub never
  guesses.
- A layout like that gets its own profile, with its own stub.

**Profiles are identities; app configs may only narrow them [decided].**
- The stub binary, and therefore what is brought up, defines a profile.
  A different stub is a different profile, never an app-config override.
- A profile may `extends = "<other>"` to share the memory map and change
  only what differs.
- An app config may narrow profile data: a lower region limit, or a
  smaller usable range. It may not widen it, or swap the stub.

### 4.3 App config: one small file per firmware project

The app config holds choices about this one app:

```toml
profile = "daisy-seed-no-bl"

[defaults]
method = "lz4"          # every section whose LMA is in RAM
verify = false

[sections.".itcm_text"]
method = "stored"       # small; not worth a decoder pass

[sections.".data"]
verify = true

[sections.".dtcm_bss"]
zero = true             # NOBITS: the stub zero-fills it (section 3.2)

[app]
vectors = "g_pfnVectors"   # symbol; default comes from the profile

[reserve]                  # ranges the app owns; the packer places nothing here
settings = { start = 0x907F0000, size = 0x10000 }
```

Format: TOML, read with `tomllib` (Python 3.11+ stdlib), so it adds no
dependency.

**`[reserve]` [decided].** The packer places the stub and payloads in space
the app's own linker treated as free (section 5). If the app writes
non-volatile memory at addresses of its own choosing, the ELF cannot reveal
that: for example settings, sample banks or a file system. Such ranges must
be declared here. This is narrowing, so it is allowed (section 4.2).
Otherwise it is up to the app author to leave enough slack, and the dry run
(section 4.4) shows where our part ends.

### 4.4 Invocation and output

```
daisypack pack IN.elf -c app.toml -o OUT.elf      # file names from the build system
daisypack pack IN.elf -c app.toml --dry-run       # layout only, nothing written
daisypack info STUB.elf | OUT.elf                 # a stub's self-description, or a packed image's table
```

**Layout report [decided].** `--dry-run` prints the layout as if packed,
and `--map FILE` writes the same report on a real run. The dry run fails
exactly as a real run would: on overlap, region overflow, or a reserve hit.
The report is in address order:

```
region     0x90040000 .. 0x907FF000   (profile daisy-seed-stock-bl)
app XIP    0x90040000 .. 0x9006A3F0   .isr_vector .text .rodata
stub       0x9006A3F0 .. 0x9006A5C4   daisy-seed-stock-bl.elf (abi 1, stored+lz4)
header     0x9006A5C4 .. 0x9006A63C   4 rows
payload    0x9006A63C .. 0x90073D10   .itcm_text lz4 18,712 -> 12,980
...
end        0x9007B120   used 241,952 / 8,122,368   slack 7,880,416
image      0x90040000 .. 0x9007B120   241,952 B  image_crc 0x...  table_crc 0x...  fill 0xFF 14 B
reserved   settings 0x907F0000 .. 0x90800000   clear
```

(Figures are illustrative.) The app author can read off where our part ends,
and place their own storage clear of it. The `image` line gives the image's
size, both CRCs (section 5.3) and how many `0xFF` fill bytes it holds; a dry
run computes them too, once the stub is built.

**`info` [decided].** The kind of file is detected, not named. A stub (it
has `.daisypack.info`) is checked by the same contract as at pack time, then
described: size, entry, id, ABI, methods, stack, work areas, alignment and
relocation counts. A packed image is read the way an external reader would,
from its `PT_LOAD` bytes alone: the lowest segment address is the region
base, vector word 1 leads to the stub head, and the head to the header. It
prints the vector, the header and one line per row, then checks `table_crc`,
`image_crc` and every row (each decoded, its size and CRC compared). Exit
status is 0 only if all are OK. Any other file is an error.

**The output is an ELF [decided]:**

- **Built fresh.** A new ELF header, program headers and file layout; not
  an in-place patch of the input.
- **Loadable content.** The `PT_LOAD` segments cover exactly the image span
  `[region base, image end)`, every byte of it real file bytes, and nothing
  else:
  - the input's XIP sections, as linked (a section linked with VMA != LMA
    keeps that in its own segment);
  - the entry vector (if synthesised), the stub, the header, the table and
    the payloads;
  - **`0xFF` fill [decided]** for every gap: alignment pads, holes between
    XIP sections, the pad before the stub. ELF cannot express a non-zero
    fill without bytes, and `objcopy -O binary` would write zeros there, so
    the fill is stored. `image_crc` covers it.

  The segments are rebuilt from these pieces, not carried over from the
  input: adjacent pieces with the same VMA - LMA share one `PT_LOAD`.
  Non-`LOAD` program headers (e.g. `PT_ARM_EXIDX`) are kept while the
  sections they cover still have bytes in the output, and dropped otherwise.
- **Section table.** The input's sections keep their order and indices, so
  symbols, relocation sections and debug info stay valid unchanged. New
  sections are appended:
  - `.daisypack` (`ALLOC`, `EXECINSTR`): the stub, header, table and
    payloads, contiguous from the stub's address to the image end;
  - `.daisypack.vector`: the synthesised two-word vector, if any;
  - `.daisypack.fill.0`, `.daisypack.fill.1`, ...: one per `0xFF` gap
    outside `.daisypack`, numbered in address order, so that
    tools that work from sections (`objcopy -O binary`, `size`) see the same
    bytes as those that work from segments. Pads inside `.daisypack` are
    part of it.
- **Flashing.** Any ELF-aware flasher or debugger takes it unchanged, as
  does `objcopy -O ihex/binary`.
- **RAM sections** are kept in the section table as `NOBITS` (same address,
  size, name and flags), and no `PT_LOAD` covers them. Their symbols and
  debug info stay valid, but no flasher tries to write RAM.
- **Debugging.** `.symtab` and `.debug_*` are copied from the input, so the
  output is also the file to debug with. `e_entry` is the stub's entry.
- **Deterministic.** The same input, config and stub give a byte-identical
  output.

## 5. On-media layout **[decided; field details open]**

Starting at the output region's base:

```
base:   entry vector        either the app's own (word 1 patched) or a
                            synthesised two-word vector
        app XIP/const sections, if any (as linked)
        stub                (prebuilt, rebased here by the packer;
                             begins with the stub head)
        SLI header          (immediately after the stub)
        segment table
        payloads            (RAM-LMA sections, stored or compressed)
```

The packer fills any gaps with `0xFF`, so the image can be written as one
contiguous file. The fill is real bytes in the output ELF's `PT_LOAD`
segments (section 4.4), not left implied.

**The app is never relocated [decided].** Nothing the app's linker placed
moves:
- **XIP and const sections** stay exactly where they were linked to run.
  The one exception is the patched word 1 of the vector table (section 5.1).
- **RAM-LMA sections** never had a non-volatile address to begin with. In an
  all-RAM link, `.text` *loads* in RAM. The packer reads their bytes from the
  ELF, stores them as payloads, and leaves their LMA and VMA as the linker
  set them, so every reference in the app stays correct.

The stub, header, table and payloads go **after the highest non-volatile
byte the app occupies in the output region**, in space the app's linker
treated as free. They avoid any `[reserve]` range (section 4.3), and must
end within the region. So the app's link needs no `--emit-relocs` and no
knowledge of the stub. The stub is the only code whose final address is not
known when it is linked, so it is the only thing the packer relocates.

### 5.1 Entry: synthesise or patch **[decided]**

The packer decides from the input, case by case:

- **Region base is free** (e.g. an all-RAM link: nothing non-volatile).
  - The packer writes a two-word vector at the base:
    `{ top of stub scratch, stub entry | 1 }`.
  - The app's vector table is found by symbol, from the app config or the
    profile. `app_reset` is its word 1.
- **Region base holds the app's vector table** (an XIP app).
  - The packer rewrites word 1 to `stub entry | 1` and stores the original
    in `app_reset`.
  - `app_vectors` is the base.
  - Word 0 stays the app's initial SP.
- **Region base holds anything else**: a pack-time error.

Either way, the bootloader sees an ordinary XIP app with its entry in the
output region.

Faults during the stub go to the app's vector table in the patched case.
Those handlers may live in RAM that is not loaded yet. Accepted: the stub
runs with interrupts masked, and a fault there is already fatal.

### 5.2 Stub ELF and rebasing **[decided]**

The stub is an ordinary ELF, linked at address 0 with `--emit-relocs`
(`-q`), and the packer rebases it to its final address. This is the
"touch-up linker" part of the tool. Position-independent code was
considered and rejected: it is fiddly with GCC on Thumb, because function
pointers, switch tables and literal pools can all carry absolute addresses.

The contract, checked by the packer (details in `stub-authoring.md`):

- **Shape.** One loadable segment holding all of `.text` and `.rodata`. No
  `.data`, and no `.bss` (scratch is declared, not allocated). Linked at 0.
- **Relocations.** The packer adds the final base to every `R_ARM_ABS32`
  target. Relocations that are PC-relative within the stub (`R_ARM_THM_CALL`,
  `R_ARM_THM_JUMP*`, `R_ARM_THM_PC*`, `R_ARM_REL32`, ...) already hold, and
  are left alone. Any other relocation type, or one that refers outside the
  stub, makes the packer refuse the stub rather than guess.
- **Head.** The entry begins with a fixed head:
  - a `B.N` over a small block, whose offset gives the head's length;
  - a magic number;
  - a pointer to the SLI header, which holds the only format version.

  Readers that do not run the stub can therefore find the header from
  word 1 of the vector alone (`format.md` section 1). `common/` emits the
  head; authors never write it.
- **Symbols:**
  - `daisypack_entry`: the reset entry (Thumb), 4-byte aligned, at the head.
  - `daisypack_end`: the stub's end. The header is placed exactly here, and
    the stub finds it through this symbol, which the packer relocates like
    any other.
- **`.daisypack.info`:** the self-description (section 4.2). It is not
  loaded and is not copied into the output's loadable bytes.
- **Behaviour.** On entry the stub sets MSP to its scratch stack, so it never
  depends on the app's word 0. It carries all of the profile's hooks, and
  only the decoders that profile enables.

### 5.3 Header and table

Header (little-endian, all fields naturally aligned):

| Field | Type | Meaning |
|---|---|---|
| `magic` | u32 | `'SLI1'` |
| `version` | u16 | format version |
| `header_size` | u16 | bytes, for forward compatibility |
| `app_vectors` | u32 | address of the app's vector table (after loading): VTOR and initial MSP |
| `app_reset` | u32 | the app's original reset handler (Thumb bit set) |
| `flags` | u32 | reserved, 0 |
| `seg_count` | u16 | rows in the segment table |
| `seg_size` | u16 | bytes per row |
| `image_size` | u32 | bytes of the whole image, from the region base to the end of the last payload |
| `image_crc` | u32 | CRC-32 over those `image_size` bytes, with `image_crc` and `table_crc` read as 0 |
| `table_crc` | u32 | CRC-32 over header (this field 0) + table |

CRC-32 is the standard reflected IEEE variant, as `zlib.crc32` computes it
**[decided]**.

**Whole-image check [decided].** `image_size` and `image_crc` cover
everything the image owns, XIP parts and `0xFF` fill included, not only the
loaded rows. They are for readers that check before running, such as a
verifying bootloader (`format.md`). The stub does not check them by default.

The two CRCs would otherwise depend on each other: the image contains the
header, and the header contains `image_crc`. So the packer computes them in
this order:
1. `image_crc`, with both CRC fields 0;
2. then `table_crc`, with `image_crc` filled in and `table_crc` 0.

A verifier of `image_crc` zeroes both fields.

The packer refuses any `[reserve]` range that intersects the image span. A
reserved range is one the app writes at run time, which would break
`image_crc`.

Segment row:

| Field | Type | Meaning |
|---|---|---|
| `lma` | u32 | where the bytes must exist |
| `size` | u32 | bytes at `lma` once loaded |
| `src` | u32 | absolute address of the stored payload (`== lma` for XIP) |
| `src_size` | u32 | stored bytes |
| `method` | u8 | 0 = in place (XIP; nothing to do), 1 = stored (copy), 2 = LZ4 block, 3 = raw deflate, 4 = zero-fill (no payload) |
| `flags` | u8 | bit 0: verify CRC at boot |
| `reserved` | u16 | 0 |
| `crc` | u32 | CRC-32 of the `size` bytes at `lma` after loading |

XIP sections are never compressed: a compressed one would no longer execute
in place. Method-0 rows are emitted only when a section asks for `verify`.
Otherwise XIP content is absent from the table.

## 6. Stub behaviour **[decided]**

1. Starts as a launcher typically hands over: clocks at reset values, caches
   off, MPU off, interrupts masked. Sets MSP to its scratch stack.
2. Runs the profile's *entry* hook (usually empty). If it reports the image
   already loaded, skips to step 8.
3. Runs the profile's *bring-up* hook (often empty).
4. Checks `magic` and `table_crc`. On failure, runs the *failure* hook.
5. For each row, in order:
   - method 0: nothing;
   - method 1: copy;
   - methods 2 and 3: decompress `src` into `lma`;
   - method 4: write `size` zero bytes at `lma`;

   then verifies if the row is flagged.
6. `DSB`, `ISB`. Undoes anything the stub changed that the app's startup
   assumes is at reset values: clocks, caches. A destination's bring-up,
   such as an external-RAM controller, stays up.
7. Runs the profile's *hand-off* hook. The hook may also not return (the
   reset trick, below).
8. Sets `VTOR = app_vectors` and `MSP = app_vectors[0]`, then branches to
   `app_reset`. The app runs its normal startup on a near-reset chip.

**Reset-trick hand-off.** Some bootloaders start apps this way.
This lives entirely in a profile's stub; the core loop and the packer know
nothing of it **[decided]**:
- **Hand-off hook (step 7).** Writes a "jump" marker to memory that survives
  a reset (e.g. backup SRAM), cleans the D-cache, and resets. It does not
  return.
- **Entry hook (step 2).** On the next boot, it sees the marker, clears it,
  and reports "already loaded". The core loop then goes straight to step 8
  before touching anything else. RAM survives a system reset, so the loaded
  sections are still there.
- **What it buys.** A stub that sped itself up (PLL, caches) does not have to
  undo that in step 6: the reset does it.
- **Packer's part.** Only the generic constraint: the marker's location is
  part of the stub's scratch, so no row may load there.
- **Where it is valid.** Only in profiles with **no** bootloader. Under a
  bootloader, the bootloader runs first after the reset, and nothing
  establishes that it leaves the loaded RAM intact.
- **Default.** Explicit undo (step 6) is the default **[decided]**. A profile
  adopts the reset trick only once it has been measured on hardware.

Constraints the packer checks, so the stub need not:

- no RAM row overlaps the stub's scratch, or another row;
- every row lies within the profile's usable memory map;
- the whole image fits the output region, and touches no `[reserve]` range;
- the entry vector passes the profile's host acceptance rules;
- every row's method is one the stub declares it decodes. The stub still
  treats an unknown method byte as a bad image (failure hook), but only as a
  defensive check.

## 7. Board profiles

Each board's profiles, hooks and notes live with its stub, in
`src/stubs/<board>/`. The design above does not depend on any of them.

- **Daisy Seed (STM32H750):** `src/stubs/daisy-seed/`. Its profiles are
  `daisy-seed-stock-bl` (under the stock Daisy bootloader, in QSPI) and
  `daisy-seed-no-bl` (internal flash, no bootloader). Its `NOTES.md` covers
  the bootloader's behaviour, the QSPI usable limit, and notes for libDaisy
  apps.
- **Generic Cortex-M:** `src/stubs/template/`. It has empty hooks, and is
  the starting point for a new board.

## 8. Notes for applications

These are not checked by the tool:

- **Read-in-place hazards.** Anything that reconfigures or writes the
  non-volatile memory the app executes from (or reads assets from) must not
  run from it. Interrupt handlers that may fire meanwhile must not either.
  This was true before packing, but mixed XIP and RAM layouts make it easier
  to get wrong.
- **Run-time writes.** Ranges the app writes at run time must be declared in
  `[reserve]` (section 4.3).
- **Runtime assumptions about the launcher.** A runtime library may infer
  things from where the vector table is, or from state a bootloader is
  expected to leave. The profile's hand-off hook is where such expectations
  are met. For an example, see the libDaisy notes in the Daisy Seed's
  `NOTES.md`.

## 9. Compression **[verified figures; choice open]**

Measured on a 145,944 B Cortex-M7 firmware image (`-O2`, Thumb-2, mixed C
and C++ with HAL and DSP code), 2026-12-17:

| Method | Stored | Ratio | Decoder (literature) |
|---|---|---|---|
| none | 145,944 B | 100% | 0 |
| LZ4 HC (level 12, block) | 110,929 B | 76% | ~116 B |
| LZ4, daisypack's own compressor | 111,121 B | 76% | same |
| LZSS 12/4 (estimate, no decoder written) | 113,096 B | 77% | ~156 B |
| raw deflate (level 9) | 96,669 B | 66% | ~1.5-3 KB |
| LZMA | 84,840 B | 58% | ~5-8 KB + ~16 KB RAM |
| LZMA + ARM-Thumb BCJ | 83,047 B | 57% | same |

Default plan: LZ4 first (smallest decoder, fastest to bring up), with
deflate as the second method. The method byte keeps both available per
section. The decoders a profile's stub includes are part of that profile.

**Both LZ4 sides are ours [decided]:**
- **The compressor** is hand-written in `daisypack.py`, not the `lz4`
  package. LZ4's block format is fixed, so the stub's decoder would accept
  any correct encoder's output, and a mismatch is not the risk. What the
  package would cost is reproducibility: the same ELF would pack to different
  bytes depending on whether it happened to be installed.
- **The decoder** is hand-written in `src/stubs/common/`.
- **Ratio against HC-12 [measured]:** 111,121 B against 110,929 B, 0.17%
  larger, in about 0.1 s. The match finder uses hash chains over the 64 KiB
  window (depth 256) with one-step lazy matching. Depth 4096 gained only
  6 B. Any further gain would need an optimal parse, and would still come
  from our compressor, not a dependency.
- **Reference unpacker.** `unpack_row()` in `daisypack.py` decodes every
  method strictly. It is the host-side oracle for stub tests.
- **Deflate** uses `zlib` on the host (stdlib), and a decoder from `libs/` on
  the stub side when it is added.

## 10. Open questions

- **Decompression time** at reset clocks, and whether the stub should
  enable the I-cache. This is a per-board measurement. The first board's
  figures are in its `NOTES.md` (section 8).
- **Stub build details** are settled for the template stub
  (`src/stubs/common/stub.mk`, `stub.ld`; `.daisypack.info` is the 80 B
  `struct daisypack_info` in `daisypack_stub.h`). The Daisy Seed builds
  several stub variants from one `hooks.c`. Section 13 proposes replacing
  prebuilt stubs with components assembled at pack time.
- **First-fit placement** into gaps between XIP sections, rather than
  strictly after the last one.
- **Scratch placement.** For now, a profile's `[scratch]` table names a RAM
  range (`memory = "dtcm"`, `place = "top"`). The packer puts the scratch at
  its top, sizes it from the stub's `.daisypack.info` (its stack, plus the
  largest work area among the methods used; estimates of 256 B and 2 KB for
  deflate stand in only when the stub is not built), and reports it on a
  `scratch` line. That line shows the range, its size and breakdown, and
  any app areas it harmlessly shares. The scratch top becomes a
  synthesised vector's SP. The packer refuses a scratch that overlaps a
  row, or a NOBITS section other than ones the app's startup re-creates
  (`.bss`, heap, stack). Later, the packer should choose it per app:
  - The stub declares its bounded need: the stack plus the largest decoder
    work area among the methods it includes. That is a few hundred bytes for
    LZ4, about 2-3 KB for deflate, and about 16 KB or more for LZMA.
  - The packer finds a hole: usable RAM that no row loads, or the app's
    NOBITS sections that its startup re-creates (`.bss`, stack, heap).
  - It never uses `.noinit` or hand-off areas, which must survive.
  - To keep this a packer-only change, the stub addresses scratch through
    an absolute symbol that the packer relocates, from the first stub on.
- **Deflate work area**: its size, and whether it is stack or a declared
  scratch range (see scratch placement above).
- **CRC-32 implementation in the stub**: a software table, a bitwise loop,
  or a board's hardware CRC unit (a profile matter).
- **A "leave stored at its flash LMA" option** (`AT> FLASH`) for very small
  RAM sections, where a table row costs more than it saves.
- ~~**The output ELF's section table**~~ **[decided]**: the stub, header,
  table and payloads are one named section, `.daisypack`, with
  `.daisypack.vector` and `.daisypack.fill` beside it (section 4.4).

Board-specific open questions are in each board's `NOTES.md`.

## 11. Project

### 11.1 Repo and bundle

This repo (`daisypack`) is the packager's own project. It is developed and
proven here, with its own test apps.

**The repo and the vended bundle differ [decided].** Users do not take this
repo. They take the **bundle**: one script, plus a TOML and a stub ELF per
profile.

```
daisypack.py
profiles/
  daisy-seed-stock-bl.toml   daisy-seed-stock-bl.elf
  daisy-seed-no-bl.toml      daisy-seed-no-bl.elf
```

- **How it is published.** The bundle is built into `dist/` (gitignored) and
  attached to a GitHub release, once its stubs have been verified on
  hardware. No prebuilt binaries are committed. Each stub records its own
  git hash in `.daisypack.info`, so a file can always be traced to its
  source.
- **How users take it.** They vendor the bundle into their own tree. During
  co-development, a project can point a path variable (e.g.
  `DAISYPACK_DIR`) at this repo's local `dist/` instead.

Repo layout:

```
src/
  tool/daisypack.py      the tool; developed as one file, so vending it is a copy
  stubs/
    common/              stub SDK: core loop, sli.h, hook interface, LZ4
                         decoder, linker-script template, make fragment
    template/            minimal generic Cortex-M stub, empty hooks: where
                         stub authors start
    daisy-seed/          hooks.c, profiles/*.toml, Makefile, NOTES.md
libs/                    third-party submodules (CMSIS, a deflate decoder)
tests/
  host/                  pack + reference unpack, native decoders, output ELF
  apps/                  target test apps, one per code path
docs/
  self-loading-image.md  this design
  user-guide.md          using the tool
  stub-authoring.md      the stub contract; writing and building a stub
  format.md              header and table spec, for readers of packed images
tools/                   dev helpers
```

**Stub directories are self-contained [decided].** Each depends only on
`stubs/common/` and `libs/`, never on another board's directory. Supporting a
new board means copying `template/`, writing its `hooks.c` and profile TOMLs,
and running `make`. This repo builds the Daisy Seed stubs. Other boards'
stubs are their authors' to build.

**Host requirement:** Python 3.11+ (for `tomllib`), and nothing else.

**Test inputs [decided].** No third-party or consumer app ELFs are committed.
The host tests use ELFs built from `tests/apps/`. Those apps are written to
exercise each code path:
- all in RAM;
- mixed XIP + RAM sections;
- a patched vector;
- `[reserve]` ranges;
- each method.

Tests may optionally also run against an external ELF named by an
environment variable, and are skipped when it is not set.

### 11.2 Suggested first test plan

1. Host only: pack an ELF, unpack it with a Python reference unpacker, and
   compare every RAM-LMA section byte for byte with the input ELF.
2. Host only: compile the stub's C decoders natively and run them on the
   packer's payloads (same comparison).
3. Host only: check the output ELF. `readelf` and `objcopy -O binary` should
   accept it, and the `PT_LOAD` segments should cover exactly the
   non-volatile bytes.
4. Host only: rebase a stub ELF to two different bases. Each result must
   match what `ld` produces when the stub is linked at that base directly.
5. Target, smallest app: blink from RAM, packed for a no-bootloader profile.
   Then the same app under a bootloader profile.
6. Target: a mixed app (XIP code + a tightly-coupled-RAM section + an XIP
   asset), with a patched entry vector. Exercise the read-in-place hazards
   of section 8 deliberately.
7. Measure the stub's time from reset to `main` (GPIO toggle + scope, or the
   DWT cycle counter), with and without the I-cache.

### 11.3 Reproducing the compression figures

The `lz4` package here is for measurement only; the tool does not use it.

```python
import sys, zlib, lzma, lz4.block
d = open(sys.argv[1], 'rb').read()
z = zlib.compressobj(9, zlib.DEFLATED, -15)
print(len(d), len(z.compress(d) + z.flush()),
      len(lzma.compress(d, format=lzma.FORMAT_RAW,
          filters=[{"id": lzma.FILTER_LZMA1, "preset": 9}])),
      len(lz4.block.compress(d, mode='high_compression', compression=12,
          store_size=False)))
```

## 12. Provenance

- Compression figures (section 9): Python `zlib`, `lzma` and `lz4` 4.4.5,
  run on the raw `.bin` of the image described there, 2026-12-17.
- Board-specific facts are cited in each board's `NOTES.md`.

## 13. Stubs assembled from components **[proposed]**

Status: proposed 2026-12-18, for review. Nothing here is implemented. When
it is adopted, it replaces the one-prebuilt-stub-per-profile model of
sections 5.2, 6 and 11.1, and those sections will be rewritten to match.

### 13.1 Why

Prebuilt stubs multiply. One board already needs four builds (two hosts,
each with and without timing), and an SDRAM destination doubles that. Every
build carries everything its profile might need, whether or not the app
uses it. Hardware bring-up on the first board showed the kind of thing that
varies per app, not per board:
- a RAM bank that needs its clock turned on before the stub writes to it;
- the FPU, which an app's startup may expect a launcher to have enabled;
- the interrupt state the app inherits;
- external RAM (an SDRAM controller) and, in some layouts, a QSPI mapping.

The packer already rebases and patches a stub. It is a linker of sorts
already. This section makes it one: the stub is **assembled at pack time**
from a library of components, chosen per app, so that an app pays only for
what it uses, and a new decompressor is one new component with nothing else
rebuilt.

### 13.2 The pieces

- **Core.** The fixed part:
  - the head (section 5.2);
  - the header and table checks, `table_crc`, and the row loop;
  - the final jump.

  It calls one function per phase (`entry`, `bringup`, `handoff`,
  `failure`) and one decode function per method id. The packer generates
  those functions (13.4).
- **Components.** Each is one or more functions in a relocatable object
  (`.o`), plus a metadata section, `.daisypack.comp` (13.3). Examples:
  - generic Cortex-M: CRC-32, the LZ4 decoder, a deflate decoder, the FPU
    enable, the I-cache enable, interrupt quiesce, a reset;
  - per chip family: the STM32H7 D2 SRAM clocks, the FMC SDRAM bring-up,
    a QSPI memory-mapped bring-up;
  - per board: failure handlers (an LED code, a reset into a bootloader's
    DFU), and a hand-off that writes a bootloader's shared state.
- **Library.** All of a platform's components, for every host it supports,
  in one `ar` archive (`.a`). The packer reads `ar` itself (the format is
  trivial), so the host still needs nothing but Python.
- **Platform logic.** A Python module per platform (13.5) that decides which
  components go in, with which parameters.

### 13.3 Component metadata

Each object carries a non-loaded `.daisypack.comp` section, so the archive
needs no separate index. It holds:
- the component's name, and its ABI version;
- the phase it joins, if any, and its order within the phase (`after`,
  `before` other names);
- what it **provides**: a method id (a decoder), `failure` (exactly one per
  stub), or a named capability (`crc32`);
- what it **requires**: other components or capabilities. The packer
  closes the set over these, and refuses on a conflict or a cycle;
- its worst-case stack, and its work-area need (decoders);
- its **parameters**: named, typed slots in a parameter block, with
  defaults (an LED port and pin, SDRAM timings, a reset clock). The packer
  writes their values from the profile or the app config, the same way it
  writes the scratch symbols today.

The format is a fixed C struct, like `.daisypack.info`, built from a macro in
the stub SDK, so that component authors never write it by hand.

### 13.4 The linker

The packer links the core and the chosen components into one blob at the
stub's final address:
1. **Select.** Start from the platform module's list (13.5), and close it
   over `requires`.
2. **Generate glue.** For each phase, a call list in the declared order. For
   decoding, a table from method id to decode function. The glue is
   generated data and a small fixed dispatcher in the core, not generated
   code.
3. **Lay out.** The core first (its head is the entry), then the components
   in a deterministic order, each section aligned as its object requires.
4. **Resolve and relocate.** Global symbols are resolved across the chosen
   objects. An unresolved reference names the component that needs it.
5. **Report.** Every component, its size, and why it is in (13.7).

**Limits, to keep the linker small.** Components are Thumb-2, built with
`-Os -ffunction-sections -fdata-sections`, freestanding, with no `.data`,
`.bss`, small-data or GOT, and only these relocations:
- `R_ARM_ABS32`;
- `R_ARM_THM_CALL`, `R_ARM_THM_JUMP24`, `R_ARM_THM_JUMP11`,
  `R_ARM_THM_JUMP8`;
- `R_ARM_THM_MOVW_ABS_NC`, `R_ARM_THM_MOVT_ABS`;
- `R_ARM_REL32` within the blob.

Anything else is refused with the component's and the section's name. A
`check-component` command (the planned `check-stub`, generalised) applies
the same rules at build time, so an author finds out before a user does.
Within an object, the packer may drop unreferenced function sections, as
`--gc-sections` does.

### 13.5 Platform logic: the smart linker

There is no universal rule engine. The generic core keeps everything that is
the same everywhere:
- reading ELFs;
- planning rows, compressing, and linking;
- writing the output;
- CRCs, `info` and the report.

Each platform supplies a Python module behind a small, versioned interface.
It is given the app ELF, the merged profile and the app config, and it
returns:
- the component list, and a reason for each entry;
- parameter values;
- the interrupt hand-off policy (13.6);
- any extra checks, as errors or warnings (for example, refusing an entry
  vector the platform's bootloader would reject).

Its rules can be as specific as the platform warrants. For example, on the
Daisy Seed:
- **Clocks.** A row that loads into D2 SRAM requires `d2sram_clock`.
- **External RAM.** A row into SDRAM requires `fmc_sdram`, with timings
  from the profile.
- **FPU.** A no-bootloader host, with an app whose ELF attributes say
  hard-float, requires `fpu_enable`. libDaisy's RAM-app startup skips
  `SystemInit` (`NOTES.md`).
- **Bootloader state.** A no-bootloader host, with an app that has
  libDaisy's `boot_info` in `.backup_sram`, requires the `boot_info`
  hand-off.
- **Decoders.** One for each method the rows actually use.

A profile can also declare dependencies directly (`requires = [...]` on a
memory range, say). The module decides what such a declaration means for
its platform.

**Explicit overrides.** An app config can add or remove components, and set
parameters:

```toml
[stub]
add = ["irq_quiesce"]
remove = ["fpu_enable"]   # this app enables the FPU itself
[stub.params]
led = "PC7"
```

Removing a component that another component requires is an error, which
names both. The report marks every override.

### 13.6 Interrupts at the hand-off

The stub always runs masked: the head masks interrupts on its first
instruction. What matters is the state the app inherits. There are three
policies, chosen by the platform module, and overridable in the app config:
- **`restore`**: the launcher's PRIMASK, as today. With no launcher, this
  is the reset state (unmasked, nothing enabled), which is what ordinary
  startup code and HAL-based apps expect. They often never unmask anything
  themselves; a HAL tick runs on the SysTick interrupt.
- **`quiesce`**: stop SysTick, disable and clear every NVIC line, then
  unmask. The app starts as if from reset, even after a launcher that left
  sources running and pending.
- **`masked`**: leave PRIMASK set. This is correct only for an app that
  unmasks interrupts itself. It is never a default.

**Daisy defaults.** `restore` under the stock bootloader: libDaisy apps
have handlers for what it leaves running. `restore` with no bootloader,
which there equals the reset state.

### 13.6a The stub is transparent; deviations are declared **[proposed]**

Interrupts are one case of a general rule. The app should start as if the
launcher had jumped to it directly, so the stub leaves the processor state
it found. The exceptions are the things the platform changes deliberately,
and each of those is declared, not hidden.

All of this lives in the platform module and its components. The core
never knows what a cache or a clock is. It is overridable in the app
config, as hand-off policies are.

What each piece of state gets:
- **Restored:** state the stub changes only to load faster or more safely,
  for example the cache enables or PRIMASK.
- **Left changed, and declared:** state the app's startup is known to rely
  on a launcher for, or that a loaded row needs. Each component declares
  this in its metadata (for example `leaves = ["d2sram-clocks"]`), and the
  report lists it. On Daisy, today, that means:
  - the D2 SRAM clocks;
  - FPU access with no bootloader, because libDaisy's BOOT_APP startup
    skips SystemInit;
  - backup SRAM write access, for boot_info and the diag words.
- **Set for the app:** what any launcher sets, the vector table address
  and the stack pointer.

**Cache maintenance is not a policy.** On a core with caches, the hand-off
always does it, whatever the enables were at entry or will be after:
1. Clean and invalidate the D-cache, if it is on.
2. Invalidate the I-cache.
3. Barrier, then jump.

Loading only to RAM does not remove the need. The write-back D-cache can
hold the loaded bytes, but the app's instruction fetches, its DMA, and a
CMSIS `SCB_EnableDCache` (which invalidates) all see memory, not the cache.

On Daisy this is measured. A negative-control stub that skips the
maintenance, under a simulated launcher that left both caches on, fails
the self-test. The same stub with the maintenance passes. See the Daisy
NOTES.md, section 8.

Turning caches on *during* the load is a separate matter: an ordinary
component with a large effect (983 ms to 14 ms from QSPI on Daisy). It is
on by default where the platform logic chooses, and the user can switch it
off.

### 13.7 Report and traceability

- **The report.** `--dry-run` and real runs both list the stub as built:
  each component, its size, and why it is there ("row `.rand_table` loads to
  `d2_sram`", "app is hard-float, host runs no `SystemInit`", "app config:
  add"). This is also how the stub's size is explained.
- **Recorded in the output.** A non-loaded section in the output ELF holds:
  - the bundle's name and version;
  - the component list, with each component's name and version;
  - the parameter values.

  `info` shows it, so an image can always be traced to what built it.
- **Debug symbols.** The output ELF carries symbols for the assembled
  stub, so a debugger shows its functions by name. `--emit-stub FILE` also
  writes the assembled stub as its own ELF.

### 13.8 Packaging **[open]**

The proposal is one file per platform, a **bundle**: a zip holding:
- the component library (`.a`);
- the platform module;
- the profiles;
- a manifest with versions.

The packer reads it in memory. Python can import the module straight from
the zip (`zipimport`, in the stdlib), so nothing is extracted. During
development the packer reads the same layout from a directory, through the
same interface.

**Trust.** A bundle contains code that the packer runs. Loading one is
exactly as trusted as running the packer itself, and the user guide will
say so.

### 13.9 Testing

The number of possible stubs grows quickly, so testing is per part:
- **Components:** each is tested alone in the emulator, behind a test core.
- **The linker:** its output for a fixed selection must match `ld`'s link of
  the same objects at the same base, as the rebase test does today.
- **Platform modules:** tested as plain Python. Given these ELF facts and
  this config, they must choose these components and parameters.
- **Hardware:** a few combinations per platform. The current target cases
  (`tests/target/`) are the regression gate: a stub assembled from
  components must pass them as today's prebuilt stubs do.

### 13.10 Migration

1. Split today's Daisy stubs into a core and components, and add the linker
   and the archive reader. Behaviour stays the same: the assembled stubs
   must pass the ten hardware cases.
2. Add the platform module interface, and the Daisy module with the rules
   above. Remove `--stub` and the prebuilt stub ELFs from the profiles.
3. Add explicit overrides and the hand-off policies.
4. Add the SDRAM component.
5. Add the deflate decoder, as the first component-only compressor.
6. Measure the I-cache component for decoding from QSPI.
7. Decide the bundle form (13.8).

Sources (13.11) come after all of these.

### 13.11 Sources: where the stored bytes come from **[proposed; later]**

Status: proposed 2026-12-18, so that the steps above leave room for it. It
is to be built after them.

Today every row's bytes are read through a pointer, from memory-mapped
flash. That is one **source**, and it costs no code. A source is a second
axis next to the decoders: a decoder says how the bytes are encoded, and a
source says where they are read from. The first non-trivial source in mind
is an **SD card** (on the STM32H7, the SDMMC peripheral).

**Why.** Many apps run entirely from RAM, so they have nothing to execute
in place. For those, flash only has to hold the stub, and the rest can come
from a card. XIP then becomes a per-row design decision by the app, not a
fact of the board:
- a row the app wants in place stays in memory-mapped flash;
- every other row may come from the card.

The packer refuses an `xip` row that the config assigns to a block source.

**Shape, in component terms.**
- A source component provides a read function, `read(offset, dst, len)`,
  for a named source. Memory-mapped flash stays the built-in default, and it
  needs no component.
- A row records which source its bytes come from. That costs a few bits of
  the row's spare fields, or a per-source table in the header. This is a
  format change, so it needs a format version step.
- The platform logic pulls a source in when a row uses it, as it does for
  decoders. The source then requires its own bring-up (peripheral clock,
  pins, card init) through the usual `requires`.

**Where encoded data goes before decoding.** A block source cannot be read
through a pointer. The choices are:
- **stored rows:** read straight into the destination;
- **compressed rows:**
  - into a staging buffer: free RAM that the packer already knows about,
    a D2 bank, or SDRAM;
  - into the tail of the destination, decoding in place with a safety
    margin (LZ4 allows this);
  - through a streaming decoder.

The packer chooses per row and reports the choice. It refuses when no
choice fits.

**Two forms, to decide at that time [open]:**
- **App-bound.** `pack` writes two outputs: a small flash image (stub,
  header, table, and any XIP rows) and a payload file for the card. The
  image CRC binds them, so the stub refuses a card file that is not its
  own. This stays within daisypack's scope as a post-link packer.
- **Loader-bound.** One resident loader in flash loads any packed image
  from the card, which makes it a small bootloader or OS. That is a
  different product. The image format could still be what such a loader
  reads.

**Questions for that time [open]:**
- **DMA reach.** The SD controller's DMA may not reach every RAM bank
  (tightly coupled memory especially). Rows there need polled reads or a
  bounce buffer. Measure this per chip.
- **Card layout.** A file system (read-only FAT; ChaN's FatFs has a
  permissive licence), or a raw partition or offset with no file system.
- **Cost.** The stub grows by the driver and any file system. Card init
  adds time to every boot. Both go in the report.
- **Failure policy.** No card, the wrong file, or a read error. This goes
  to the platform's `failure` component, as today.
- **Overlap.** Compare it with what a platform's own bootloader already
  does from a card, so it adds something rather than duplicating.

### 13.12 A file system on board flash, and where this leads **[proposed; later]**

Status: recorded 2026-12-18, so the design keeps room for it. Much of this
belongs to a resident loader or OS, the loader-bound form of 13.11, which
is a separate product. This section says what the self-loading format and
its components give such a product, and what they must not rule out.

**The idea.** A partition of the board's external NOR flash (on Daisy, the
QSPI chip), or all of it, holds a file system instead of one mapped image.
Its files are:
- several packed apps;
- arbitrary data: configs, synth banks, media assets.

A resident layer lives in on-chip memory, for example an RTOS in ITCM, and
the selected app runs from RAM (AXI, or SDRAM where fitted). Which app is
loaded first is a persistent setting on the volume, like an `autoexec`.

**Reading needs almost nothing.** When the flash is memory-mapped, a file
system on it can be read through plain pointers. The memory-mapped source
of 13.11 is enough, plus a small read-only file system walker:
- Under a launcher that leaves the flash mapped (the stock Daisy bootloader
  does), no flash driver is needed at all.
- Otherwise a flash-init component maps it.

On a memory-mapped source, a file is a contiguous run of bytes or a chain
of runs, so a row's bytes can be read in place.

**Writing belongs to the running system, not the loader.** It needs the
flash's indirect (command) mode and sector erases. Mixing that with
memory-mapped access, and above all with execution from the same flash, is
hazardous on the STM32H7: there are errata, and speculative fetches can
touch the mapped window without being asked to. Apps that run entirely
from RAM make writing much safer. This is one more reason to treat XIP as
a per-app choice (13.11) and not a given.

**Which file system [open]:**
- **FAT.**
  - For: the device can appear to a PC as a USB drive, so apps and assets
    are dragged and dropped. FatFs, and its small read-only sibling, have
    a permissive licence.
  - Against: FAT was not designed for NOR flash. It has no wear levelling,
    it rewrites its allocation tables often, and it is fragile on power
    loss.
  - Against, when shared over USB: mass storage gives the host raw blocks,
    not files. The host caches and writes the file system with no way to
    coordinate with the device's own access, so the two cannot safely use
    the volume at once. The usual answer is exclusive modes:
    - while the device owns the volume, the host sees a drive with its
      medium ejected;
    - the device presents the medium only after it has released the volume
      (unmounted, nothing open);
    - when the host ejects it, the device remounts from scratch, keeping
      none of its earlier cached state.
- **A file-level USB protocol** (MTP, or a vendor class) avoids the block
  sharing problem. The device keeps sole ownership of its file system and
  serves files, so the on-device format can be anything, including a
  flash-native one. The costs are more device code and weaker host support
  for drag and drop (MTP is well supported on Windows and Linux, less so on
  macOS).
- **An SD card (13.11) mostly avoids both problems:**
  - A card has its own controller doing wear levelling, so FAT, its native
    format, suits it.
  - The board normally owns it. Files reach it by moving the card to a PC,
    not by sharing over USB.
  - If the firmware does present the card to the host as a separate
    volume, for drag and drop (a valid use), the exclusive-mode rule above
    applies to it.
- **A flash-native file system**, for example littlefs (BSD licence).
  - For: wear levelling, and safe on power loss.
  - Against: a PC cannot mount it directly. Transfers go through the
    device (a USB class that it serves, or a tool).
- **Both:** a flash-native volume for the system, and a small FAT area
  only for drag-and-drop exchange.

**Selecting the app at boot (the `autoexec`).** A small config file on the
volume names the app to load. The on-chip loader honours it, but must
always have a way out:
- a button held at reset gives a menu, or the update mode (DFU);
- a missing or invalid file falls back to a default, or to the update
  mode;
- a boot counter in memory that survives reset (backup SRAM on Daisy)
  stops auto-loading an app that crashes in a loop.

**What daisypack supplies to such a system:**
- **The app file format.** A packed image is self-describing: rows,
  methods, CRCs, the entry point and the vector table. A resident loader
  can load one from a file with the same code a stub uses.
- **The packer,** unchanged: it is still a post-link tool.
- **Components** (13.2): the decoders, cache handling, memory bring-up and
  the hand-off are reusable inside a resident loader. They are built to be
  linked into something else, so this costs nothing extra.

**What it adds that daisypack does not have [open; that product's
design]:**
- **An interface from apps to the resident layer:** a services table or
  system calls.
- **Where apps live in memory:** fixed addresses per app (simple, and what
  the format describes today), or relocatable apps (the packer could keep
  relocations, as it already does for stubs).
- **Who owns** which memory, interrupts and peripherals while an app runs.
- **Returning to the resident layer** when an app ends or faults.

**Constraints on daisypack now, so as not to rule this out:**
- Keep the format free of assumptions about where the bytes came from (the
  sources axis of 13.11).
- Keep the components free of stub-only assumptions, so a resident loader
  can link them.
- Keep the format's version and extension rules (spare row fields, header
  size) so later fields, such as a source id or relocations, fit without
  breaking old readers.
