# stubs/daisy-seed: Electrosmith Daisy Seed (STM32H750)

A set of components (`components/*.c`, plus the generic ones in
`../common/`), each compiled once and archived as
`build/stubs/daisy-seed/daisy-seed.a`. **The archive is what ships: the packer
links the stub from it at pack time** (the profiles name it with
`stub_library`; in this repo pass `--stub-library
build/stubs/daisy-seed/daisy-seed.a`). To vend the platform, make a bundle
(a `.dpb`: a zip of the objects, the profiles and a manifest) from the
archive and `profiles/`: `daisypack bundle
--stub-library build/stubs/daisy-seed/daisy-seed.a --profile-dir
src/stubs/daisy-seed/profiles --platform daisy-seed --version 1
--default-profile daisy-seed-stock-bl -o dist/daisy-seed-1.dpb` (user guide,
section 5a). The variants below are the same
component lists linked with `ld` (`Makefile`, and `NOTES.md` section 9): the
reference the packer's linker is tested against, the stubs the hardware
experiments use, and the override (`pack --stub`). From the repo root, in the
toolchain container:

    make -C src/stubs/daisy-seed
    make -C src/stubs/daisy-seed experiments

Each `ld`-built variant is `build/stubs/daisy-seed/<name>/<name>.elf`:

| Variant | Profile | Host | Region | Hooks |
|---|---|---|---|---|
| `daisy-seed-stock-bl` | `daisy-seed-stock-bl` | stock Daisy bootloader | QSPI `0x90040000` | failure: `INF_TIMEOUT` + reset |
| `daisy-seed-no-bl` | `daisy-seed-no-bl` | none | internal flash `0x08000000` | hand-off: libDaisy `boot_info`; failure: LED blink code |
| `daisy-seed-stock-bl-timing` | `daisy-seed-stock-bl` | as above | as above | as above, plus the cycle count |
| `daisy-seed-no-bl-timing` | `daisy-seed-no-bl` | as above | as above | as above, plus the cycle count |

The `-timing` variants are the same stub plus the component `ds_timing`: its
entry hook starts the DWT cycle counter and its hand-off hook stores it
(below). Use them to measure load time; ship the plain ones. A variant is a
host's failure component (`ds_fail_dfu` or `ds_fail_blink`) plus feature
components; a new feature (for example an SDRAM bring-up hook) is a new
component in `components/` and its name in the variant lists (`variants.mk`,
which the Makefile and the host tests both read) or a profile's
`components`. The packer's own link of the same list is smaller than the
`ld` one (`NOTES.md` section 9) and needs no toolchain at pack time.

The stub runs at reset clocks (64 MHz HSI) with caches off and no HAL. The
packer links it from the profile's library, or takes a prebuilt one from
`pack --stub`. If the app has nothing to load (no RAM rows), no stub is
attached at all and the app is written unchanged; the hand-off effects below
(for example `boot_info` and the FPU enable on `daisy-seed-no-bl`) then do not
happen.

## Diagnostic words

The top 16 bytes of backup SRAM (`0x38800000`, enabled by the hooks) carry a
fixed contract, used by the hardware test runner and the self-test app. The
defines are in `daisy_seed_diag.h`.

| Address | Name | Written by | Value |
|---|---|---|---|
| `0x38800FF0` | `DIAG_FAIL` | failure hook | `0xFA110000 \| reason` (reasons: `daisypack_stub.h`) |
| `0x38800FF4` | `DIAG_CYCLES` | `-timing` hand-off hook | DWT cycles, entry hook to hand-off |
| `0x38800FF8` | `DIAG_APP_RESULT` | the self-test app | `0x600DF00D` pass, or `0xBAD00000 \| check` |
| `0x38800FFC` | `DIAG_APP_IRQ` | the self-test app | `0x1A000000 \| bits`: the interrupt state the stub handed over (bit 0 SysTick running, 1 an NVIC line enabled, 2 an NVIC line pending, 3 an exception ran before the app's reset handler) |

libDaisy's `boot_info` is at `0x38800000` (`NOTES.md`, section 7).

## Failure behaviour

- **stock-bl:** write `DIAG_FAIL`, set `boot_info.status = INF_TIMEOUT`, reset
  the chip. The bootloader then stays in DFU.
- **no-bl:** write `DIAG_FAIL`, then blink the LED (PC7) forever: reason N is
  N blinks (about 250 ms on, 250 ms off), then a pause of about 1.5 s. The
  LED and the rate are compile-time constants of `ds_fail_blink`, not
  parameters: a board with another LED has its own fail component.

Deferred until needed and tested on hardware: a split profile (stub in
flash, payloads in QSPI; see `NOTES.md`, section 5). SDRAM destinations are
built: the component `ds_sdram_16mx32` is linked when a row loads into SDRAM
(`NOTES.md`, section 10).
