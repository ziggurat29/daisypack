# Self-loading application images (daisypack)

Status: **draft 0.4**, 2026-12-17. A living document for this repo
(`daisypack`, an interim name). It is revised as the implementation proves
or disproves it.

Each claim is marked **[verified]** (checked in source or measured, with the
provenance in section 12), **[decided]** (a design choice), or **[open]**
(section 10).

Changes since 0.3:
- The stub is injected by the tool, not linked into the app.
- The output is an ELF, not a raw image.
- The packer works per section.
- The tool is split into a generic core, target profiles and an app config.
- The stub brings up only what the launcher has not.
- The QSPI wedge is handled by the profile's usable limit, not by a rule.
- This repo is the packager's own project; draft 0.3 was a handoff note.

## 1. Purpose

Let one firmware image put each of its parts where it should live:

- code and data that must run from RAM are copied into RAM, optionally
  decompressed on the way (on the Daisy Seed: AXI SRAM, ITCM, DTCM, and
  later SDRAM);
- code and assets that may stay where they are stored are executed or read
  in place (XIP), from QSPI or internal flash, and never copied;
- the same mechanism works with or without a bootloader in front of it.

The motivating target is the Daisy Seed (STM32H750: 128 KB internal flash,
8 MB QSPI). The tool itself is meant to be generic Cortex-M. Everything
Daisy-specific lives in Daisy target profiles (sections 4.2 and 7).

## 2. Where the responsibility lives **[decided]**

**Self-loading is a fact of the application's startup, not a bootloader
feature.**
- To a bootloader, a self-loading image is an ordinary XIP app: its vector
  table and entry point are in QSPI (or internal flash), and it is started
  like any other.
- The first code the image runs is a small *stub* that is part of the image.
- The stub executes in place, puts the image's sections where they belong,
  and hands off to the application proper.

Why there:

- The same stub works under the stock Daisy bootloader, under an enhanced
  one, and with no bootloader at all. A bootloader feature would cover only
  the first two.
- The image format belongs to whoever builds the image. The packer runs as
  part of the app's build, so changing the format needs no bootloader
  update.
- Stock bootloaders already in the field can boot these images
  **[verified]** (section 7.1).

**The app does not know it is packed [decided, 0.4].** The stub is injected
by the packer after linking (section 5). The app needs no stub object, no
extra linker-script lines and no symbols. Its linker script only decides
which sections run from RAM (section 3.1).

What still belongs to the bootloader, which the image must respect (these
are profile data, section 4.2):

- where the app region starts and how large it may be;
- how DFU and the SD-card path write the image (contiguous, from the region
  start);
- any hand-off state the app reads, such as libDaisy's backup-SRAM
  `boot_info`.

What an enhanced bootloader *may* add, purely optionally: read the header
(section 5.3), verify CRCs before jumping, and stay in DFU if the image is
bad. Nothing in the image requires this.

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
| non-volatile (QSPI, internal flash): XIP code, assets | nothing; the bytes are programmed in place. Optionally CRC-check |
| `> X AT> Y` (e.g. `.data`, `.itcm_text`) | as above, by LMA; app startup copies LMA to VMA |
| `NOBITS` (`.bss` and friends) | nothing; app startup zeroes it |

So a libDaisy `BOOT_SRAM` image is all RAM rows, and `BOOT_QSPI` is all XIP.
Any mix is the same mechanism with more rows.

The packer reads **section headers, not program headers [decided, 0.4]**.
`ld` may put several output sections in one `PT_LOAD`, so methods can be
chosen per section only from section headers. Adjacent sections with the
same method are merged into one row afterwards.

An ELF does not record which addresses are RAM: the linker's `MEMORY` block
is not kept. That is the first reason a target profile exists (section
4.2).

### 3.1 Linker decides placement; packer decides storage **[decided]**

The tool is a post-link **packager**. It cannot move code into RAM: code is
linked to run at its VMA, and the app refers to LMAs directly (e.g. startup
copies `.data` from `_sidata`). So the two jobs are split:

