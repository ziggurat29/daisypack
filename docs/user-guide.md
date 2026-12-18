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
- `profiles/`: one TOML file and one stub ELF per supported board and host
  (bootloader or none).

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
- `--stub STUB.elf`: use this stub instead of the one the profile names
  (for stub development, or stubs built outside the profile directory).
  The path is relative to the current directory and must exist, even for
  `--dry-run`. The report's `stub` line names the stub used.
- `daisypack info`: what is in a stub, or in a packed image.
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
