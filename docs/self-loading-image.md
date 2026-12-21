# Self-loading application images (daisypack)

Status: **draft 0.7**, 2026-12-20. This is a living document for this repo
(`daisypack`, an interim name). It is revised as the implementation proves
or disproves it. It covers the design and its reasons. The user-facing
material is in `user-guide.md`, `stub-authoring.md` and `format.md`. The
first supported board's specifics are in `src/stubs/daisy-seed/NOTES.md`.

Each claim is marked **[verified]** (checked in source or measured, with the
provenance in section 12), **[decided]** (a design choice), or **[open]**
(section 10).

Section 13 covers assembling the stub at pack time from a library of
components. That part is built (the stub is linked at pack time, and a
platform bundle is the vended form); its status line says what is still
proposed. Section 13.11 adds sources (for example an SD card) as a later
extension of it. Section 13.12 records how the format could
serve a resident loader that runs apps from a file system on board flash.

Changes since 0.6:
- **Scope** (section 1): Cortex-M, ARMv7-M and later. Another architecture
  would be a sibling project that reuses the design (13.13).
- **The stub is linked at pack time** from a library of components (13).
  A prebuilt stub ELF (`--stub`) remains the alternative. `unpack` rebuilds
  the input ELF from a packed one (13.7a).
- **Methods:** deflate is added, with a table-driven decoder. RAM rows may
  load into SDRAM: a memory range can require a component that starts it.
- **Hand-off** (13.6): profiles state what the launcher leaves and what the
  app needs, and the interrupt policy (`restore` or `quiesce`). The report
  says what each component leaves (4.4).
- **A CPU check** reads `.ARM.attributes` from the library and the app (13.8).
- **The release form is a platform bundle,** a `.dpb` file (13.8). It holds
  the objects, the profiles and a manifest naming a default profile, and it
  is found beside the tool.
- **The short invocation** (4.4):
  - `pack` is the default command;
  - the output name and the app config are optional;
  - with no profile named, the profile is the one that fits the ELF, or the
    bundle default when several do;
  - `--method` and `--verify` work without a config, and a profile may carry
    its own `[defaults]`;
  - a method must be one the tool encodes and the bundle decodes.
- **Measured:** an unchanged libDaisy RAM app runs packed under both Daisy
  profiles, with and without the bootloader (`NOTES.md` section 7, item 4).

Earlier drafts:
- **0.6:**
  - this document became platform- and project-neutral: the Daisy Seed
    profiles, its bootloader and the libDaisy notes moved to
    `src/stubs/daisy-seed/NOTES.md`;
  - the stub head (a `B.N` over a magic and a header pointer), and
    `image_size` and `image_crc` (sections 5.2, 5.3; `format.md`).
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

**Scope: Cortex-M, ARMv7-M and later [decided 2026-12-20].** The core
assumes a 32-bit ARM ELF, Thumb relocations in the stub linker, the
Cortex-M vector table and a hand-off that sets MSP and VTOR. ARMv6-M parts
(Cortex-M0, M0+) are out of scope for now: VTOR is absent or optional
there. Other architectures (Xtensa, RISC-V) are not a new platform but a
new architecture; they would be a sibling project that reuses this design
and the CPU-independent part of the host tool, not a plug-in (section
13.13). The name stays `daisypack`; the docs state the scope.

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
plus a way to get its stub**. By default (13) the TOML names a component
library, `stub_library = "daisy-seed.a"` (relative to the TOML), and lists
the stub's `components`; the packer links the stub from the library at pack
time, for each image. The stub is the core loop and the profile's hooks, in
one blob. Users need no cross toolchain at pack time, because the packer does
the linking itself. The older form is a prebuilt stub ELF, an `ld` link of the
same components, which `pack --stub PREBUILT.elf` still takes as the
override (and a profile may still name with `stub = "<profile>.elf"`).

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
  - **Where the stub comes from:** `stub_library = "<platform>.a"` and the
    `components` list (13.4), or, for a prebuilt stub, `stub = "<profile>.elf"`.
    The two are exclusive.
  - **Hand-off state.** An optional `[handoff]` table with two lists of
    tags: `launcher_leaves` (state the launcher already leaves set when it
    jumps) and `needs` (state an app on this profile needs at hand-off).
    See 13.6a.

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
daisypack IN.elf                                  # pack; writes IN.packed.elf beside IN.elf
daisypack IN.elf --method deflate --verify        # the same, choosing the method and row CRC checks
daisypack IN.elf --profile NAME                   # name the profile instead of choosing it by fit
daisypack pack IN.elf -c app.toml -o OUT.elf      # an app config for fine control; names from the build system
daisypack pack IN.elf -c app.toml --dry-run       # layout only, nothing written
daisypack info STUB.elf | OUT.elf | B.dpb         # a stub's self-description, a packed image's table, or a bundle
daisypack unpack OUT.elf -o APP.elf               # the app ELF OUT.elf was packed from (13.7a)
daisypack check-library LIB                       # statically check a component library or bundle
daisypack bundle --stub-library L.a --profile-dir D --platform P --version V \
                 --default-profile NAME -o B.dpb  # make a platform bundle (13.8)