- **Link time (linker script): where each section runs.** A section to be
  expanded at startup is given an LMA in RAM and no flash copy, e.g.
  `.itcm_text : { *fm_opl.o(.text*) } > ITCMRAM`. It may be selected by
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
| Whole app (consumer 1) | libDaisy's `BOOT_SRAM` script, **unmodified**; every section has a RAM LMA | synthesises an entry vector, compresses everything |
| Partial (enhanced-bootloader project) | a normal XIP script plus a few `> ITCMRAM` / `> SRAM` sections | patches the app's reset vector, compresses those sections; the rest stays XIP |

## 4. The tool: core, profiles, app config **[decided, 0.4]**

There are three layers, each changing for a different reason.

### 4.1 Core: generic, never knows the board

- ELF reading and writing: a small struct-based reader/writer in the style
  of `tools/dfupack.py`. It has no `pyelftools` dependency, since
  `pyelftools` cannot write ELF anyway.
- Classifying sections, choosing methods, compressing, laying out the
  output, and checking it (section 6, constraints).
- The header and table format (section 5.3), and the methods.
- The stub's core loop (section 6), as C sources compiled into every
  profile's stub.

Nothing in the core mentions Daisy, QSPI, libDaisy or `boot_info`.

### 4.2 Target profile: facts about a chip, a board and a host

These do not change from one app to the next. A profile is a TOML file
**plus one prebuilt stub binary**. The stub is the core loop and the
profile's hooks, built once when the tool is built. Users therefore need no
ARM toolchain at pack time.

A profile holds:

- **Memory map.** Named ranges, each RAM or non-volatile. The usable limit
  may be smaller than the part: the Daisy profiles stop QSPI short of the
  chip's end (section 7.5).
- **Output region.** The base and limit the packed image must fit in, e.g.
  QSPI `0x90040000` under the stock bootloader, or `0x08000000`/128 KB with
  no bootloader.
- **Stub scratch.** The RAM the stub uses for its stack and any decoder
  work area. No RAM row may load there.
- **Host acceptance rules**, checked at pack time: for example, which ranges
  the stock bootloader accepts for the entry vector's words 0 and 1.
- **The stub binary**, and what its hooks do:
  - *entry*, first thing after reset: may decide the image is already
    loaded and start the app at once (the reset-trick hand-off, section 6);
  - *bring-up*, before loading: whatever loading needs that the launcher
    has not already done, e.g. the FMC and SDRAM for an SDRAM destination;
  - *hand-off*, after loading: e.g. libDaisy's `boot_info` write
    (section 8, rule 4);
  - *failure*, if the image is bad: e.g. reset into the bootloader's DFU.

**The stub brings up only what the launcher has not [decided, 0.4].**
- Whatever started the stub has already set up the memory the stub runs
  from. Under DaisyBootloader the stub executes from QSPI, so QSPI is
  necessarily mapped.
- A layout that needs more than the profile's stub provides is a pack-time
  error. An example is payloads in QSPI while the stub runs from internal
  flash with no bootloader. The stub never guesses.
- A layout like that gets its own profile, with its own stub (section 7.4).

**Profiles are identities; app configs may only narrow them [decided, 0.4].**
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

[app]
vectors = "g_pfnVectors"   # symbol; default comes from the profile
```

Format: TOML, read with `tomllib` (Python 3.11+ stdlib), so it adds no
dependency.

### 4.4 Invocation and output

```
daisypack pack IN.elf -c app.toml -o OUT.elf      # file names from the build system
```

**The output is an ELF [decided, 0.4]:**

- **Loadable content.** The `PT_LOAD` segments cover only non-volatile
  bytes:
  - the input's XIP sections, as linked;
  - one new segment holding the entry vector (if synthesised), the stub,
    the header, the table and the payloads.
- **Flashing.** openocd, STM32CubeProgrammer, `objcopy -O ihex/binary` and
  `tools/dfupack.py` all take it unchanged.
- **RAM sections** are kept in the section table as `NOBITS`. Their symbols
  and debug info stay valid, but no flasher tries to write RAM.
- **Debugging.** `.symtab` and `.debug_*` are copied from the input, so the
  output is also the file to debug with. `e_entry` is the stub's entry.

## 5. On-media layout **[decided; field details open]**

Starting at the output region's base:

```
base:   entry vector        either the app's own (word 1 patched) or a
                            synthesised two-word vector
        app XIP/const sections, if any (as linked)
        stub                (prebuilt, position-independent)
        SLI header          (immediately after the stub)
        segment table
        payloads            (RAM-LMA sections, stored or compressed)
