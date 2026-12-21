# daisypack user guide

This guide covers how to use the tool. It comes with `daisypack.py` and the
platform bundle, and needs nothing else. The design and its reasons, the
Daisy Seed measurements, and how to write a stub or a profile for another
board are documented in the daisypack source repository; you do not need
them to use the tool.

## 1. What daisypack does

- It turns a linked firmware ELF into a *self-loading* ELF. The output
  carries a small stub that copies, or decompresses, chosen sections into
  RAM at boot, then starts the app as usual.
- Sections that are not packed stay where they were linked: XIP code,
  constants and assets.
- Your app is never relocated, and needs no code changes.

## 1a. Simplest use

Put the platform's bundle, `daisy-seed-1.dpb`, in the same directory as
`daisypack.py`, then pack your linked ELF from anywhere:

```
python daisypack.py app.elf
```

That writes `app.packed.elf` beside `app.elf`, using the method the profile
names (lz4) and no app config. The profile is chosen from the ELF: of the
bundle's profiles, the ones whose memory the app's sections fit (by address
only, not size). If only one fits, that one is used; if several do, the
bundle's default (`daisy-seed-stock-bl`) is used when it is among them. The
report says which and why, for example
`(the only profile that fits this ELF)` or
`(bundle default; also fits: daisy-seed-no-bl)`. An app that runs entirely
from RAM fits both a bootloader profile and a no-bootloader profile, so the
default decides; use `--profile` to choose the other. If none fits, or several
fit and the default is not one of them, the error says so and asks for
`--profile` or `-c`. Flash or debug `app.packed.elf` instead of `app.elf`.
Adjust it only as needed:

- `-o OUT.elf`: another output name.
- `--method deflate` (or `stored`, `lz4`): another storage method for the
  sections that load into RAM; `--verify` makes the stub check each row's CRC
  after loading.
- `--profile daisy-seed-no-bl`: another profile, for example a board with no
  bootloader.
- `-c app.toml`: an app config, for fine control (section 4). It names its own
  profile, so it cannot be combined with `--profile`.
- `--dry-run`: print the layout and write nothing.

`pack` is the default command, so `python daisypack.py --dry-run app.elf` also
works; the other commands (`info`, `unpack`, `check-library`, `bundle`) are
named as usual.

## 2. What you get

- `daisypack.py`: one file, Python 3.11+, standard library only.
- A platform bundle per board (section 5a), for example `daisy-seed-1.dpb`:
  the profiles (one TOML per supported board and host, bootloader or none)
  and one stub component library (`daisy-seed.a`, as loose objects). The
  stub is linked from that library when you pack, for each image.
- This guide.

## 3. Deciding what runs from RAM: your linker script

- The linker decides where things run, and daisypack decides how they are
  stored.
- Give a section a RAM load address to have it loaded at boot. Sections
  linked to run in place in QSPI (or internal flash) stay there.
- The libDaisy `BOOT_SRAM` script works unmodified: it loads the whole app,
  so the image runs entirely from RAM.
- Initialised data or code linked straight into RAM (`> RAM AT> RAM`) needs
  no copy loop in `startup.s`: the stub puts it there. Always write the
  `AT>`; GNU ld otherwise may give the section a flash LMA.
- Extra `NOBITS` sections are not zeroed unless you opt in with
  `zero = true` (section 4). The report's `left to app` lines list what the
  stub leaves to your startup code: a `.data` copy whose VMA differs from its
  LMA, and the `.bss` ranges it did not zero:

  ```
  left to app .data  copy 0x240034F4 -> 0x20000000  64 B   (VMA != LMA)
  left to app .bss   nobits 0x20000040 .. 0x20000140  256 B   not zeroed by the stub
  ```

## 4. The app config

An app config is optional (section 1a); most apps need none. It is a TOML
file, given with `-c`. Its keys:

- `profile` (required): the profile to use.
- `[defaults]`: `method` and `verify`.
- `[sections."<name>"]`: per-section overrides (`method`, `verify`,
  `zero`). `zero = true` zero-fills a `NOBITS` section at load, and cannot be
  combined with `method`.
- `[app]`: `vectors`, the symbol of the app's vector table (the profile has a
  default).
- `[reserve.<name>]`: non-volatile ranges (`start`, `size`) your app writes
  itself, which the image must keep clear.
- `[region]` and `[memory.<name>]`: `limit`, to narrow the profile's output
  region or a memory range. An app config can only narrow.
- `[stub]`: `add`, `remove`, `needs`, `irq` and `[stub.params]`, as in
  section 5.

Example, for an app behind the stock bootloader whose code runs in place in
QSPI while its tables and buffers are loaded into RAM:

```
profile = "daisy-seed-stock-bl"

[defaults]
method = "lz4"

[sections.".text"]       # in place: a verify-only row
verify = true

[sections.".rand_table"]
method = "stored"        # incompressible: LZ4 would only expand it

[sections.".zero_buf"]
zero = true              # NOBITS, opted into zero-fill
```

## 5. Running it

- `daisypack pack IN.elf [-c app.toml | --profile NAME] [-o OUT.elf]`. `-o`
  defaults to the input's name with `.packed.elf` (`app.elf` gives
  `app.packed.elf`, beside it). `-c` and `--profile` are both optional and
  exclusive; with neither, the profile is chosen from the one bundle in
  effect by what fits the ELF (sections 1a and 5a).
- `--method NAME` and `--verify`: the default storage method (`stored`, `lz4`
  or `deflate`) and whether rows are CRC-checked after loading. For a
  section's method the order is: the app config's `[sections."X"]` entry,
  `--method`, the app config's `[defaults]`, the profile's `[defaults]`, and
  last the tool's own default, `lz4`. `verify` goes the same way (`--verify`
  sets it true). `xip` and `zero` are not methods you pick: a section is
  in place because of its load address, and zero-filled by `zero = true`. The
  report's `method` line gives the default and where it came from: `(--method)`,
  `(app config)`, `(profile NAME)` or `(tool default)`, for example
  `method     lz4 (profile daisy-seed-stock-bl)`.
- **The stub must be able to decode the method.** Before packing, the packer
  checks every method the rows use against the methods the library or bundle
  being linked can decode (and the tool must be able to encode it). A method
  the bundle lacks is refused up front: `daisy-seed-1.dpb: decodes stored,
  lz4; deflate is not one of them`. `daisypack info BUNDLE` and `daisypack
  check-library` list what a library decodes; with `--stub`, the prebuilt
  stub's own list is used.
- `--dry-run` prints the layout report and writes nothing. `--map FILE`
  writes the same report to a file. See below.
- **The stub is linked at pack time, by default.** A profile names a component
  library with `stub_library` (relative to the profile; `daisy-seed.a` for
  the Daisy profiles) and lists the stub's `components`. The packer links
  only what the profile and the image need, and the decoders only for the
  methods the rows use. With a bundle (section 5a) the profile finds its
  library in the bundle and nothing needs passing. The report lists
  every component, its version and size, and why it is in (named by the
  profile, added, required, needed for a symbol, the default of an
  alternatives group, or the decoder of a method the rows use), the hook order
  of each phase, and the parameters. The output ELF carries the same in a
  non-loaded section, `.daisypack.stub`, which `info` prints.