```

**The short form [decided 2026-12-20].** `pack` is the default command, so
it can be left out. Without `-o`, the output is `<stem>.packed.elf` beside
the input. Without `-c`, there is no app config: the tool's and the profile's
defaults apply, and `--method` and `--verify` may set the two common choices.
`-c` and `--profile` are exclusive.

**Which profile [decided 2026-12-20].** Profiles are looked for in
`--profile-dir` directories, `--bundle` bundles, `$DAISYPACK_PROFILES`,
`$DAISYPACK_BUNDLES`, `<tool dir>/profiles`, and the `*.dpb` files beside the
tool (sidecars; only when there is no `--bundle` and no `$DAISYPACK_BUNDLES`).
- With `-c`, the config names the profile.
- With `--profile`, that name is used.
- With neither, the candidates are the profiles of the one bundle in effect.
  The tool keeps those whose memory map holds every loadable section of the
  ELF, judged by address only, not by size:
  - one fits: it is used;
  - several fit: the bundle's `default_profile` is used, if it is one of them;
  - otherwise the pack stops and lists the candidates.

  An app that runs entirely from RAM fits both a bootloader profile and a
  no-bootloader one, so the default decides, and the report says so.

**Which method [decided 2026-12-20].** A section's method comes from, in
order: its `[sections."NAME"]` entry, `--method`, the app config's
`[defaults]`, the profile's `[defaults]`, and the tool's fallback, lz4.
In-place sections are never compressed. Zero-filled sections are chosen
per section (`zero = true`). Every method the rows use must be one the tool
can encode and the library or bundle can decode, or the pack stops before
compressing anything.

**Already-packed input [decided].** `pack` (and `--dry-run`) refuses an
input that is already a daisypack output, naming the stub's address and, for
a linked stub, its id, and pointing at `unpack`. It is detected by any of:
a section only the packer writes (`.daisypack`, `.daisypack.src`,
`.daisypack.vector`, or `.daisypack.stub` in a file without
`.daisypack.info`, which would make it a stub), or, for a copy stripped of
its section table, `e_entry` or the reset word at the lowest `PT_LOAD`
leading to a stub head (B.N, reserved u16, `'DPAK'`, header pointer) whose
header pointer reaches a valid SLI header: magic, version, sizes, and a
`table_crc` that checks. An ordinary app has none of these; a CRC-checked
header does not appear by chance. An app packed with nothing to load is the
input unchanged and is not packed.

**Layout report [decided].** `--dry-run` prints the layout as if packed,
and `--map FILE` writes the same report on a real run. The dry run fails
exactly as a real run would: on overlap, region overflow, or a reserve hit.
The report is in address order:

```
region     0x90040000 .. 0x907FF000   (profile daisy-seed-stock-bl)
profile    daisy-seed-stock-bl from .../profiles/daisy-seed-stock-bl.toml
method     lz4 (app config)
vector     0x90040000 .. 0x90040008   patched: app vector table, word 1 -> stub
app XIP    0x90040000 .. 0x900405AC   .isr_vector .text .data
stub       0x900405B0 .. 0x90040A7C   daisy-seed.a (1,228 B, 'daisy-seed-stock-bl:a1062c3f', ABI 1; decodes lz4, stored, xip, zero)
  cpu      library v7E-M, app v7E-M: ok
  linked   daisy-seed.a: dispatch=generated decoders=used layout=packed
  comp     head             v1      36 B  always
  comp     core             v2     224 B  always
  comp     ds_d2sram_clock  v1      28 B  profile
  comp     ds_fail_dfu      v1      60 B  profile
  comp     ds_cache_enable  v1      66 B  profile
  comp     ds_cache_handoff v1     128 B  profile
  comp     crc32            v1     116 B  needed by core for dp_crc32
  comp     ds_bkp           v1      44 B  needed by ds_fail_dfu for ds_bkp_enable
  comp     ds_cache_util    v1     170 B  needed by ds_cache_handoff for ds_dcache_setway
  comp     dec_stored       v1      28 B  decoder for method 1 (stored), which the rows use
  comp     dec_lz4          v1     220 B  decoder for method 2 (lz4), which the rows use
  comp     dec_zero         v1      18 B  decoder for method 4 (zero), which the rows use
  comp     fill             v1      62 B  needed by dec_zero for dp_fill
  comp     (generated)              28 B  dispatch code made by the linker
  leaves   head              MSP set to daisypack_stack_top, PRIMASK set (core restores it)
  leaves   core              VTOR set to the app's vector table, MSP and PRIMASK as the app expects
  leaves   ds_d2sram_clock   D2 SRAM1..3 clocks on
  on fail  ds_fail_dfu       does not return: system reset into the stock bootloader's DFU
  leaves   ds_cache_enable   I-cache and/or D-cache on during the load; the hand-off restores the launcher's state; backup SRAM word 0x38800FEC holds the launcher's CCR
  leaves   ds_cache_handoff  D-cache cleaned and off unless the launcher had it on, I-cache invalidated, CCR cache enables as the launcher left them
  leaves   ds_bkp            backup SRAM bus clock on, PWR_CR1.DBP set
  state    set for the app: vtor (core), msp (core)
  state    differs from launcher: none
  state    from launcher: fpu, d2sram-clocks (also ds_d2sram_clock), bkpsram-access (also ds_bkp)
  needs    fpu: launcher
  irq      restore: PRIMASK as the launcher left it; interrupt sources untouched
  entry    cache_enable (ds_cache_enable 00200); bound to cache_enable (one hook)
  bringup  d2sram_clock (ds_d2sram_clock 00500); bound to d2sram_clock (one hook)
  handoff  caches_handoff (ds_cache_handoff 99999); bound to caches_handoff (one hook)
  decoders 1 decode_stored (dec_stored), 2 decode_lz4 (dec_lz4), 4 decode_zero (dec_zero); generated: ...
  param    ds_cache_dc = 0x1 (1)  default, ds_cache_enable
  param    ds_cache_ic = 0x1 (1)  default, ds_cache_enable
  stack    core 16 + generated dispatch 0 (direct or tail calls) + deepest component 32 (ds_cache_handoff) + exception frame 32, rounded up to 8 = 80
