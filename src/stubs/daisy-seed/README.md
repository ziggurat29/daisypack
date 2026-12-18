# stubs/daisy-seed: Electrosmith Daisy Seed (STM32H750)

This directory builds one stub ELF per profile, from one `hooks.c`:

| Profile | Host | Region | Hooks |
|---|---|---|---|
| `daisy-seed-stock-bl` | stock DaisyBootloader | QSPI `0x90040000` | failure: `INF_TIMEOUT` + reset |
| `daisy-seed-no-bl` | none | internal flash `0x08000000` | hand-off: libDaisy `boot_info`; failure: ROM DFU or LED code |

Deferred until needed and tested on hardware: a split profile (stub in
flash, payloads in QSPI) and an SDRAM destination (see `NOTES.md`, section 5).
