# daisypack user guide

Status: **outline**. To be filled in as the tool takes shape. The design
and its reasons are in `self-loading-image.md`; this guide covers only how
to use the tool.

## 1. What daisypack does

- It turns a linked firmware ELF into a *self-loading* ELF. The output
  carries a small stub that copies, or decompresses, chosen sections into
  RAM at boot, then starts the app as usual.
- Sections that are not packed stay where they were linked: XIP code,
  constants and assets.
- Your app is never relocated, and needs no code changes.

## 2. What you get

- `daisypack.py`: one file, Python 3.11+, standard library only.
- A platform bundle per board (section 5a): the profiles (one TOML per
  supported board and host, bootloader or none) and one stub component
  library (`daisy-seed.a`, as loose objects). The stub is linked from that
  library when you pack, for each image.

## 3. Deciding what runs from RAM: your linker script

- The linker decides where things run, and daisypack decides how they are
  stored.
- Give a section a RAM load address to have it loaded at boot. There are
  examples for selecting by object file, by section name, and by attribute.
- The libDaisy `BOOT_SRAM` script works unmodified: it loads the whole app.
- Initialised data or code linked straight into RAM (`> RAM AT> RAM`) needs
  no copy loop in `startup.s`: the stub puts it there. Always write the
  `AT>`; GNU ld otherwise may give the section a flash LMA.
- Extra `NOBITS` sections are not zeroed unless you opt in with
  `zero = true`. Reading the report's "left to app" lines.

## 4. The app config

- `profile`
- `[defaults]`: `method` and `verify`.
- `[sections."<name>"]`: per-section overrides (`method`, `verify`,
  `zero`).
- `[app]`: `vectors`.
- `[reserve]`: non-volatile ranges your app writes itself, which the packer
  must keep clear.

## 5. Running it

- `daisypack pack IN.elf -c app.toml -o OUT.elf`
- `--dry-run` and `--map`: reading the layout report, and leaving slack.
- **The stub is linked at pack time, by default.** A profile names a component
  library with `stub_library` (relative to the profile; `daisy-seed.a` for
  the Daisy profiles) and lists the stub's `components`. The packer links
  only what the profile and the image need, and the decoders only for the
  methods the rows use. In this repository the library is built to
  `build/stubs/daisy-seed/daisy-seed.a` (see the stub README), so pass
  `--stub-library` there; with a bundle (section 5a) the profile finds its
  library in the bundle and nothing needs passing. The report lists every component, its version and size, and
  why it is in (named by the profile, added, required, needed for a symbol,
  the default of an alternatives group, or the decoder of a method the rows
  use), the hook order of each phase, and the parameters. The output ELF
  carries the same in a non-loaded section, `.daisypack.stub`, which `info`
  prints.
- `--stub-library LIB`: link the stub from this library (an `.a`, a bundle
  zip or a bundle directory) instead of the profile's `stub_library`.
  - `--stub-add COMP`, `--stub-remove COMP`: change the profile's list (also
    `[stub] add = [...]`, `remove = [...]` in the app config).
  - Hand-off state: the profile's `[handoff]` table has `launcher_leaves` and
    `needs` (lists of tags such as `fpu`). The pack fails when a need is
    neither left by the launcher nor provided by a component of the stub. An
    app config may replace the profile's list with `[stub] needs = [...]`
    (`needs = []` for an app that does not use the FPU). Design 13.6a.
  - Interrupt policy: `irq = "restore"` (the default) or `"quiesce"`, in the
    profile's `[handoff]` table or replacing it in the app config's `[stub]`.
    `restore` hands the app the launcher's PRIMASK and whatever interrupt
    sources the launcher left live (the stock Daisy bootloader leaves
    SysTick and an IRQ line running). `quiesce` adds the component
    `irq_quiesce`, which stops SysTick and disables and clears every NVIC
    line; PRIMASK is still the launcher's. It needs a stub linked from a
    library, and it is an error to also remove `irq_quiesce`. The report has
    an `irq` line. Design 13.6.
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
- `--stub STUB.elf`: the override: use this prebuilt stub ELF (for example one
  built with `ld` and the stub Makefile) instead of linking one. The path is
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
- `daisypack info`: what is in a stub, or in a packed image (and, if its
  stub was linked from a library, the stub's record). For a packed image it
  also says whether `unpack` is exact (provenance present) or best effort
  only.
- `daisypack check-library LIB`: check a component library for clashes (for
  stub authors; see `src/stubs/common/README.md`). `LIB` is an `.a`, a bundle
  directory or a bundle zip.
- Wiring it into a make build.

## 5a. Bundles

A bundle is one zip for one platform. It holds the stub component objects
(`objects/*.o`), the platform's profiles (`profiles/*.toml`) and a
`manifest.toml`. With a bundle you need no other file beside `daisypack.py`.

**Using one.** Any of these makes the bundle's profiles available, and a
profile from a bundle links that bundle's library:
- `--bundle PATH` on `pack` (repeatable);
- the environment variable `DAISYPACK_BUNDLES`, a list of bundle paths (or
  directories of bundles) separated by `;` on Windows and `:` elsewhere;
- put the zip in a `bundles/` directory beside `daisypack.py`.

```
daisypack pack app.elf -c app.toml -o out.elf --bundle daisy-seed-0.1.zip
```

Profiles are looked up in this order, and the first match wins:
`--profile-dir`, `--bundle`, `$DAISYPACK_PROFILES`, `$DAISYPACK_BUNDLES`,
`profiles/` beside the tool, `bundles/` beside the tool. The report's
`profile` line says which file, or which bundle and member, was used. A
profile in a bundle that `extends` another looks in its own bundle first.
`--stub-library` (an `.a`, a bundle zip or a bundle directory) still
overrides the profile's library.

**Looking at one.** `daisypack info BUNDLE` prints the platform, version,
the tool interface it needs, the CPU, the object count, the members CRC and
the profiles. `daisypack check-library BUNDLE` checks the library.

**Making one** (for stub authors). Build the library, then:

```
daisypack bundle --stub-library build/stubs/daisy-seed/daisy-seed.a \
    --profile-dir src/stubs/daisy-seed/profiles \
    --platform daisy-seed --version 0.1 -o daisy-seed-0.1.zip
```

It refuses a library that fails `check-library`, a profile that does not
parse or names another library or a prebuilt stub, and objects that are not
all Cortex-M. The zip is the same bytes every time you run it. The CPU is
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

- The output ELF is both what you flash and what you debug with.
- `objcopy`, openocd, STM32CubeProgrammer and `dfupack.py` all take it.

## 7. Choosing a profile

- `daisy-seed-stock-bl`: under the stock Daisy bootloader, in QSPI.
- `daisy-seed-no-bl`: no bootloader, in internal flash.
- What a profile can and cannot do, and why a mismatch is a pack-time
  error.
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

## 8. Notes for libDaisy apps

To be moved here from design section 8: the QSPI reinit, writing QSPI, the
recovery path, and `boot_info`.

## 9. Errors and what they mean