scratch    0x2001FFB0 .. 0x20020000   top of dtcm, 80 B: stack 80 B (no decoder work area)
header     0x90040A7C .. 0x90040B18   5 rows (1 verify-only)
payload    0x90040B18 .. 0x90040B46   .itcm_text -> 0x00000000 lz4 44 -> 46
payload    0x90040B48 .. 0x90040EF5   .comp_table -> 0x24000000 lz4 8,192 -> 941
payload    0x90040EF8 .. 0x90041EF8   .rand_table -> 0x30000000 stored 4,096 -> 4,096
zero       0x24002000 .. 0x24003000   .zero_buf  4,096 B (stub zero-fills)
end        0x90041EF8   used 7,928 / 8,122,368   slack 8,114,440
image      0x90040000 .. 0x90041EF8   7,928 B  image_crc 0x7D95EE87  table_crc 0x90C423C5  fill 0xFF 9 B
host       entry 0x900405B1 accepted; sp 0x20020000 accepted
left to app .data  copy 0x9004056C -> 0x20000000  64 B   (VMA != LMA)
left to app .bss   nobits 0x20000040 .. 0x20000140  256 B   not zeroed by the stub
```

(A real report, 2026-12-20, of the self-test app's `mixed` layout; the
profile path and the `decoders` line are shortened here. With no profile
named, the `profile` line adds why it was chosen, for example `(bundle
default; also fits: daisy-seed-no-bl)`; the `method` line always says where
the method came from. An app config with `[reserve]` ranges adds a `reserved` line
for each, after `image`.) The app author can read off where our part ends, and
place their own storage clear of it. The `image` line gives the image's size,
both CRCs (section 5.3) and how many `0xFF` fill bytes it holds. The `comp`
lines are the stub's contents and the reason for each (13.7); an app that
needs another host's component, or another decoder, shows it there.

**Nothing to load [decided].** If the plan has no rows at all (every section
stays in place, no `zero` section, no `verify`), the stub would have nothing
to do, and `pack` attaches none. It writes the app unchanged: no stub, no
vector patch, no header and no `.daisypack` sections, and the output's
loadable bytes equal the input's. Everything that applies to the app is still
checked (section ranges and region fit, the app's vector table at the region
base, the host acceptance rules applied to the app's own unpatched vector,
and reserves). The report says so:

```
stub       none   nothing to load: no stub attached; the app is written unchanged
note       an app that relies on the stub's hand-off side effects (profile components: ...) must not expect them when no stub is attached
```

A stub does more than load. The no-bootloader profile's stub also writes
`boot_info` and enables the FPU at the hand-off, for example; with no stub,
neither happens, and an app that relies on such a side effect must not expect
it. `info` on the result says it is not a daisypacked image.

**`info` [decided].** The kind of file is detected, not named. A stub (it
has `.daisypack.info`) is checked by the same contract as at pack time, then
described: size, entry, id, ABI, methods, stack, work areas, alignment and
relocation counts. A packed image is read the way an external reader would,
from its `PT_LOAD` bytes alone: the lowest segment address is the region
base, vector word 1 leads to the stub head, and the head to the header. It
prints the vector, the header and one line per row, then checks `table_crc`,
`image_crc` and every row (each decoded, its size and CRC compared). Exit
status is 0 only if all are OK. If the stub was linked from a library, the
`.daisypack.stub` record is printed after the checks (13.7), and an `unpack`
line says whether the image unpacks exactly (13.7a) or best effort only. Any other file,
including an app packed with nothing to load, is an error that says it is
not a daisypacked image.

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

  After those, two non-loaded sections (no `SHF_ALLOC`, no `PT_LOAD`):
  `.daisypack.stub`, a linked stub's record (13.7), and, in every packed
  output, `.daisypack.src`, the provenance record that `unpack` rebuilds the
  input from (13.7a).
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
        stub                (linked here from components, or a prebuilt
                             one rebased by the packer; begins with
                             the stub head)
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
- **Deflate** uses `zlib` on the host (stdlib, level 9, raw). The stub's
  decoders are ours, written from RFC 1951 (no `libs/`). The host's output
  for a given ELF can depend on the zlib build; the stub accepts any valid
  stream, so this affects only byte-for-byte reproducibility. An encoder of
  our own is a later option.
- **Two deflate decoders.** `dec_deflate_tab` (table-driven) is the default.
  `dec_deflate` (bit-at-a-time, smaller and about 3x slower) is kept as an
  alternative, chosen with `--stub-add dec_deflate`. A component that is an
  alternative carries `alt_decoder=1`; the packer never picks one unasked,
  and two decoders for one method in one stub is an error.

**Deflate against LZ4 [measured 2026-12-19/20]** (the same 145,944 B image
as one row into AXI SRAM, Daisy Seed, 64 MHz HSI, linked stubs with the
timing component; times are stub entry to hand-off):

| | LZ4 | `dec_deflate_tab` | `dec_deflate` |
|---|---|---|---|
| payload | 111,121 B | 96,669 B | 96,669 B |
| decoder in the stub | 228 B | 1,804 B | 1,116 B |
| scratch | stack only | +2,176 B work, stack 344 B | +1,024 B work, stack 224 B |
| internal flash, caches off | 92 ms | 292 ms | 1,238 ms |
| internal flash, I+D caches | 14.0 ms | 90 ms | 297 ms |
| QSPI, caches off | 859 ms | 2,324 ms | 11,075 ms |
| QSPI, I+D caches | 13.9 ms | 90 ms | 297 ms |

So deflate saves about 12.9 KB of image net of the table decoder (13.6 KB
with the bit-at-a-time one), for about 6.5x LZ4's decode time with caches
on (21x for bit-at-a-time). Without caches, deflate from QSPI is not usable
with either. LZ4 is the choice for most images; deflate is for when the
extra ~13% matters.

How the table decoder got there (I+D caches, internal flash): lookup tables
of 9 bits (literal/length) and 6 bits (distance) with a bit-at-a-time walk
for longer codes that scanned the code lengths, 252 ms. Wider tables showed
the walk dominated: 10/8 bits 128 ms (2,944 B work), 11/9 bits 114 ms
(5,504 B). Keeping 9/6 but giving the walk a list of the long codes'
symbols sorted by length: 111 ms. Inlining the bit-buffer top-up and the
per-symbol lookup: 90 ms (+184 B). Further gains (a word-wide match copy, a
tighter literal loop) look like 10-20%; LZ4's per-byte cost is of another
order.

## 10. Open questions

- **Decompression time** at reset clocks, and whether the stub should
  enable the I-cache. This is a per-board measurement. The first board's
  figures are in its `NOTES.md` (section 8).
- **Stub build details** are settled for the template stub
  (`src/stubs/common/stub.mk`, `stub.ld`; `.daisypack.info` is the 80 B
  `struct daisypack_info` in `daisypack_stub.h`). The Daisy Seed stub is a
  set of components (`components/*.c`), and section 13 describes how the
  packer assembles them at pack time, which is now the default; the `ld`
  builds of named component lists remain as the reference and the override.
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
repo. They take the **bundle**: one script, a TOML per profile, and one
component library per platform **[decided]**.

```
daisypack.py
profiles/
  daisy-seed-stock-bl.toml
  daisy-seed-no-bl.toml
  daisy-seed.a               the platform's component library
```

The profiles name the library (`stub_library = "daisy-seed.a"`, resolved
relative to the profile), so the bundle needs no options at pack time. The
stub for each image is linked from it then (13.4); there is no stub ELF per
profile.

**Revised 2026-12-20:** the layout above is how the repo and a local
`dist/` looked before. The vended form is one zip per platform, holding the
component objects as loose `.o` files, the profiles and a manifest; the
`.a` stays a build output. `daisypack bundle` makes it, and `--bundle`,
`$DAISYPACK_BUNDLES` and a sidecar `*.dpb` beside the tool find it (it was
`<tool dir>/bundles`; changed 2026-12-20). Built; see 13.8.

- **How it is published.** The bundle is built into `dist/` (gitignored) and
  attached to a GitHub release, once its stubs have been verified on
  hardware. No prebuilt binaries are committed, and that still holds for the
  library (`daisy-seed.a` is built from `src/stubs/daisy-seed/`, into
  `build/`). A stub records its provenance in the output's `.daisypack.stub`
  section, including the library's CRC-32 and the id of the stub, so a file
  can always be traced to its source.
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
    daisy-seed/          components/*.c, profiles/*.toml, Makefile, NOTES.md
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
new board means copying `template/`, writing its components (hooks and a
fail handler) and profile TOMLs, and running `make`. This repo builds the Daisy Seed stubs. Other boards'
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

## 13. Stubs assembled from components **[decided; partly built]**

Status: proposed 2026-12-18. Steps 1 and 2 of 13.10 were built and made the
default on 2026-12-19: the stub is linked at pack time from a component
library, and the one-prebuilt-stub-per-profile model of sections 4.2, 5.2 and
11.1 is now only the override (`pack --stub`). What 13.3, 13.4, 13.7 and
13.9 say is what the code does. The interrupt policies of 13.6 are built
(`masked` is not), and so is part of 13.6a. 13.5 (a platform module) is a
reserved slot, not built; 13.8 (bundle form) is built;
13.11 and 13.12 are still proposals. 13.13 is a survey, not a design. Each
is tagged where it differs from the code.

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

### 13.3 Component metadata **[decided; built]**

Each object carries a non-loaded section, `.daisypack.comp`, so the archive
needs no separate index. It is not a C struct but text: NUL-terminated
records of newline-separated `key=value` lines, written by macros in the stub
SDK (`daisypack_comp.h`: `DP_COMP`, `DP_HOOK_ENTRY`, `DP_HOOK_BRINGUP`,
`DP_HOOK_HANDOFF`, `DP_DECODER`), so that component authors never write
one by hand. The linker script discards the section from an `ld`-built stub;
the packer's linker and `check-library` read it from the objects. An object
has one main record and one record per hook or decoder, each repeating `name`.
The keys:

- `name`: the component's name, which is also the tie-break of the hook order;
- `version`: an integer, bumped when behaviour changes;
- `phase` (`entry`, `bringup`, `handoff`) and `order` (the sort key): on a
  hook's record;
- `method` (two digits): on a decoder's record;
- `provides`: the exported symbols that are part of an alternatives group, so
  other components may define the same symbol; `default`: the symbol or
  symbols for which this component is the default provider;
- `requires`: components needed for a reason other than a plain call or table
  reference (calls are found from the symbols);
- `stack`: the worst-case bytes of stack below the caller, derived from
  `-fstack-usage`; `work`: a decoder's work-area bytes;
- `params`: the symbols the packer may patch (below);
- `leaves`: free text, what the component leaves changed for the app, which
  the report shows (13.6a); `state`: optional comma list of short tags for
  the state the app inherits from the stub (13.6a); `desc`: one line of text;
- `role`: `cache-maintenance` (the hand-off cache maintenance) or `dispatch`
  (the table-walking dispatch functions, which the packer's linker replaces).

**Ordering by sort keys.** Hooks do not say "after X". Each registers in a
section named `.daisypack.fn.<phase>.<order5>.<component name>`, where the
order is a five-digit zero-padded key, the idea of `.init_array.NNNNN`. A
phase runs its hooks in the order of those names, so link order does not
matter and ties fall to the component name. A tie is, however, never left to
accident: the library checker refuses two components that share a (phase,
order), except between alternatives of one another (which are never in a stub
together). The conventional keys are in `daisypack_comp.h` (entry: 00100
state capture, 00200 cache enable, 00900 timing; hand-off: 00500 ordinary
work, 00900 timing capture).

**Hand-off 99999 is reserved** for the one component with
`role=cache-maintenance`. It must run last: only the core's barrier and jump
follow it, so the writes made by every earlier hand-off hook, for example
`boot_info` in cacheable backup SRAM, are never left dirty in a D-cache. A
stub without it is refused unless the user says `--unsafe-no-cache-maintenance`
(for negative-control tests; the report and the record then say so in
capitals).

**Parameters.** A parameter is a 4-byte `const volatile u32` global in
`.rodata`, with a default, named in `params`. The packer writes its value from
the profile, the app config or `--stub-param`, as it writes the scratch
symbols. Each costs a literal word and the code to load it, so a decision that
is fixed by the hardware is not a parameter but a constant the compiler folds
(the Daisy Seed's fail blinker uses the user LED, PC7, as a constant; a board
with another LED has its own fail component). What stays a parameter is a
choice that really is made per app: `ds_cache_enable`'s `ds_cache_ic` and
`ds_cache_dc`.

### 13.4 The linker **[decided; built]**

The packer links the core and the chosen components into one blob at the
stub's final address:
1. **Select, and close.** `head` and `core` are always in. Then the
   profile's `components`, plus the app config's and command line's adds,
   less its removes. The set is closed over two kinds of dependency:
   - `requires` covers the dependencies that are not calls: a component
     that needs another for a reason the symbols do not show.
   - Undefined symbols cover the rest. An undefined symbol pulls in an
     archive member only when that member is its **sole definer**. For a
     symbol with several definers (an alternatives group: every definer lists
     it in `provides`, at most one also in `default`), an **explicit choice
     wins** (a component named in the list, the config or the command line),
     else the group's default is taken. A group where nobody chose and there
     is no default is an **error that names the symbol and every
     candidate**, as is a list that takes two definers of one group. The
     decoders are selected by method, not by symbol: see decoder pruning
     below.
2. **Section gc.** Within the chosen objects only the sections reached by
   relocation from the head, the hooks and the decoders are kept, as
   `--gc-sections` would; a function nobody calls costs nothing.
3. **Generate the dispatch.** The core calls four functions, `dp_run_entry`,
   `dp_run_bringup`, `dp_run_handoff` and `dp_decode`. In a stub linked by
   `ld` they are table walks (`dispatch.c`, over the tables the linker script
   collects). The packer's linker replaces `dispatch.c` and **synthesises
   them as straight-line Thumb code**: a phase with no hooks binds to a
   `return 0`; a phase with a **single hook is bound directly** to it (no
   wrapper at all); a phase with several is a push, a `bl` per hook in sort
   order, a pop. `dp_decode` is a compare-and-branch chain over the decoders
   present. This removes the tables, their terminators and the table walk, and
   it is a decision that `ld` could only make at run time.
4. **Decoder pruning.** A decoder is kept only for a storage method that the
   image's rows use (and method 0, in place, needs none). A stored-and-zero
   image has no LZ4 decoder. A row with a method no component decodes is an
   error, as is removing the decoder the rows need.
5. **Lay out.** The head first (it is the entry), then the remaining
   sections ordered to waste the least alignment padding (at each step the
   piece that needs the least padding at the current address), then the
   generated code and the table terminators, then `daisypack_end`, where the
   header goes. `--stub-ld-order` keeps `ld`'s order instead.
6. **Resolve and relocate.** Global symbols are resolved across the chosen
   objects and each relocation applied, all at stub address 0; the packer
   rebases the stub as before (5.2). The scratch symbols stay `R_ARM_ABS32`.
   An unresolved reference names the component that needs it.
7. **Stack.** The stub's declared stack is a rule, not a guess: the core's
   frame, plus the dispatch frame (8 for a push-and-call phase, 0 for a bound
   or tail-called one), plus the largest `stack` key of any other chosen
   component (the decoders' keys include their helpers), plus 32 for a fault's
   exception frame, rounded up to 8. The report prints the sum.
8. **Report and record.** Every component, its size, and why it is in (13.7).

**Limits, to keep the linker small.** Components are Thumb-2, built with
`-Os -ffunction-sections -fdata-sections`, freestanding, with no `.data`,
`.bss` (a `.bss` section in a component is refused: a stub has none),
small-data or GOT. The supported relocations are:
- `R_ARM_ABS32`;
- `R_ARM_REL32`;
- `R_ARM_THM_CALL`, `R_ARM_THM_JUMP24`, `R_ARM_THM_JUMP19`,
  `R_ARM_THM_JUMP11`, `R_ARM_THM_JUMP8`, each range-checked;
- `R_ARM_THM_MOVW_ABS_NC` and `R_ARM_THM_MOVT_ABS`.

Anything else is refused, naming the relocation, the component and the
section.

**check-library.** `daisypack check-library LIB.a` applies the library-wide
rules statically, over every member, without linking any configuration, so
that an author finds a collision before a user does and does not need to try
every build configuration. It reports, and exits 1 on:
- a member with no parseable record, with unknown keys, with writable data,
  or with a relocation the linker does not support;
- a multiply defined symbol that some definer does not declare in
  `provides`; a `provides` the component does not define; a group with more
  than one `default`;
- `requires` naming a component that is not in the library;
- two components that share a (phase, order) and are not alternatives of each
  other;
- hand-off 99999 used by anything but `role=cache-maintenance`, or that role
  without it;
- a parameter that is not a 4-byte `.rodata` global;
- two decoders for one method;
- no `head` or `core`.

The Daisy Seed Makefile runs it after every archive build and deletes an
archive that fails it, so a bad library cannot be built and then used.

### 13.5 Platform logic: the smart linker **[proposed; not built]**

As built (2026-12-19), the platform logic is data, not a module: the
profile's `components` list names what a host needs, and the linker's
symbol closure and decoder pruning (13.4) add the rest. The rules below,
which look at the app ELF's facts, remain a proposal.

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
- **External RAM.** A row into SDRAM requires `ds_sdram_16mx32` (built as a
  `requires` on the profile's `[memory.sdram]`; its timings are constants,
  chosen for the fitted part, not profile values).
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
ds_cache_ic = 0           # a parameter of the ds_cache_enable component
```

Removing a component that another component requires is an error, which
names both. The report marks every override.

**Status of the module [decided 2026-12-20]: slot reserved, not built.**
So far every platform decision has fit in data: the profile's lists and
tables, and the keys added for them (`requires` on a memory range,
`[handoff]` with `launcher_leaves`, `needs` and `irq`). Each such key is a
general idea that any Cortex-M platform reuses, so adding it to the core
has been cheap. The cost is real all the same: a new kind of decision
means a new tool version, which is what a module was meant to avoid. The
second-platform survey (13.13) found no board in its list that needs logic
the data cannot hold. So:
- Platforms stay described in TOML. A new key is added to the core only
  when it is a general idea.
- The bundle manifest (13.8) records the tool interface version it needs,
  and reserves the key `module`, which this tool refuses. The first time a board needs logic that no
  general key covers (parameters computed from a target, component choices
  from ELF facts that `requires` cannot express, variant-specific checks),
  the module is built then, with a narrow interface: adjust the component
  choice, add checks. Not before.
- A module would be host code inside a package. Loading it would be trusted
  exactly like running the packer, and the user guide would say so.

### 13.6 Interrupts at the hand-off **[restore and quiesce built 2026-12-20; masked proposed]**

The stub always runs masked: the head masks interrupts on its first
instruction, saving the launcher's PRIMASK, and the core restores that
PRIMASK just before the jump. What matters is the state the app inherits.
The policy is the key `irq`, set in a profile's `[handoff]` table and
replaceable by the app config's `[stub] irq`. Absent means `restore`. Any
other value than the ones below is an error that names them.

Built:
- **`restore`** (the default): the launcher's PRIMASK, and the interrupt
  sources as the launcher left them. It adds no component. With no
  launcher, this is the reset state (unmasked, nothing enabled), which is
  what ordinary startup code and HAL-based apps expect. They often never
  unmask anything themselves; a HAL tick runs on the SysTick interrupt.
- **`quiesce`**: add the component `irq_quiesce` (`src/stubs/common`, any
  Cortex-M). It stops SysTick, clears the pending SysTick and PendSV
  bits, then disables and clears every NVIC line (the line count comes
  from ICTR), then runs DSB and ISB. It is a hand-off hook at order 00800,
  before the cache maintenance, which stays last. It declares
  `state=irq-quiet`. It does not unmask: the launcher's PRIMASK is
  restored as in every stub. Launchers normally leave it unmasked (the
  stock Daisy bootloader does, measured), so the app starts as if from
  reset, even after a launcher that left sources running and pending.
  The component is 64 bytes linked.

Proposed, not built:
- **`masked`**: leave PRIMASK set. This is correct only for an app that
  unmasks interrupts itself. It is never a default. It needs the core to
  skip the restore, so it is not part of this piece.

**What the packer does.** For a linked stub, `quiesce` adds `irq_quiesce`
with the reason `irq policy quiesce`. If the library has no such
component, the pack fails and says so. `[stub] remove = ["irq_quiesce"]`
with `irq = "quiesce"` is a contradiction and an error. `restore` adds
nothing, but a hand-added `irq_quiesce` (`--stub-add`) is allowed, and the
report says so. A prebuilt stub (`--stub`) cannot be given a component, so
`quiesce` with one is an error. The report has one line, after `needs`:
- `irq      restore: PRIMASK as the launcher left it; interrupt sources untouched`
- `irq      quiesce (irq_quiesce): SysTick stopped, NVIC lines disabled and cleared; PRIMASK as the launcher left it`
- `irq      restore, but irq_quiesce added: ...` (the same text as `quiesce`)

The stub record has `irq=restore` or `irq=quiesce`.

**Daisy defaults.** Both Daisy profiles say `irq = "restore"`. Under the
stock bootloader, libDaisy apps have handlers for what it leaves running
(SysTick and an IRQ line, `NOTES.md` section 4); an app without them sets
`irq = "quiesce"`. With no bootloader, `restore` equals the reset state.

**Measured by the self-test.** The app records what it was handed in
`DIAG_APP_IRQ` (`0x38800FFC`): `0x1A000000` plus bit 0 SysTick running,
bit 1 an NVIC line enabled, bit 2 an NVIC line pending, bit 3 an exception
taken before its reset handler. The `quiesce-*` hardware cases must read
exactly `0x1A000000`; `ram-stock-bl` (restore) is the control and must show
bit 0, so the check is known to see the bootloader's SysTick.

### 13.6a The stub is transparent; deviations are declared **[tags, launcher/needs and check built 2026-12-20; the rest proposed]**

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
  this in its metadata with `state=`, a comma list of short tags (for
  example `state=d2sram-clocks`), and the report lists it. The tags name
  state the app inherits, not transient state the stub restores. A tag
  matches `^[a-z0-9][a-z0-9-]*$`; there is no fixed vocabulary, and
  `check-library` rejects a malformed tag. The free-text `leaves=` stays as
  the human description. On Daisy, today, that means:
  - the D2 SRAM clocks (`d2sram-clocks`);
  - FPU access with no bootloader (`fpu`), because libDaisy's BOOT_APP
    startup skips SystemInit;
  - backup SRAM write access (`bkpsram-access`) and libDaisy's boot_info
    (`boot-info`), for boot_info and the diag words;
  - SDRAM (`sdram`) and the DWT cycle counter (`dwt`), when those
    components are in the stub.
- **Set for the app:** what any launcher sets, the vector table address
  and the stack pointer (`state=vtor, msp` on the core).

**What the launcher leaves, and what the app needs.** A profile has an
optional `[handoff]` table with two lists of tags:
- `launcher_leaves`: state the launcher already leaves set when it jumps.
  The stock-bootloader profile says `["fpu", "d2sram-clocks",
  "bkpsram-access"]`, measured on the board; with no bootloader it is `[]`,
  the reset state.
- `needs`: state the app needs at hand-off, a default for apps on that
  profile. The Daisy profiles say `["fpu"]`: libDaisy apps are built
  hard-float, and their BOOT_SRAM and BOOT_QSPI startup skips SystemInit.
  An app config may say `[stub] needs = [...]`, which replaces the
  profile's list. An app that does not use the FPU says `needs = []`.

Both lists are optional; absent means empty lists. Lists replace the
parent's under `extends`, as other profile lists do. The same table also
holds `irq`, the interrupt policy of 13.6 (a string, not a list).

**The check.** For a stub linked from a library, every tag in the effective
`needs` must be in `launcher_leaves` or in the `state` of a selected
component. If not, the pack fails and names the tag. When a library
component provides it, the message names that component and suggests
`--stub-add NAME` (or `add` in the app config's `[stub]`); otherwise it says
no component in the library provides it. A prebuilt stub (`--stub`) has no
component list to check, and neither does a dry run with no library: the
report then says `needs    not checked: stub not linked from a component
library`.

**The report** lists, after the `leaves` lines:
- `state    set for the app: vtor (core), msp (core)`: the tags of the
  always-present components;
- `state    differs from launcher: d2sram-clocks (ds_d2sram_clock), ...`:
  tags other components set that the launcher does not (`none` if empty);
- `state    from launcher: fpu`: the launcher's tags, with `(also ds_x)` when
  a component sets one too;
- `needs    fpu: launcher` or `needs    fpu: ds_fpu_enable`: one line per
  need (`needs    none` if there are none).

Tags are in link order, and each is followed by the components that provide
it. The stub record carries `state.<component>=tags` for every component
with tags, plus `launcher_leaves=` and `needs=`.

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

### 13.7 Report and traceability **[decided; built, except where marked]**

- **The report.** `--dry-run` and real runs both list the stub as built:
  each component, its version and size, and why it is there ("profile",
  "added", "needed by `ds_fail_blink` for `ds_bkp_enable`", "default for
  `ds_launcher_ccr`", "decoder for method 2 (lz4), which the rows use"). It
  also lists the hooks of each phase in order and how each is dispatched
  (bound directly, generated, or a table), the parameters and where each
  value came from, and the stack rule. This is also how the stub's size is
  explained. (Reasons that depend on the app ELF's facts, such as "app is
  hard-float", belong to the proposed 13.5 and do not exist yet.)
- **Recorded in the output.** A non-loaded section, `.daisypack.stub`, in the
  output ELF holds the same facts as `key=value` text: the library, its
  members CRC-32 (`library_members_crc32`, 13.8) and its CPU (`cpu`), the
  stub's id, the link options, the stub's size, stack and methods,
  each component with its name and version, why it is in, the hooks,
  the decoders, the parameter values with their sources, the stack rule and
  any unsafe flag. (The bundle's name and version are not recorded: a
  bundle packs to the same bytes as the `.a` it was made from.)
  `info` prints it under `stub record (.daisypack.stub):`, after the image
  checks, so an image can always be traced to what built it. A stub given
  with `--stub` has no such record. An image with nothing to load has no stub
  at all (4.4).
- **Debug symbols.** The output ELF carries symbols for the assembled
  stub, so a debugger shows its functions by name. `--emit-stub FILE` also
  writes the assembled stub as its own ELF.

### 13.7a Provenance and unpack **[decided; built]**

Every packed output carries `.daisypack.src`, a non-loaded section (no
flash) with what `daisypack unpack` needs to rebuild an ELF that packs to the
same bytes with the same config and stub. That lets a packed image be
repacked without the original ELF. It records what the packer reads from the
input, and nothing else:

- `src_version=1`; the record is versioned and a reader refuses other
  versions.
- `entry`: the input's `e_entry` (the packer writes the stub's).
- `shnum`, `shstrtab_size`: the input's section count and name-table size.
  The input's sections keep their indices in the output (4.4), so the first
  `shnum` headers are the input's; the name table only grew at its end.
- `file_phase`: the input's loadable file area's offset modulo 64 KiB, so the
  rebuilt file places section bytes at the same offsets modulo 64 KiB (the
  packer derives each section's LMA from its file offset within a `PT_LOAD`).
- `vectors=NAME value=ADDR`: the vectors symbol plan() resolved, and its
  value. The symbol table itself is carried over unchanged in the output, so
  it is not copied; this line checks that the rebuilt ELF resolves the same.
- `vector_patch=ADDR orig=WORD`: for a patched vector, the reset word the
  packer overwrote (also in the SLI header as `app_reset`; the two must
  agree).
- `phdr=K type off vaddr paddr filesz memsz flags align`: every input program
  header, `off` relative to the loadable area. The packer reads `PT_LOAD`s
  for LMAs; the others are carried as they were.
- `section=INDEX name type flags vma size align` and then, for a section with
  bytes, `lma off from`, or for NOBITS `from`: every input section the
  packer reads (allocated, nonzero size, not TLS). `from` is `xip` (bytes in
  place in the image), `row.K` (bytes in row K, decoded), or for NOBITS
  `row.K` (zero-filled) or `app` (left to the app). Other sections (symbols,
  debug, attributes) are still in the output unchanged and are copied back.

**Encoding.** One record per line, space-separated `key=value` fields,
numbers in `0x` hex. ELF names are byte strings and may hold anything but
NUL, so every name is escaped: bytes outside printable ASCII `0x21..0x7E`,
and `%`, `=` and `,`, are written `%XX` (upper-case hex). Spaces, newlines,
tabs, `=` and non-UTF-8 bytes in names all round-trip exactly. The record is
pure ASCII.

**Unpack.** `unpack` first checks every row CRC, `table_crc` and `image_crc`
(the same checks as `info`), and refuses a mismatch. With the record it
rebuilds the input: the XIP sections' bytes from the image, with the patched
reset word restored; each row section's bytes decoded by the reference
decoders and placed back at its LMA (initialised data stored at its LMA, as
the linker had it); NOBITS sections as NOBITS; the input's program headers,
entry and section table; no stub, header, fill or `.daisypack*` section.
Packing it again gives the same packed image byte for byte (tested for every
host-test and target-case layout). For the self-test apps the result is even
the input file itself, but for the meaningless file offsets of NOBITS
sections; that is not promised in general (non-loaded sections may sit at
other file offsets).

Without the record (an output from before it existed, or a copy whose
section table was stripped or edited), unpack is **best effort**: one section
per XIP span (split at the fill sections, if the section table survives) and
per row, named `.xip.N`, `.row.K`, `.zero.K`, with VMA = LMA; a `PT_LOAD` per
section with bytes; one symbol, the vectors (its name taken from the image's
symbols if present, else `g_pfnVectors`); and `e_entry` set to the app's
reset handler. It lists what it could not restore (names, flags, VMA != LMA
placements, NOBITS sections the stub did not zero-fill, program headers,
other symbols) and warns that a repack may differ. `info` says which kind an
image is. An app packed with nothing to load is the app, and `unpack`
refuses it as not a packed image.

### 13.8 Packaging **[decided 2026-12-20; built 2026-12-20]**

A platform is vended as one file, a **bundle**: a zip holding
- `objects/*.o`: the component objects, loose;
- `profiles/*.toml`;
- `manifest.toml`: the platform's name and version, the tool interface
  version it needs, the CPU its objects are built for, the profile `pack`
  uses by default, and the key `module` (13.5), which this tool refuses.

**Refinements decided and built 2026-12-20.** Simple use drove them: a user
drops the bundle next to `daisypack.py` and runs it on an ELF from anywhere.
- **`.dpb`.** The bundle's extension is `.dpb`, a convention only (it is still
  a zip, and nothing about it is secret). `bundle -o` insists on it; every
  reader (`--bundle`, `--stub-library`, `info`, `check-library`) still tells a
  bundle by its content (a directory, or `PK`), whatever the name.
- **Sidecar.** With no `--bundle` and no `$DAISYPACK_BUNDLES`, the `*.dpb`
  files directly beside `daisypack.py` are the bundles in effect. This
  replaces the `<tool dir>/bundles` folder. Several sidecars are an error only
  where the tool would have to choose (no profile named; or a name found in
  more than one), and the message asks for `--bundle`.
- **`pack` is the default command**, `-c` and `-o` are optional, and the
  output is `NAME.packed.elf` beside the input. `--profile NAME` selects a
  profile with no app config (exclusive with `-c`); with neither, the profile
  is chosen from the one bundle in effect by what fits the ELF [decided and
  built 2026-12-20]. A profile fits if row planning succeeds for it (every
  loadable section inside a usable, available range; XIP sections inside the
  output region): addresses only, no compression or linking, so a size
  overflow is reported later by the normal pack path. One fit is used; several
  use the manifest's `default_profile` if it is among them (the report names
  the others), else the choice is an error asking for `--profile`; none is an
  error giving each profile's reason. An all-RAM app fits both a bootloader
  and a no-bootloader profile, so the default decides. `-c` and `--profile`
  are used as named, with no search. The manifest is unchanged, so no bundle
  needs rebuilding. With no app config the app's settings are empty.
- **`default_profile`** (manifest key, optional, validated to name a profile
  in the bundle). `bundle --default-profile NAME` sets it; it is required
  when the profile directory has several profiles and implied when it has
  one. `bundle_format` stays 1: the format had not shipped. A bundle without
  the key still works, and is refused only when the default is needed.
- **Defaults in the profile.** A profile may carry `[defaults]` (`method`,
  `verify`), merged by `extends` per key. The order for a section's method is:
  its own `[sections."X"]` entry, `--method`, the app's `[defaults]`, the
  profile's `[defaults]`, the tool's `lz4`; `verify` likewise. `--method`
  offers only methods the tool can encode (`stored`, `lz4`, `deflate`): `xip`
  follows from the load address and `zero` from a per-section `zero = true`,
  so neither is a method a user picks. The report's `method` line says where
  the default came from. The Daisy Seed profiles say `method = "lz4"`
  explicitly, which changes no output.
- **Method check.** Before packing, every method the rows use (other than
  `xip` and `zero`) must be one the stub can decode (the method ids of the
  decoder components in the library or bundle linked, or the `methods` mask of
  a prebuilt stub) and one the tool can encode. A miss is an error naming what
  is decoded: `daisy-seed-1.dpb: decodes stored, lz4; deflate is not one of
  them`. A decoder for a method id the tool cannot encode is only noted in
  `info` and `check-library`, not an error.

**Future idea: the encoder in the bundle.** A method has two halves. The
decoder runs on the target and ships in the bundle as a component. The
encoder runs on the host, is independent of the CPU, and lives in the tool
(`COMPRESSORS`), so the tool must know a method before a bundle can offer it.
A later option is to ship the matching encoder in the bundle beside its
decoder, so a platform could add a method (for example lzma, for a larger
part) without a new tool. That would reopen the question of code in the
bundle, the Python platform module slot (13.5), and the trust it implies.
Not planned now; to be revisited when digging into packing methods.

The new tool version is vended separately from bundles. A board gets a new
bundle, not a new tool, as long as its needs fit the existing keys (13.5).

**Why loose objects, not the `.a` inside the zip.** The packer never used
the archive's symbol index: it reads the members as (name, bytes) and picks
them by their `.daisypack.comp` metadata. Control is per object either way.
Inside a zip, the `.a` would be a second container with nothing to add: the
zip already carries names, a CRC per entry and compression (`ar` does not
compress, and the objects are mostly metadata and debug sections). Loose
objects can also be listed and swapped without an archiver.

**The `.a` stays the build output.** The Makefile, `check-library`, the
`ld`-built reference variants and the developer workflow keep using it.
The bundle is made from it at release time.

**One loader, three forms [built].** `load_library` accepts an `.a`, a
bundle directory, or the same layout in a zip, and tells them apart by what
the path is (a directory) or starts with (`!<arch>` or `PK`). All three
produce the same list of (name, bytes), and then the same component parsing.
A zip is read in memory with `zipfile`; nothing is extracted, and an entry
whose name is absolute or has a `..`, a backslash or a drive colon is
refused. A directory or zip without `manifest.toml` is refused. The
directory form is for development (a test builds one by unzipping a bundle).
`--stub-library`, `check-library` and `info` take all three forms.

**Layout [built].** The directory and the zip are the same:

```
manifest.toml
objects/NAME.o
profiles/NAME.toml
```

Every object the manifest lists must exist, and an `objects/*.o` that the
manifest does not list is an error, as is any other entry.

**The manifest [built].** All keys are required except `default_profile`,
and unknown keys are errors:
- `bundle_format = 1`: this layout.
- `tool_interface = 1`: the interface the bundle needs. A tool refuses a
  higher number than its own, and the message names both.
- `platform`, `version`: strings, for people and `info`.
- `library`: the file name of the library the bundle stands in for
  (`daisy-seed.a`). A profile in the bundle that names another `stub_library`
  is an error (compared by file name), and the record's `library=` and the
  report's `linked` line use this name, so a bundle packs to the same bytes as
  its `.a`.
- `cpu`: the CPU of the objects, as `v7E-M`, `v7E-M+fp`, or `none` when no
  object carries build attributes. It is derived from the objects when the
  bundle is made, never typed, and the loader checks it against the objects.
- `default_profile` (optional): the profile `pack` uses when no `-c` or
  `--profile` names one and several profiles fit the ELF. It must be a profile
  in the bundle.
- `objects`: the list of `objects/NAME.o`, in the order of the original
  archive. The loader keeps that order. No dependence on it was found: the
  four option sets tried (default, `--stub-ld-order`, `--stub-table`, and all
  three flags) pack the same bytes from a reversed manifest.
- `module`: refused with `platform modules are not supported by this tool
  (manifest names module ...)`. The key is reserved (13.5).

**Finding bundles [built].** A bundle's profiles are found like any profile.
The search order, first match wins:
1. `--profile-dir` directories;
2. `--bundle PATH` (repeatable): a bundle file or a directory;
3. `$DAISYPACK_PROFILES` directories;
4. `$DAISYPACK_BUNDLES`: each entry a bundle, or a directory of `*.dpb`
   files and bundle directories;
5. `<tool dir>/profiles`;
6. the sidecar bundles: each `*.dpb` directly in `<tool dir>`, only when no
   `--bundle` is given and `$DAISYPACK_BUNDLES` is unset or empty.

A bundle is opened when the search first reaches it. The report has a
`profile` line saying where the profile came from: a file path, or the bundle
path and the member (`profiles/NAME.toml`). `extends` in a bundle profile
searches the same bundle first, then the order above.

**A bundle profile links its own bundle's objects [built].** When the profile
in force came from a bundle and names `stub_library`, the library is that
bundle's objects, found with no path. A profile in a bundle may not use a
prebuilt `stub`. An explicit `--stub-library` or `--stub` overrides as
before.

**Making one [built].** `daisypack bundle --stub-library LIB.a
--profile-dir DIR --platform NAME --version V [--default-profile NAME] -o
OUT.dpb`:
- it loads the library and refuses it if `check-library` would fail
  (including objects built for a non-M profile);
- every `*.toml` in the directory goes through the normal profile parser; one
  that does not parse, names a different library, or uses a prebuilt stub is
  refused;
- the zip is reproducible: `manifest.toml`, then the objects in archive
  order, then the profiles sorted by name, deflated, with fixed timestamps
  (1980-01-01), permissions and creator. Two builds give the same bytes.
  Profiles are copied byte for byte;
- the result is read back and its members CRC compared.
Only `.dpb` output is made.

**The library CRC is form-independent [built].** The provenance record's
key is now `library_members_crc32` (it was `library_crc32`, a CRC over the
`.a` file's bytes). It is a CRC-32 over the members sorted by name, each as
its name in UTF-8, a NUL, its length (4 bytes, little-endian) and its bytes,
so the same library reports the same CRC whichever form it came in. Records
made before this change carry the old key and stay traceable by their stub
CRC and id. Nothing in the tool reads the key back; `info` prints it with
the rest of the record. The record also has `cpu=` (below).

**Checks at load [built].** The packer refuses a bundle whose manifest asks
for a newer tool interface than it has, and refuses a library, in any form,
that would not run on the app's core (13.13 item 3).

*The CPU check.* Each object's `.ARM.attributes` section is parsed (format
`A`, the `aeabi` vendor subsection, file-scope attributes; tags 4 and 5 and
odd tags above 32 are strings, 32 is a number and a string, the rest are
ULEB128). Three are used: `Tag_CPU_arch` (6), `Tag_CPU_arch_profile` (7) and
`Tag_FP_arch` (10). The library's CPU is the newest architecture among its
objects, with FP if any object uses it. Every object must be M profile or
state none; `v6-M`, `v6S-M` and `v8-M.baseline` are out of scope (section 1).
`pack` then refuses:
- a library newer than the app (`v7-M` runs on `v7E-M`, not the reverse;
  `v8-M.mainline` is newer than both);
- a library that uses FP with an app that does not;
- an app on an out-of-scope or non-M architecture.
The report has one `cpu` line: `library v7E-M, app v7E-M: ok`, or `not
checked: app has no ARM build attributes` (the pack goes on), or `not
checked: library has no ARM build attributes`, or `not checked: prebuilt
stub`. Measured: all 26 objects of the Daisy Seed library and all 12
self-test apps are `v7E-M`, profile M, and none carries a `Tag_FP_arch`, so
the library CPU is `v7E-M` with no FP and every pair passes. (The FP rule is
tested with synthetic objects only.)

**Trust.** A bundle contains code for the target only; the host runs nothing
from it, and this tool refuses a bundle that names a module. Should a module
ever be added, loading such a bundle is exactly as trusted as running the
packer itself, and the user guide will say so.

### 13.9 Testing **[decided; built, except where marked]**

The number of possible stubs grows quickly, so testing is per part:
- **Components:** each is tested alone in the emulator, behind a test core.
- **The linker:** its output for a fixed selection must match `ld`'s link of
  the same objects at the same base, as the rebase test does today. This is
  built, and it holds exactly: with `--stub-table --stub-all-decoders
  --stub-ld-order` (table dispatch, every decoder, `ld`'s section order), the
  linker's output is **byte-identical to `ld`'s for every list in
  `variants.mk`**, shipped variants and experiments alike. The optimisations
  (generated dispatch, decoder pruning, padding-aware layout) are then tested
  against that baseline, in the emulator and by size, rather than by bytes.
  The library checker (13.4) has its own tests over synthetic libraries.
- **Platform modules:** tested as plain Python. Given these ELF facts and
  this config, they must choose these components and parameters.
- **Hardware:** a few combinations per platform. The current target cases
  (`tests/target/`) are the regression gate: a stub assembled from
  components must pass them as today's prebuilt stubs do.

### 13.10 Migration

1. **[done 2026-12-19]** Split today's Daisy stubs into a core and
   components, and add the linker and the archive reader. Behaviour stays the
   same: the assembled stubs must pass the ten hardware cases
   (`tests/target/`, the regression gate).
2. **[done 2026-12-19]** Linked stubs are the default: the profiles name
   `stub_library`, and `--stub` remains only as the override. The
   platform module interface and the Daisy rules of 13.5 are *not* done;
   what stands in for them is the profile's component list and the
   linker's closure.
3. Add explicit overrides and the hand-off policies. (The overrides
   `--stub-add`, `--stub-remove`, `--stub-param` and `[stub]` in the app
   config are done; the hand-off policies are not.) **[part done
   2026-12-20]** For a linked stub, the pack report now lists each
   component's `leaves` text (a `leaves` line per component, or `on fail`
   for a fail component's "does not return" path). The stub record
   carries the same text as `leaves.<component>=...` keys, so `info`
   shows it too. Components whose text starts with "nothing" are left
   out. The text is still free-form. **[piece 2 done 2026-12-20]**
   Components declare `state=` tags, profiles have a `[handoff]` table
   (`launcher_leaves`, `needs`), an app config may replace `needs` with
   `[stub] needs`, the linker fails when a need is unmet, and the report and
   stub record show it all (13.6a). **[piece 3 done 2026-12-20]** The
   interrupt policy `irq = "restore" | "quiesce"` (profile `[handoff]`, app
   `[stub] irq`) and the component `irq_quiesce` (13.6), with board cases
   `quiesce-*`. Step 3 is complete except the `masked` policy, which is
   proposed only.
4. **[done 2026-12-19]** Add the SDRAM component. Built: `ds_sdram_16mx32`
   (`src/stubs/daisy-seed`, `NOTES.md` section 10), and the profile key that
   links it only when needed: `requires = [...]` on a RAM `[memory.X]` range
   names components that a linked stub gets when some row loads into that
   range (the report says why; `--stub-remove` of one is refused; with a
   prebuilt `--stub` the packer can only warn). Self-test and hardware cases
   (`sdram-*`, `sdram-reinit-*`) pass on both Daisy profiles; an app that
   initialises the SDRAM again keeps the loaded rows (`NOTES.md` section
   10). Not yet tried: a run with libDaisy's own initialisation.
5. **[done 2026-12-19]** Add the deflate decoder, as the first
   component-only compressor. Built: `dec_deflate` (`src/stubs/common`), our
   own from RFC 1951, 1,109 B linked, work area 1,024 B, stack 168 B.
   **[2026-12-20]** `dec_deflate_tab`, table-driven, about 3x faster:
   1,804 B linked, work area 2,176 B, stack 288 B. It is now the default;
   `dec_deflate` stays as an alternative. Neither is in a shipped prebuilt
   variant; a linked stub gets one only when a row is deflate. Figures
   against LZ4 are in section 9.
6. **[done 2026-12-19]** Measure the I-cache component for decoding from
   QSPI: see section 9 and the Daisy Seed `NOTES.md` section 8.
7. **[done 2026-12-20]** The bundle form (13.8): a zip of loose objects,
   profiles and a manifest, one loader for `.a`, directory and zip, the
   `bundle` command, bundle search (`--bundle`, `$DAISYPACK_BUNDLES`, the
   sidecar `*.dpb`), the form-independent library CRC
   (`library_members_crc32`) and the CPU check. The module slot is reserved
   and refused, not built (13.5); scope Cortex-M (section 1, 13.13).
8. **[done 2026-12-20]** Simple use (13.8): the `.dpb` extension, the sidecar
   bundle, `pack` as the default command with `NAME.packed.elf` as the
   default output, `--profile` and the manifest's `default_profile`,
   `--method` and `--verify` with `[defaults]` in a profile, and the check
   that the stub decodes the method.

Sources (13.11) come after all of these.

### 13.10a Size **[measured 2026-12-19]**

The point of the split is a smaller image, and of the linker to take the
decisions that cannot change after the build offline, so that the stub holds
less machinery to decide at run time. Growth is therefore watched. Bytes of
loadable stub for the four shipped compositions (`daisy-seed.a`, the
variants' component lists; LZ4 rows plus a zero-fill row, which is what the
default needs):

| Composition | one source, before the split | components via `ld`, end of stage A | linked by the packer, now | now, stored + zero rows |
|---|---|---|---|---|
| `daisy-seed-stock-bl` | 1008 | 1164 | 1036 | 844 |
| `daisy-seed-no-bl` | 1124 | 1340 | 1172 | 980 |
| `daisy-seed-stock-bl-timing` | 1084 | 1248 | 1124 | 932 |
| `daisy-seed-no-bl-timing` | 1184 | 1424 | 1252 | 1060 |

- Splitting into components cost 156 to 240 B: each component has its own
  literal pool, and the decoders, hooks and failure path are reached through
  tables or by symbol.
- The packer's linker wins that back by generating the dispatch (no tables, no
  walk: 120 to 128 B), pruning decoders to the methods the rows use (36 B
  when the rows use LZ4, and 228 B when they need no LZ4 at all) and packing
  sections (0 to 4 B).
- Now it is 28 to 68 B over the single source with LZ4 rows, and 124 to 164 B
  under it with stored rows, since the single source carried every decoder.
- Making the fail blinker's LED constants rather than patchable parameters
  (the Daisy Seed's LED is fixed) saved a further 48 B on the no-bl
  compositions (previously 1220 and 1300 with LZ4 rows, 1028 and 1108 with
  stored rows).
- The `ld` build of the same lists is 1200, 1328, 1284 and 1412 B, which is
  also what the packer's linker gives in table mode (13.9).

The full table, with each option separately, is in the Daisy Seed `NOTES.md`,
section 9.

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

### 13.13 A second platform, on paper **[survey 2026-12-20; not measured]**

Status: a thought exercise, to test where the platform boundary sits
(13.5) and what the core still lacks. Chip facts are from datasheets, not
measured. Nothing here is built.

**The question.** Platforms are described in TOML profiles and a library of
target code, with no host-side module. Is that enough, or has the tool
become specific to its first board? A search of `daisypack.py` finds no
board addresses, part names or component names: the board lives entirely
in the profiles and the library. The open question is whether other boards
need logic that data cannot express.

**Candidates.**

| Board | Core | Flash / RAM / external | Fit |
|---|---|---|---|
| STM32F746 Discovery | M7 | 1 MB / 320 KB / 16 MB QSPI, 8 MB SDRAM | fits; needs a multi-region image |
| STM32F411 Black Pill | M4F | 512 KB / 128 KB / optional SPI flash, not mapped | fits; SPI flash needs sources (13.11) |
| STM32F103 Blue Pill | M3 | 64-128 KB / 20 KB / none | fits; little value |
| ESP32 classic, ESP32-CAM | Xtensa LX6 | external flash via MMU; PSRAM (data only) | out of scope: another architecture |
| ESP32-S3 N16R8 | Xtensa LX7 | 16 MB flash, 8 MB PSRAM (executable) | out of scope: another architecture |

**STM32F746 Discovery.** The closest to the Seed, and the one that shows
the largest gap. No bootloader brings up the QSPI, so the stub must start
from internal flash, bring the QSPI up, and only then read rows from it.
Today a profile has one `[region]`; this board needs an image across two
non-volatile regions, with the header and table in the one mapped at reset,
and a bring-up component that runs before any row in the other is read.
The rest is ordinary: F7 clock and SDRAM components, the same cache
hand-off (also an M7), scratch in DTCM, and the board's fixed SDRAM timing
as parameters.

**STM32F411 Black Pill.** No memory-mapped external memory, so the use is a
compressed image in internal flash, unpacked into RAM: code that runs from
RAM, stored compressed, within 128 KB. If the optional SPI flash is fitted,
reading from it is exactly a source (13.11). The profile is a `no-bl` style
one at the reset address, or one placed after a UF2 or DFU bootloader.

**STM32F103 Blue Pill.** It works like the Black Pill, but neither feature
pays much:
- The app's own startup already copies `.data` and zeroes `.bss`, and the
  usual RAM-function attributes put those functions into `.data`, so they
  are copied anyway.
- There is one RAM bank, so there is nothing to place elsewhere.
- Compression is capped by RAM: only what fits in 20 KB (with the stub's
  stack and the decoder's work area) can be unpacked, so at most a few KB
  of flash are saved, while the stub costs a few hundred bytes of 64 KB.
The FPU and cache components do not apply. The generic ones (LZ4, deflate,
CRC, `irq_quiesce`) carry over once built for the M3.

**ESP32 classic, ESP32-CAM, ESP32-S3.** Not a new platform but a new
architecture. The core assumes Cortex-M in the stub linker (Thumb
relocations), the ELF facts, how it finds the vectors and the reset
handler, and the hand-off (MSP, VTOR). Xtensa relocations are hard (literal
pools, `L32R`). The boot model differs too: the ROM loads a second-stage
bootloader, which loads the app's segments from an `esp-image` file (not
an ELF), with flash mapped through the MMU in 64 KB pages. That loader
already copies RAM segments, so a compressing loader belongs in or beside
it, not in a stub after it. PSRAM on the classic part holds data only; the
S3 can execute from it, so it is the more interesting of the two. Low
value, high cost.

**Where the value lies, by part size.**
- **Large parts with several RAM regions** (F3/F4 CCM; F7/H7 ITCM, DTCM
  and D2; external SDRAM): both features pay. Zero and stored rows place
  and fill sections in banks that vendor startup code ignores, with no app
  code, and compression saves flash.
- **Mid-size parts** (F411-class): compression of what runs from RAM.
- **Small single-bank parts** (F103-class): little. Supported because the
  generic components cost nothing to rebuild, not as a goal.

**What it adds to the core.** All are general, and none needs a host-side
module:
1. **Multi-region images** (F746): the stub and table in the region mapped
   at reset, rows in others brought up by components first.
2. **Sources** (13.11, already proposed): non-mapped storage such as SPI
   flash or an SD card.
3. **A CPU match check [built 2026-12-20]:** a library is built for one core
   (M3, M4F, M7). The packer compares the library's CPU (13.8) with the app
   ELF's ARM build attributes and refuses a library newer than the app, or
   one that uses FP with an app that does not. Small.
4. **The clock raise** (already on the list): without it the stub decodes
   at the reset clock, 8 to 16 MHz on these parts. A board's PLL values are
   fixed, so they are profile parameters, not code.

**Conclusions [decided 2026-12-20].**
- The scope is Cortex-M, ARMv7-M and later (section 1).
- Platforms stay in TOML and libraries; the module slot stays reserved and
  empty (13.5).
- Another architecture is a sibling project, not a plug-in. It would reuse
  this design and the CPU-independent half of the host tool nearly as is:
  the row format, the compressors and row planning, the config and profile
  schemas, and the report and provenance record. New would be everything
  the architecture touches: the stub, its linker, the ELF facts, the
  hand-off, the output format and the boot model. If that project becomes
  real, the clean step is to split that half of `daisypack.py` into a
  shared module; until then, nothing is planned for it. RISC-V (ESP32-C3,
  C6; CH32V) would be a better second architecture than Xtensa.
