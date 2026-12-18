# stubs/daisy-seed: Electrosmith Daisy Seed (STM32H750)

One source (`hooks.c`, `info.c`), built once per variant with `-D` defines.
From the repo root, in the toolchain container:

    make -C src/stubs/daisy-seed

Each variant is `build/stubs/daisy-seed/<name>/<name>.elf`:

| Variant | Profile | Host | Region | Hooks |
|---|---|---|---|---|
| `daisy-seed-stock-bl` | `daisy-seed-stock-bl` | stock Daisy bootloader | QSPI `0x90040000` | failure: `INF_TIMEOUT` + reset |
| `daisy-seed-no-bl` | `daisy-seed-no-bl` | none | internal flash `0x08000000` | hand-off: libDaisy `boot_info`; failure: LED blink code |
| `daisy-seed-stock-bl-timing` | `daisy-seed-stock-bl` | as above | as above | as above, plus the cycle count |
| `daisy-seed-no-bl-timing` | `daisy-seed-no-bl` | as above | as above | as above, plus the cycle count |

The `-timing` variants are the same stub with `-DDS_TIMING`: the entry hook
starts the DWT cycle counter and the hand-off hook stores it (below). Use
them to measure load time; ship the plain ones. A variant is the host
define (`DS_HOST_STOCK_BL` or `DS_HOST_NO_BL`) plus feature defines; a new
feature (for example an SDRAM bring-up hook) is one more define in the
Makefile's variant list and its code in `hooks.c`.

The stub runs at reset clocks (64 MHz HSI) with caches off and no HAL. The
packer takes a stub from a profile, or from `pack --stub`.

## Diagnostic words

The top 16 bytes of backup SRAM (`0x38800000`, enabled by the hooks) carry a
fixed contract, used by the hardware test runner and the self-test app. The
defines are in `daisy_seed_diag.h`.

| Address | Name | Written by | Value |
|---|---|---|---|
| `0x38800FF0` | `DIAG_FAIL` | failure hook | `0xFA110000 \| reason` (reasons: `daisypack_stub.h`) |
| `0x38800FF4` | `DIAG_CYCLES` | `-timing` hand-off hook | DWT cycles, entry hook to hand-off |
| `0x38800FF8` | `DIAG_APP_RESULT` | the self-test app | `0x600DF00D` pass, or `0xBAD00000 \| check` |
| `0x38800FFC` | reserved | nobody | 0 |

libDaisy's `boot_info` is at `0x38800000` (`NOTES.md`, section 7).

## Failure behaviour

- **stock-bl:** write `DIAG_FAIL`, set `boot_info.status = INF_TIMEOUT`, reset
  the chip. The bootloader then stays in DFU.
- **no-bl:** write `DIAG_FAIL`, then blink the LED (PC7) forever: reason N is
  N blinks (about 250 ms on, 250 ms off), then a pause of about 1.5 s.

Deferred until needed and tested on hardware: a split profile (stub in
flash, payloads in QSPI) and the SDRAM variants (see `NOTES.md`, section 5).
