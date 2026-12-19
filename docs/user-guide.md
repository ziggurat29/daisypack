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
- `profiles/`: one TOML file per supported board and host (bootloader or
  none), and one stub component library per platform (`daisy-seed.a`). The
  stub is linked from that library when you pack, for each image.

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
  `--stub-library` there; in a bundle it sits beside the profile and nothing
  needs passing. The report lists every component, its version and size, and
  why it is in (named by the profile, added, required, needed for a symbol,
  the default of an alternatives group, or the decoder of a method the rows
  use), the hook order of each phase, and the parameters. The output ELF
  carries the same in a non-loaded section, `.daisypack.stub`, which `info`
  prints.
- `--stub-library LIB.a`: link the stub from this library instead of the
  profile's `stub_library`.
  - `--stub-add COMP`, `--stub-remove COMP`: change the profile's list (also
    `[stub] add = [...]`, `remove = [...]` in the app config).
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
  daisypacked image. There is no option to force a stub.
- `daisypack info`: what is in a stub, or in a packed image (and, if its
  stub was linked from a library, the stub's record).
- `daisypack check-library LIB.a`: check a component library for clashes
  (for stub authors; see `src/stubs/common/README.md`).
- Wiring it into a make build.

## 6. Flashing and debugging the output

- The output ELF is both what you flash and what you debug with.
- `objcopy`, openocd, STM32CubeProgrammer and `dfupack.py` all take it.

## 7. Choosing a profile

- `daisy-seed-stock-bl`: under the stock Daisy bootloader, in QSPI.
- `daisy-seed-no-bl`: no bootloader, in internal flash.
- What a profile can and cannot do, and why a mismatch is a pack-time
  error.

## 8. Notes for libDaisy apps

To be moved here from design section 8: the QSPI reinit, writing QSPI, the
recovery path, and `boot_info`.

## 9. Errors and what they mean