```

The packer fills any gaps with `0xFF`, so DFU writes the image as one
contiguous file.

### 5.1 Entry: synthesise or patch **[decided, 0.4]**

The packer decides from the input, case by case:

- **Region base is free** (e.g. `BOOT_SRAM`: nothing non-volatile at all).
  - The packer writes a two-word vector at the base:
    `{ top of stub scratch, stub entry | 1 }`.
  - The app's vector table is found from the app config or profile (the
    symbol `g_pfnVectors` on Daisy). `app_reset` is its word 1.
- **Region base holds the app's vector table** (an XIP app).
  - The packer rewrites word 1 to `stub entry | 1` and stores the original
    in `app_reset`.
  - `app_vectors` is the base.
  - Word 0 stays the app's initial SP.
- **Region base holds anything else**: a pack-time error.

Either way, the bootloader sees an ordinary XIP app. Under the stock
bootloader, word 1 lands in QSPI, which it accepts (section 7.1).

Faults during the stub go to the app's vector table in the patched case.
Those handlers may live in RAM that is not loaded yet. Accepted: the stub
runs with interrupts masked, and a fault there is already fatal.

### 5.2 Stub binary **[decided, 0.4; build method open]**

- The stub is position-independent. It locates the header PC-relatively, as
  the bytes that immediately follow its own end, so the packer patches
  nothing inside it.
- It has no `.data` and no `.bss`. On entry it sets MSP to its scratch
  stack, so it never depends on the app's word 0.
- Being prebuilt per profile, it carries the profile's hooks and only the
  decoders that profile enables.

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
| `table_crc` | u32 | CRC-32 over header (this field 0) + table |

Segment row:

| Field | Type | Meaning |
|---|---|---|
| `lma` | u32 | where the bytes must exist |
| `size` | u32 | bytes at `lma` once loaded |
| `src` | u32 | absolute address of the stored payload (`== lma` for XIP) |
| `src_size` | u32 | stored bytes |
| `method` | u8 | 0 = in place (XIP; nothing to do), 1 = stored (copy), 2 = LZ4 block, 3 = raw deflate |
| `flags` | u8 | bit 0: verify CRC at boot |
| `reserved` | u16 | 0 |
| `crc` | u32 | CRC-32 of the `size` bytes at `lma` after loading |

XIP sections are never compressed: a compressed one would no longer execute
in place. Method-0 rows are emitted only when a section asks for `verify`.
Otherwise XIP content is absent from the table.

## 6. Stub behaviour **[decided]**

1. Starts as any launcher hands over: clocks at reset values (64 MHz HSI on
   the H7), caches off, MPU off, interrupts masked. Sets MSP to its scratch
   stack.
2. Runs the profile's *entry* hook (usually empty). If it reports the image
   already loaded, skips to step 8.
3. Runs the profile's *bring-up* hook (often empty).
4. Checks `magic` and `table_crc`. On failure, runs the *failure* hook.
5. For each row, in order:
   - method 0: nothing;
   - method 1: copy;
   - methods 2 and 3: decompress `src` into `lma`;

   then verifies if the row is flagged.
6. `DSB`, `ISB`. Undoes anything the stub changed that the app's startup
   assumes is at reset values: clocks, caches. A destination's bring-up, such
   as the FMC, stays up.
7. Runs the profile's *hand-off* hook (e.g. libDaisy's `boot_info`). The
   hook may also not return (the reset trick, below).
8. Sets `VTOR = app_vectors` and `MSP = app_vectors[0]`, then branches to
   `app_reset`. The app runs its normal startup on a near-reset chip.

**Reset-trick hand-off** (the stock bootloader's own method, section 7.1).
This lives entirely in a profile's stub; the core loop and the packer know
nothing of it **[decided, 0.4]**:
- **Hand-off hook (step 7).** Writes a "jump" marker to backup SRAM, cleans
  the D-cache, and resets. It does not return.
- **Entry hook (step 2).** On the next boot, it sees the marker, clears it,
  and reports "already loaded". The core loop then goes straight to step 8
  before touching anything else. RAM survives a system reset, so the loaded
  sections are still there.
- **What it buys.** A stub that sped itself up (PLL, caches) does not have to
  undo that in step 6: the reset does it.
- **Packer's part.** Only the generic constraint: the marker's location is
  part of the profile's stub scratch, so no row may load there.
- **Where it is valid.** Only in profiles with **no** bootloader. Under a
  bootloader, the bootloader runs first after the reset, and nothing
  establishes that it leaves the loaded RAM intact.
- **Default.** Explicit undo (step 6) is the default **[decided, 0.4]**. A
  profile adopts the reset trick only once it has been measured on hardware.

Constraints the packer checks, so the stub need not:

- no RAM row overlaps the stub's scratch, or another row;
- every row lies within the profile's usable memory map;
- the whole image fits the output region;
- the entry vector passes the profile's host acceptance rules.

## 7. Daisy Seed profiles

### 7.1 `daisy-seed-stock-bl`: stock Daisy bootloader **[verified]**

From `shared/bootloader.cpp` at `9ff7783`:

- **Acceptance.** It accepts an image if word 0 (SP) is not in QSPI,
  internal flash or an invalid address, and word 1 (entry) is in AXI SRAM or
  QSPI. A synthesised vector (SP in stub scratch, entry in QSPI) passes, and
  so does a patched XIP vector.
- **QSPI entry.** If the entry is in QSPI it does **no copy**. It resets,
  sets QSPI up in memory-mapped mode, and jumps with clocks at reset values.
  That is the state section 6 assumes.
- **AXI SRAM entry.** If the entry is in AXI SRAM, it copies a fixed 480 KB
  from QSPI into SRAM, whatever the image's size. Self-loading images
  therefore always use a QSPI entry.

The profile's data:
- output region: `0x90040000` up to the usable QSPI limit (section 7.5);
- bring-up: none;
- hand-off: none (the bootloader has written `boot_info`);
- failure: `boot_info.status = INF_TIMEOUT` and reset, i.e. stay in DFU
  (section 8, rule 3).

### 7.2 `daisy-seed-no-bl`: no bootloader

- Output region: internal flash, `0x08000000`, 128 KB.
- QSPI is not set up. Any row whose `src`, or any XIP content, is in QSPI is
  therefore a pack-time error here (section 4.2).
- Bring-up: none.
- Hand-off: the `boot_info` write (section 8, rule 4).
- Failure: system ROM DFU, or halt with an LED code.

Consumer 1's first use fits here: one LZ4 or deflate row into AXI SRAM, and
everything else in internal flash.

### 7.3 Enhanced bootloader

As 7.1. The bootloader may additionally check the header (section 2).

### 7.4 Later: split and SDRAM profiles **[open]**

These are deferred until a consumer needs them and they are tested on
hardware:
- **`daisy-seed-no-bl-qspi`** (working name). The stub runs from internal
  flash and its bring-up hook initialises QSPI memory-mapped mode, so that
  payloads and XIP assets can live in QSPI with no bootloader.
- **An SDRAM destination**, either a variant of an existing profile or a
  hook option. The stub's bring-up starts the FMC and SDRAM. libDaisy's own
  SDRAM init will then run again on live hardware **[open: check harmless
  on hardware]**.

### 7.5 QSPI usable limit

- **The tail.** The Daisy profiles declare QSPI usable only up to a limit
  short of the chip's end (`0x90800000`). The packer never places anything
  in the tail, and rejects an input whose XIP sections reach into it.
- **Why.** This keeps the packed image clear of the end-of-device behaviour
  behind ES0392 erratum 2.7.5. That behaviour was measured in
  daisyseed3libtest001 (items 1, t9, t10): speculative and return fetches
  from code in the last 4 KiB.
- **The app's share.** Protection at run time (the MPU guard) is the app's
  and libDaisy's business, and is fixed there. The stub executes near the
  region base and reads its payloads sequentially, well inside the image.
- **Size [open]:** set it from those measurements, rather than from memory.

## 8. Notes for libDaisy applications

These are not checked by the tool. Mixed XIP and RAM layouts make them
relevant.

1. **libDaisy initialises QSPI again when the vector table is not in QSPI**
   **[verified]**. `DaisySeed::Init()` calls `qspi.Init()` unless `SCB->VTOR`
   is in QSPI. After the stub hands off to a vector table in RAM, QSPI is
   reconfigured during `DaisySeed::Init()`. While that runs, nothing may
   execute or read in place from QSPI, including `DaisySeed::Init()` itself
   and any interrupt handler. Alternatively, keep the app's vector table in
   QSPI so that the reinit is skipped.
2. **Writing to QSPI leaves memory-mapped mode.** Erases and programs
   (settings, banks) switch QSPI to indirect mode.
   - During that time no XIP code may run and no XIP asset may be read.
   - The write path, and every interrupt handler that may run during it,
     must live in RAM; or interrupts must be masked.
   - Failing this is a hard fault that appears only when saving.

   After writing, invalidate the D-cache over the written range before
   reading it through the mapping, if the window is cacheable.
3. **Recovery path.** Under a bootloader, the stub's failure hook is the
   equivalent of libDaisy's `ResetToBootloader(DAISY_INFINITE_TIMEOUT)`:
   write `boot_info.status = INF_TIMEOUT` to backup SRAM and reset. Every
   reset also passes through the bootloader's DFU window, so a broken stub
   never bricks the board under 7.1.
4. **libDaisy believes a bootloader exists whenever the app runs from RAM**
   **[verified in source; effect not measured]**.
   - **What libDaisy does.** `DaisySeed::Init()` reads
     `System::GetBootloaderVersion()`. That returns `NONE` only if
     `SCB->VTOR` is in internal flash. Otherwise it reads
     `boot_info.version` from backup SRAM (`.backup_sram`, `0x38800000`).
   - **With and without a bootloader.** Under a Daisy bootloader that word
     holds `v6_1`, written by the bootloader on every boot. With **no**
     bootloader nothing writes it, and after power-on it may well read `0`,
     which is `Version::LT_v6_0`.
   - **The effect.** With `LT_v6_0`, and VTOR not in internal flash,
     `DaisySeed::Init()` sets `syscfg.skip_clocks = true`. The app then
     keeps the reset clocks (64 MHz HSI), so audio and USB timing would be
     wrong. It also skips the LED, test-point and SDRAM init.
   - **Fix: the no-bootloader profile's hand-off hook** does what the
     bootloader's `startup_process()` does:
     - enables backup-SRAM access (`PWR->CR1 |= DBP`, BKPRAM clock on);
     - writes `boot_info.version = v6_1` (value `3`);
     - writes `boot_info.status = INVALID` (`0`).
   - **Reference values**, from `src/sys/system.h`:
     - layout: `{ u32 status; u32 data; u32 version; }`;
     - status: `INVALID 0`, `JUMP 0xDEADBEEF`, `SKIP_TIMEOUT 0x5AFEB007`,
       `INF_TIMEOUT 0xB0074EFA`;
     - version: `LT_v6_0 0`, `NONE 1`, `v6_0 2`, `v6_1 3`.
   - **Consequence.** In that profile, `ResetToBootloader(DAISY...)` just
     resets into the stub, which is harmless.

## 9. Compression **[verified figures; choice open]**

Measured on consumer 1's `-O2` `BOOT_SRAM` image (145,944 B), 2026-12-17:

| Method | Stored | Ratio | Decoder (literature) |
|---|---|---|---|
| none | 145,944 B | 100% | 0 |
| LZ4 HC (level 12, block) | 110,929 B | 76% | ~116 B |
| LZSS 12/4 (estimate, no decoder written) | 113,096 B | 77% | ~156 B |
| raw deflate (level 9) | 96,669 B | 66% | ~1.5-3 KB |
| LZMA | 84,840 B | 58% | ~5-8 KB + ~16 KB RAM |
| LZMA + ARM-Thumb BCJ | 83,047 B | 57% | same |

Default plan: LZ4 first (smallest decoder, fastest to bring up), with
deflate as the second method. The method byte keeps both available per
section. The decoders a profile's stub includes are part of that profile.

## 10. Open questions

- **Decompression time** at reset clocks, from QSPI and from internal flash.
  Is the I-cache needed, or is the stub fast enough without it? (Not
  measured.)
- **Stub PIC build.** A candidate check: link the stub at two bases and
  require identical bytes. Also needed: how the core loop and hooks are
  combined per profile.
- **Deflate work area**: its size, and whether it is stack or a declared
  scratch range.
- **CRC-32**: a software table, or the H7's hardware CRC unit (the stub runs
  before any HAL init). Hardware CRC would be a profile matter.
- **Cacheability of the QSPI window** under this libDaisy's MPU
  configuration. Section 8, rule 2's invalidate depends on it.
- **The largest app** the stock bootloader's DFU and SD paths accept in QSPI.
- **The size of the QSPI tail** (section 7.5).
- **A "leave stored at its flash LMA" option** (`AT> FLASH`) for very small
  RAM sections, where a table row costs more than it saves.
- **The output ELF's section table**: whether the stub, header and payloads
  get named sections (e.g. `.daisypack`) for tools like `size`.

## 11. Project and consumers

### 11.1 Project

This repo (`daisypack`) is the packager's own project. It holds:
- the spec;
- the core (Python);
- the stub sources and the prebuilt stubs per profile;
- the profiles;
- host-side tests and target test apps.

It is developed and proven here, with its own test apps. Consumers use it
unmodified, as a submodule under `3rdpty/`. During co-development, a
consumer can point a path variable (e.g. `DAISYPACK_DIR ?= 3rdpty/daisypack`)
at the sibling working copy instead.

Host requirements: Python 3.11+ (for `tomllib`), and the `lz4` package (for
LZ4 HC). `zlib` is in the stdlib.

Known consumers:

1. **daisyseed3usbaudiotoy** (where this design started). The goal is a
   main-flash-only image, without the Daisy bootloader. It uses libDaisy's
   `BOOT_SRAM` link unmodified; the whole app is one (or a few) compressed
   rows; profile `daisy-seed-no-bl`.
2. **Enhanced DaisyBootloader**: wants the partial/XIP form (profile
   `daisy-seed-stock-bl`, or an enhanced-bootloader variant of it).

### 11.2 Facts about consumer 1, for when it integrates

- **Build.** `./build.sh` runs `make` inside the `ds3-arm` Docker container
  (arm-none-eabi-gcc 14.2.1). The packer needs Python 3.11+ and `lz4`.
  Either add those to the container, or run the packing step on the host
  after the container build.
- **Makefile hooks.** The app's Makefile includes libDaisy's
  `core/Makefile`. That honours `LDSCRIPT ?=` and `APP_TYPE ?=`, so a
  consumer can supply its own linker script without editing libDaisy.
  libDaisy is at `04d73e8` (ziggurat29 fork, `integration` branch).
- **Optimisation pitfall, measured.** An `OPT=-Os` on the make command line
  overrides target-specific `OPT` assignments for individual objects. Set
  the global `OPT` inside a makefile instead.
- **Image layout** under today's `BOOT_SRAM` link, from
  `build/ds3usbaudiotoy.map`:
  - `.isr_vector` + `.text` at `0x24000000` (0x235e0 B);
  - `.data` 0x404 B (VMA DTCM `0x20000000`, LMA in SRAM at `0x24023614`);
  - `.bss` 0xc650 B in DTCM;
  - `.sram1_bss` 16 KB at `0x30000000` (D2, the MPU's 32 KB non-cacheable
    region; DMA buffers).

  Every loadable section has a RAM LMA, so the whole image packs. The region
  base is free, so the entry vector is synthesised (section 5.1).
- **Startup.** libDaisy's `core/startup_stm32h750xx.s`: `Reset_Handler` is
  `.weak`. It copies `.data` from `_sidata`, zeroes `.bss`, then calls
  `SystemInit`, `__libc_init_array` and `main`.
- **Largest objects** (text+rodata, `-O2`): `fm_opl.o` 18.7 KB,
  `fm_synth.o` 9.4 KB, HAL RCC-ex 6.9 KB, HAL DMA 5.7 KB, default bank
  4.7 KB. The hot per-sample code is the FM core (`fm_opl.c`, `fm_op.c`,
  `fm_env.c`).
- **Flashing internal flash** is done over SWD with STM32CubeProgrammer, with
  no external loader (`flash.sh` has the CLI invocations for QSPI). This
  erases the Daisy bootloader; `./flash.sh boot` restores it.

### 11.3 Suggested first test plan

1. Host only: pack an ELF, unpack it with a Python reference unpacker, and
   compare every RAM-LMA section byte for byte with the input ELF.
2. Host only: compile the stub's C decoders natively and run them on the
   packer's payloads (same comparison).
3. Host only: check the output ELF. `readelf` and `objcopy -O binary` should
   accept it, and the `PT_LOAD` segments should cover exactly the
   non-volatile bytes.
4. Target, smallest app: blink from AXI SRAM, packed with
   `daisy-seed-no-bl`. Then the same app with `daisy-seed-stock-bl` under the
   stock bootloader.
5. Target: a mixed app (XIP code + an ITCM section + a QSPI asset) under the
   stock bootloader, with a patched entry vector. Check section 8's rules 1
   and 2 deliberately.
6. Measure the stub's time from reset to `main` (GPIO toggle + scope, or the
   DWT cycle counter), with and without the I-cache.
7. Consumer 1: the real app, then the audio/USB regression in its README.

### 11.4 Reproducing the compression figures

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

- Stock bootloader behaviour: `ziggurat29/DaisyBootloader` at
  `9ff7783df67c6b234a81d2052a47a4c772ef270c`:
  - `shared/bootloader.cpp`: `startup_process`, `FillTargetMemory`,
    `LoadProgramAndJump`;
  - `shared/bootloader.h`: `SRAM_SPACE` 512 KB, `PROGRAM_SPACE` = SRAM +
    64 KB ITCM.
- libDaisy QSPI reinit: `3rdpty/libDaisy/src/daisy_seed.cpp`,
  `DaisySeed::Init()` (`if(memory != System::MemoryRegion::QSPI)
  qspi.Init(...)`).
- Internal-flash fit for consumer 1 (`APP_TYPE=BOOT_NONE`), 2026-12-17:

  | Build | Size | Fit in 128 KB |
  |---|---|---|
  | all `-O2` | 146,096 B | 15,024 B over |
  | `-Os`, FM core at `-O2` | 132 KB | 4,096 B over |
  | all `-Os` | 127,272 B | fits, 97.1% |
- Compression figures: Python `zlib`, `lzma` and `lz4` 4.4.5, run on
  consumer 1's `build/ds3usbaudiotoy.bin`.
- QSPI end-of-device behaviour (section 7.5): daisyseed3libtest001 commits
  `8724790` (item 1, ES0392 2.7.5), `c1d6b83` and `72b19e0` (t9, t10).