- `--stub-library LIB`: link the stub from this library (an `.a`, a bundle
  file or a bundle directory) instead of the profile's `stub_library`.
  - `--stub-add COMP`, `--stub-remove COMP`: change the profile's list (also
    `[stub] add = [...]`, `remove = [...]` in the app config).
  - Hand-off state: the profile's `[handoff]` table has `launcher_leaves` and
    `needs` (lists of tags such as `fpu`). The pack fails when a need is
    neither left by the launcher nor provided by a component of the stub. An
    app config may replace the profile's list with `[stub] needs = [...]`
    (`needs = []` for an app that does not use the FPU).
  - Interrupt policy: `irq = "restore"` (the default) or `"quiesce"`, in the
    profile's `[handoff]` table or replacing it in the app config's `[stub]`.
    `restore` hands the app the launcher's PRIMASK and whatever interrupt
    sources the launcher left live (the stock Daisy bootloader leaves
    SysTick and an IRQ line running). `quiesce` adds the component
    `irq_quiesce`, which stops SysTick and disables and clears every NVIC
    line; PRIMASK is still the launcher's. It needs a stub linked from a
    library, and it is an error to also remove `irq_quiesce`. The report has
    an `irq` line.
  - `--stub-param NAME=VALUE`: set a component parameter, if the component
    has any (for example `ds_cache_ic` and `ds_cache_dc` of `ds_cache_enable`;
    also `[stub.params]` in the profile or the app config; the command line
    wins, then the app config, then the profile). Most decisions are not
    parameters but build-time constants: the Daisy Seed's fail blinker, for
    example, always uses the user LED, PC7.
  - `--unsafe-no-cache-maintenance`: allow a stub without the hand-off cache
    maintenance. For negative-control tests only; the report says so.
  - `--stub-table`, `--stub-all-decoders`, `--stub-ld-order`: turn off the
    linker's size optimisations (generated dispatch, decoders only for the
    methods used, padding-aware layout), for comparison with an `ld` build.
  - `--emit-stub FILE`: also write the linked stub as its own stub ELF.
- `--stub STUB.elf`: the override: use this prebuilt stub ELF (one built
  outside daisypack, or written by `--emit-stub`) instead of linking one. The path is
  relative to the current directory and must exist, even for `--dry-run`.
  The report's `stub` line names the stub used. It is exclusive with
  `--stub-library`, and the options that shape a linked stub (`--stub-add` and
  the like) do not apply to it.
- **Nothing to load.** If the app has no RAM rows (everything stays in place
  in flash: no section with a RAM load address, no `zero = true` section, and
  no section asking for a `verify` row), there is nothing for a stub to do.
  `pack` then attaches no stub: it writes the app unchanged (the output's
  loadable bytes are the input's), with no vector patch, no header and no
  `.daisypack` sections, and the report says `nothing to load: no stub
  attached; the app is written unchanged`. `--dry-run` says the same. Every
  check that applies to the app still runs: region fit, the profile's host
  acceptance rules (applied to the app's own, unpatched vector), reserves, and
  the rule that the app's vector table is at the region base. Note that a
  stub does more than load: on `daisy-seed-no-bl` it also writes `boot_info`
  and enables the FPU. An app that relies on such hand-off side effects must
  not expect them when no stub is attached (the report names the profile's
  components as a reminder). `daisypack info` on the result says it is not a
  daisypacked image.
- **An already-packed input is refused.** `pack` (and `--dry-run`) stops
  with `IN.elf is already daisypacked (stub at 0x..., 'id'; found: ...);
  pack the original ELF, or `daisypack unpack` it first`. It knows by the
  sections only the packer writes (`.daisypack`, `.daisypack.src`,
  `.daisypack.vector`, `.daisypack.stub`), or, for a copy stripped of its
  section table, by the vector leading to a stub head whose SLI header is
  valid and whose table CRC checks. An app packed with nothing to load is the
  app itself, so it is not refused.
- **Provenance.** Every packed output carries a non-loaded section,
  `.daisypack.src`, recording what `unpack` needs to rebuild the input
  exactly: the input's loadable and NOBITS sections (index, name, type,
  flags, VMA, LMA, size, alignment, file position, and which row or XIP span
  each came from), the input's program headers, its entry point, the vectors
  symbol and its value, and the original reset word the packer patched. It
  costs no flash.
- `daisypack unpack PACKED.elf -o APP.elf`: rebuild the app ELF a packed
  image was made from. Every row CRC, the table CRC and the image CRC are
  checked first; a mismatch is an error and nothing is written. With the
  `.daisypack.src` record, the result has the input's sections, program
  headers, entry and symbols, and packing it again with the same config and
  stub gives the same packed image, byte for byte. So a packed image can be
  repacked (another config, another stub) without the original ELF. Without
  the record (an older output, or a stripped copy), unpack is best effort:
  one section per XIP span and per row, with generic names (`.xip.0`,
  `.row.1`, `.zero.2`), VMA = LMA, the vectors symbol only, and `e_entry` set
  to the app's reset handler. It says what it could not restore, and warns
  that a repack may differ (a config that names sections will not match).
- `daisypack info FILE`: what is in a stub, a packed image or a bundle. For a
  packed image (and, if its stub was linked from a library, the stub's
  record) it also says whether `unpack` is exact (provenance present) or best
  effort only.
- `daisypack check-library LIB`: check a component library for clashes
  (mainly for stub authors). `LIB` is an `.a`, a bundle directory or a bundle
  file.

**Reading the layout report.** This is a trimmed `--dry-run` of an all-RAM app
(the component lines and most of the hand-off lines are left out, marked
`...`):

```
region     0x90040000 .. 0x907FF000   (profile daisy-seed-stock-bl)
profile    daisy-seed-stock-bl from ...\daisy-seed-1.dpb (profiles/daisy-seed-stock-bl.toml) (bundle default; also fits: daisy-seed-no-bl)
method     lz4 (profile daisy-seed-stock-bl)
vector    0x90040000 .. 0x90040008   synthesised: sp 0x20020000 (scratch top), entry stub
stub       0x90040008 .. 0x9004045C   daisy-seed.a (1,108 B, 'daisy-seed-stock-bl:1a48967f', ABI 1; decodes lz4, xip)
  cpu      library v7E-M, app v7E-M: ok
  ...
  needs    fpu: launcher
  irq      restore: PRIMASK as the launcher left it; interrupt sources untouched
  ...
scratch    0x2001FFB0 .. 0x20020000   top of dtcm, 80 B: stack 80 B (no decoder work area)
header     0x9004045C .. 0x90040498   1 row
payload    0x90040498 .. 0x90041AF8   .isr_vector .text .comp_table .rand_table .data -> 0x24000000 lz4 13,620 -> 5,728
end        0x90041AF8   used 6,904 / 8,122,368   slack 8,115,464
image      0x90040000 .. 0x90041AF8   6,904 B  image_crc 0x06290C5A  table_crc 0xD28F6560  fill 0xFF 0 B
host       entry 0x90040009 accepted; sp 0x20020000 accepted
left to app .data  copy 0x240034F4 -> 0x20000000  64 B   (VMA != LMA)
left to app .bss   nobits 0x20000040 .. 0x20000140  256 B   not zeroed by the stub
```

- `region`, `profile`, `method`: the output region, which profile and from
  where, and the default method and its source.
- `vector`: how the entry vector is made. With no app content at the region
  base it is synthesised (initial SP and the stub entry); when the app has its
  own vector table there (code that runs in place), it is patched so word 1
  points at the stub (`patched: app vector table, word 1 -> stub`).
- `app XIP`: ranges that stay in place (only when there are some).
- `stub`, `comp`, `leaves`, `state`, `needs`, `irq`: the stub and its
  components, what each leaves set for the app, and the hand-off state check.
- `header`, `payload`, `zero`: the table and one line per row (compressed
  size after the arrow); `zero` lines are stub zero-fills.
- `end`, `image`: how much of the region the image uses, and its CRCs.
  `slack` is what is left of the region.
- `host`: the profile's acceptance rules, applied to the entry and SP.
- `left to app`: what the stub did not do (above).

## 5a. Bundles

A bundle is one file for one platform, conventionally named `*.dpb` (the
extension is only a convention: the file is a zip, and the tool recognises a
bundle by its content, whatever it is called; `bundle -o` insists on `.dpb`).
It holds the stub component objects (`objects/*.o`), the platform's profiles
(`profiles/*.toml`) and a `manifest.toml`. With a bundle you need no other
file beside `daisypack.py`.

**Using one.** Any of these makes the bundle's profiles available, and a
profile from a bundle links that bundle's library:
- the *sidecar*: a `*.dpb` file in the same directory as `daisypack.py`. This
  is the usual way: deploy `daisypack.py` somewhere on your path, drop the
  bundle beside it, and run it from anywhere;
- `--bundle PATH` on `pack` (repeatable);
- the environment variable `DAISYPACK_BUNDLES`, a list of bundle paths (or
  directories of `*.dpb` files) separated by `;` on Windows and `:`
  elsewhere.

The sidecar is used only when no `--bundle` is given and `DAISYPACK_BUNDLES`
is unset or empty. If there are several sidecars, that is an error whenever
the tool needs to choose among them: when nothing names a profile (there is
then no single default), or when the named profile is in more than one. The
message lists them and asks for `--bundle`. A profile name found in only one
of them is fine.

```
daisypack pack app.elf --bundle daisy-seed-1.dpb
```

Profiles are looked up in this order, and the first match wins:
`--profile-dir` (repeatable), `--bundle`, the directories in
`$DAISYPACK_PROFILES`, `$DAISYPACK_BUNDLES`, `profiles/` beside the tool, and
the sidecar bundles. The report's `profile` line says which file, or which
bundle and member, was used. A profile in a bundle that `extends` another
looks in its own bundle first. `--stub-library` (an `.a`, a bundle file or a
bundle directory) still overrides the profile's library.

**Which profile.** With `-c APP.toml`, the config's `profile`. With
`--profile NAME`, that profile, searched as above (a name ending in `.toml` is
a file, relative to the current directory). Both are used as named, with no
search. With neither, the profile comes from the one bundle in effect (the one
`--bundle`, else the one in `DAISYPACK_BUNDLES`, else the sidecar; with none or
several bundles there is no choice to make, and the error says so). `pack`
tries each profile in that bundle against the ELF: a profile fits when every
loadable section is inside one of its usable memory ranges, and XIP sections
are inside its output region. Only addresses count; size is checked later, as
in any pack.

- One profile fits: it is used, and the report line ends
  `(the only profile that fits this ELF)` (`the only profile in the bundle`
  when the bundle has just one).
- Several fit, and the bundle's `default_profile` is among them: the default is
  used, and the line ends `(bundle default; also fits: a, b)`. An app that runs
  entirely from RAM fits both a bootloader profile and a no-bootloader profile,
  so the default decides; use `--profile` to choose.
- Several fit and the default is not among them, or the bundle names no
  default: an error listing the fitting profiles, asking for `--profile`.
- None fit: an error giving, for each profile, why it does not fit, and
  suggesting `-c` or `--profile`.

`default_profile` is the manifest key naming the profile used when several fit.
A bundle made before the key existed works as before when one profile fits, but
names no default.

**Method and verify defaults.** A profile may have a `[defaults]` table with
`method` and `verify`, as an app config does (the Daisy Seed profiles say
`method = "lz4"`). A profile that `extends` another overrides it key by key.
The order, from strongest, is in section 5: the section's own entry,
`--method` / `--verify`, the app config's `[defaults]`, the profile's, the
tool's. What limits the methods an app may use is what the bundle's decoders
can do (the check in section 5).

**Looking at one.** `daisypack info BUNDLE` prints the platform, version,
the tool interface it needs, the CPU, the object count, the members CRC, the
methods its decoders handle, the profiles and the default profile:

```
bundle     daisy-seed-1.dpb (zip)
platform   daisy-seed
version    1
format     bundle_format 1, tool_interface 1
library    daisy-seed.a
cpu        v7E-M
objects    26
members    crc32 0x10CC83BF
methods    decodes stored, lz4, deflate
profiles   2: daisy-seed-no-bl, daisy-seed-stock-bl
default    profile daisy-seed-stock-bl
check      library OK
```

`daisypack check-library BUNDLE` checks the library and lists the methods it
decodes. A decoder for a method this tool cannot encode is listed as
`method N (this tool cannot encode it)`; it is not an error.

**Making one** (for stub authors; most users only use the bundle they were
given). From a built component library and a directory of profiles:

```
daisypack bundle --stub-library path/to/daisy-seed.a \
    --profile-dir path/to/profiles \
    --platform daisy-seed --version 1 --default-profile daisy-seed-stock-bl \
    -o daisy-seed-1.dpb
```

`--default-profile NAME` is the manifest's `default_profile`. It must name a
profile in the directory, and it is required when the directory has more than
one (with exactly one, that one is the default). `-o` must end in `.dpb`. It
refuses a library that fails `check-library`, a profile that does not
parse or names another library or a prebuilt stub, and objects that are not
all Cortex-M. The file is the same bytes every time you run it. The CPU is
read from the objects, not typed.

**The `cpu` line.** When the stub is linked, the report has a line such as
`cpu      library v7E-M, app v7E-M: ok`. The packer reads the ARM build
attributes of the library's objects and of your app. It refuses a library
built for a newer core than the app's (`v7E-M` code on a `v7-M` app), a
library that uses the FPU when the app is built without it, and ARMv6-M
apps (not supported). If the app or the library has no attributes, the line
says `not checked` and the pack goes on. With a prebuilt `--stub` the check
is skipped. The stub record in the output holds `cpu=` too.

## 6. Flashing and debugging the output

- The output ELF is both what you debug with and the source of what you
  flash. Debuggers and programmers that read ELF (openocd, STM32CubeProgrammer)
  take it as it is.
- To flash with a tool that wants a raw file, convert it with
  `arm-none-eabi-objcopy` (from an installed Arm GNU toolchain, or from a
  toolchain container):
  - `arm-none-eabi-objcopy -O binary app.packed.elf app.bin`
  - `arm-none-eabi-objcopy -O ihex app.packed.elf app.hex`
- The `.bin` starts at the lowest loadable address, which is the output
  region base: `0x90040000` for `daisy-seed-stock-bl` (flash it to QSPI at
  that address, for example with the stock bootloader's DFU), `0x08000000` for
  `daisy-seed-no-bl` (internal flash). The `.hex` carries the addresses.
  Only loadable sections go in; the `.daisypack.*` records do not.
- **Packing for `daisy-seed-no-bl` and flashing it to internal flash erases
  the stock Daisy bootloader**, which lives there. Getting it back means
  reflashing the bootloader.
- With `dfu-util`, flash the `.bin` to the region base, as libDaisy's
  `program-dfu` rule does. Under the stock bootloader (in its DFU mode):
  `dfu-util -a 0 -s 0x90040000:leave -D app.bin -d ,0483:df11`. For
  `daisy-seed-no-bl`, through the chip's own ROM DFU (BOOT held at reset):
  `dfu-util -a 0 -s 0x08000000:leave -D app.bin -d ,0483:df11`.

## 7. Choosing a profile

- `daisy-seed-stock-bl`: under the stock Daisy bootloader. The image is in
  QSPI at `0x90040000` (the bootloader's application slot) and the stub runs
  first, when the bootloader jumps to the image.
- `daisy-seed-no-bl`: no bootloader. The image is in internal flash at
  `0x08000000`, with a region limit of `0x08020000` (128 KiB, the whole
  flash), and the stub is the first thing the chip runs. QSPI is not mapped,
  so no section may live there: a build with sections in QSPI fits only
  `daisy-seed-stock-bl`, and `daisy-seed-no-bl` refuses it with `section
  .isr_vector: load range ... is in qspi, which is unavailable in profile
  daisy-seed-no-bl`. The stub also writes libDaisy's `boot_info` and enables
  the FPU, as the bootloader would have.
- An all-RAM app (for example a libDaisy `BOOT_SRAM` build) fits both
  profiles. Packed with `daisy-seed-no-bl`, it runs from internal flash with
  no bootloader (verified on hardware with a libDaisy USB audio app). Packed with
  `daisy-seed-stock-bl`, it runs behind the bootloader. This works because
  the code and data run from RAM; an app that also runs code or reads assets
  from QSPI needs a profile with QSPI, and the pack says so.
- The image must fit the profile's region. Internal flash is much smaller
  than QSPI, so a large app may pack for one profile and not the other; the
  error is `image end ... exceeds region limit ... by N B`.
- **Memory ranges.** Each `[memory.NAME]` of a profile has `kind` (`ram` or
  `nv`), `start`, `size`, and optionally `limit` (usable only up to there),
  `available = false` with a `why` (the packer refuses to place anything
  there), and, on RAM ranges only, `requires = ["component", ...]`. A linked
  stub gets the named components only when some row loads into that range
  (verify-only rows of in-place sections do not count); the report says why
  each is in. `--stub-remove` of such a component is refused, an unknown
  name is the usual unknown-component error, and `requires` on an `nv` range
  is an error at profile load. With a prebuilt `--stub` the packer cannot
  know what the stub contains, so it only warns that the rows need the
  component. Example: the Daisy profiles' SDRAM range requires
  `ds_sdram_16mx32`, which starts the FMC and the board's SDRAM before the
  load. Such a component is board-specific (named for the class of chip it
  drives); a board with another chip names its own.
- Both Daisy profiles keep backup SRAM (libDaisy's `boot_info`) and the D3
  SRAM (debugger scratch) unavailable for rows. The stock-bl profile also
  marks internal flash unavailable (the bootloader occupies it).
- **Caches during the load.** Both Daisy profiles turn the L1 I- and
  D-caches on while the stub loads (component `ds_cache_enable`). From
  QSPI this cuts an LZ4 load of a 146 KB app from about 1 s to 14 ms, and
  makes deflate practical. Before the jump, the stub cleans the D-cache,
  invalidates the I-cache and leaves the caches as the launcher had them
  (off, under both profiles), so your startup code sees the usual state. It
  costs about 160 B of stub. To leave it out, `[stub] remove =
  ["ds_cache_enable"]` (or `--stub-remove ds_cache_enable`); to keep only
  one cache, set `ds_cache_ic` or `ds_cache_dc` to 0 in `[stub.params]`.
- Writing a profile or a stub for another board or host is not covered here;
  see the daisypack source repository.

## 8. Notes for libDaisy apps

These are not checked by the tool. They matter most for layouts that mix
code running in place in QSPI with code loaded into RAM.

- **libDaisy initialises QSPI again when the vector table is not in QSPI.**
  `DaisySeed::Init()` calls `qspi.Init()` unless `SCB->VTOR` is in QSPI.
  After the stub hands off to a vector table in RAM, QSPI is reconfigured
  during `DaisySeed::Init()`, and while that runs nothing may execute or
  read in place from QSPI: not `DaisySeed::Init()` itself, and not any
  interrupt handler. The alternative is to keep the app's vector table in
  QSPI, so that the reinit is skipped.
- **Writing QSPI leaves memory-mapped mode.** Erases and programs (settings,
  banks) switch QSPI to indirect mode. During that time no code may run in
  place from QSPI and no asset may be read from it. The write path, and
  every interrupt handler that may run during it, must be in RAM, or
  interrupts must be masked. Getting this wrong is a hard fault that shows up
  only when saving. If the QSPI window is cacheable, invalidate the D-cache
  over the written range before reading it back through the mapping.
  Declare the written range in the app config's `[reserve]`.
- **Recovery.** The `daisy-seed-stock-bl` failure hook does what libDaisy's
  `ResetToBootloader(DAISY_INFINITE_TIMEOUT)` does: it sets
  `boot_info.status` and resets, so the bootloader stays in DFU.
- **`boot_info` under `daisy-seed-no-bl`.** libDaisy reads
  `boot_info.version` (in backup SRAM) to decide whether a bootloader ran
  before it, whenever the app does not run from internal flash. With no
  bootloader nothing would write it, and libDaisy would then keep the 64 MHz
  reset clocks and skip the LED and SDRAM setup. So the `daisy-seed-no-bl`
  stub writes `boot_info` as the bootloader would (version `v6_1`, status
  `INVALID`), and libDaisy sets up the clocks and peripherals itself. A
  `ResetToBootloader(...)` call in that profile just resets into the stub,
  which is harmless.

## 9. Errors and what they mean

Each error is one line, `daisypack: error: ...`, and nothing is written. The
text below is abbreviated; `...` marks the parts that vary.

- `-c and --profile are exclusive: the app config names the profile`: give
  one.
- `no profile named: ...`: neither `-c` nor `--profile` was given and there
  is no single bundle to choose from (none beside `daisypack.py`, or several
  with no one default). Pass `--bundle`, `--profile` or `-c`.
- `profile 'X' not found; searched: ...`: the name is in none of the places
  of section 5a. The message lists them.
- `no profile in BUNDLE fits ELF`: the ELF's load addresses fit no profile.
  Each profile's reason follows. Name one with `--profile` or `-c`.
- `several profiles in BUNDLE fit ELF (a, b) and ...; pass --profile NAME to
  choose`: the bundle's default is not among them, or it names none.
- `section S: load range ... is in R, which is unavailable in profile P: ...`
  and `... not inside any usable range of profile P`: the section's address
  is in a memory range the profile does not offer (for example QSPI under
  `daisy-seed-no-bl`) or in none.
- `image end ... exceeds region limit ... by N B`: the image does not fit the
  profile's region. Compress more (`--method deflate`), or choose another
  profile.
- `reserve 'R' ... intersects the image ...`: the image runs into a range
  you reserved.
- `host rules: ...`: the app's reset entry or initial SP is outside what the
  profile's host accepts.
- `stub scratch ... overlaps row ...` and `... overlaps NOBITS section ...`:
  the stub's stack would overwrite something the app loads or needs to
  survive. Move the section in your linker script.
- `LIB: decodes stored, lz4; deflate is not one of them`: the stub library
  cannot decode a method the rows use. Use another method, or a library that
  has the decoder.
- `the app needs hand-off state 'fpu', but the launcher does not leave it set
  and no component of the stub provides it`: add a component that sets it,
  or set `[stub] needs` in the app config.
- `this stub has no hand-off cache maintenance ...`: the stub lacks
  `ds_cache_handoff` (or its equivalent); the app could run from stale cache
  lines. Fix the component list. `--unsafe-no-cache-maintenance` is only for
  negative-control tests.
- `stub component X ... not in LIB`, `... removed, but ...`, `... several
  providers ...`: a component name is wrong, or a removal or choice leaves a
  symbol undefined or ambiguous. `daisypack check-library LIB` shows the
  library.
- `--stub and --stub-library are exclusive`, `--stub X: not found`.
- `IN.elf is already daisypacked ...`: pack the original, or `unpack` it.
- `not a daisypacked image ...`: from `unpack` or `info` on a file with no
  stub (an app packed with nothing to load is the app itself).
- `... packed image fails its checks, so it cannot be unpacked faithfully`:
  a row, table or image CRC does not match.
- `TOML syntax error`, `unknown key 'K'`, `... widens the profile's ...; app
  configs may only narrow`: the app config or profile is malformed.
