# Daisy Seed profiles: design notes

These notes cover the Electrosmith Daisy Seed (STM32H750: 128 KB internal
flash, 8 MB QSPI), the first board daisypack supports. The generic design is
in `docs/self-loading-image.md`. Here are only the facts and choices that
belong to this board, its stock bootloader and libDaisy.

Claims are marked as in the design doc: **[verified]**, **[decided]**,
**[open]**.

## 1. Memory

- **RAM destinations:** AXI SRAM (`0x24000000`, 512 KB), ITCM
  (`0x00000000`, 64 KB), DTCM (`0x20000000`, 128 KB), D2 SRAM
  (`0x30000000`), D3 SRAM (`0x38000000`), and the 64 MB SDRAM at
  `0xC0000000` (section 10; the stub brings it up only when a row loads
  there).
- **Non-volatile:**
  - internal flash at `0x08000000`, 128 KB;
  - QSPI at `0x90000000`, 8 MB, but usable only up to the QSPI limit
    (section 6).
- **Do not load into D3 SRAM at `0x38000000`.** It is kept free as the
  debugger's flash-loader scratch (`debug/openocd.cfg`).
- **Backup SRAM** (`0x38800000`) holds libDaisy's `boot_info` (section 7).

## 2. Stock Daisy bootloader **[verified]**

From the stock Daisy bootloader's source, `shared/bootloader.cpp` (`startup_process`,
`FillTargetMemory`, `LoadProgramAndJump`) and `shared/bootloader.h`:

- **Acceptance.** It accepts an image if word 0 (SP) is not in QSPI,
  internal flash or an invalid address, and word 1 (entry) is in AXI SRAM or
  QSPI. A synthesised vector (SP in stub scratch, entry in QSPI) passes, and
  so does a patched XIP vector.
- **QSPI entry.** If the entry is in QSPI it does **no copy**. It resets,
  sets QSPI up in memory-mapped mode, and jumps with clocks at reset values
  (64 MHz HSI). That is the state the stub assumes.
- **AXI SRAM entry.** If the entry is in AXI SRAM, it copies a fixed 480 KB
  from QSPI into SRAM, whatever the image's size. Packed images therefore
  always present a QSPI entry, and the bootloader only ever sees the
  run-in-place case.
- **App region:** QSPI from `0x90040000`.

## 3. Profile `daisy-seed-stock-bl`

| | |
|---|---|
| Host | the stock Daisy bootloader |
| Output region | QSPI `0x90040000` up to the QSPI limit (section 6) |
| entry hook | none |
| bring-up hook | none: the bootloader has mapped QSPI |
| hand-off hook | none: the bootloader has written `boot_info` |
| failure hook | `DIAG_FAIL`, then `boot_info.status = INF_TIMEOUT` and reset (`SCB->AIRCR`): stay in the bootloader's DFU (section 7.3) |

Every reset passes through the bootloader's DFU window, so a broken stub
never bricks the board under this profile.

## 4. Profile `daisy-seed-no-bl`

| | |
|---|---|
| Host | none: the stub is at `0x08000000` |
| Output region | internal flash, `0x08000000`, 128 KB |
| entry hook | none (a reset-trick variant would use it; see the design doc, section 6) |
| bring-up hook | none |
| hand-off hook | the `boot_info` write (section 7.4) |
| failure hook | `DIAG_FAIL`, then halt with an LED code on PC7: reason N is N blinks, then a pause (ROM DFU is not used) |

**QSPI is not set up** in this profile. Any row whose `src`, or any XIP
content, lies in QSPI is therefore a pack-time error here.

A typical use: an app that is too large for internal flash as linked, packed
as one LZ4 or deflate row into AXI SRAM (libDaisy's `BOOT_SRAM` link,
unmodified), with everything else in internal flash.

**Hook details (both profiles).** The hooks touch backup SRAM, so they
first set `RCC_AHB4ENR` bit 28 (BKPRAMEN) and `PWR_CR1` bit 8 (DBP), and read
both back. The stub's diagnostic words (`DIAG_FAIL`, `DIAG_CYCLES`) are in
`README.md` and `daisy_seed_diag.h`. The `-timing` variants enable the DWT
cycle counter in the entry hook and leave it running at the hand-off (libDaisy
resets and enables it itself). The no-bl failure delay is a calibrated busy
loop, good to perhaps 30%, since the clocks are the reset ones.

**Hardware findings (2026-12-18) [measured].**
- **D2 SRAM is clocked off after reset**, and stores to it are lost without
  a fault. The bring-up hook (both profiles) sets `RCC_AHB2ENR` bits 29..31
  (SRAM1..3), as libDaisy's `SystemInit` does.
- **libDaisy's `BOOT_SRAM`/`BOOT_QSPI` startup skips `SystemInit`**
  (`#ifndef BOOT_APP`), trusting the bootloader to have run it. With no
  bootloader the FPU stays off and the app's first FPU instruction takes a
  NOCP UsageFault (in a static constructor, before `main`). The no-bl
  hand-off hook therefore also sets `SCB->CPACR` CP10/CP11 to full access.
- **The stock bootloader hands over with SysTick running, interrupts
  unmasked and peripheral IRQs enabled and pending.** The stub restores the
  launcher's PRIMASK, so an app must have handlers for these, or quiet them
  before anything else (libDaisy apps have the handlers). The self-test app
  quiets them in a catch-all handler.

**State the stock bootloader leaves (2026-12-20) [measured].** Bootloader
v6.4, pin reset. The image in QSPI was a two-instruction `b .` loop, so the
registers held what the bootloader left. They had been cleared by hand
first.
- `SCB->CPACR` 0x00F00000: the FPU has full access.
- `RCC_AHB2ENR` 0xE0000000: the D2 SRAM1..3 clocks are on.
- `RCC_AHB4ENR` 0x10000072 and `PWR_CR1` 0xF000C100: the backup SRAM clock
  is on and DBP is set. GPIOB, E, F and G are on too.
- `RCC_AHB3ENR` 0x4000: QSPI on.
- DEMCR and DWT_CTRL 0, the MPU off, CCR 0x00040200 (caches off).
- SysTick running with its interrupt (CTRL 0x00010007), NVIC line 92 enabled,
  VTOR 0x90040000, PRIMASK 0.

The stock-bl profile's `[handoff] launcher_leaves` is
`["fpu", "d2sram-clocks", "bkpsram-access"]` from this. So on stock-bl,
`ds_d2sram_clock` repeats what the bootloader did. It stays in the profile
because only v6.4 was measured, and it costs 28 B.

## 5. Later profiles **[open]**

These are deferred until needed and tested on hardware:
- **`daisy-seed-no-bl-qspi`** (working name). The stub runs from internal
  flash, and its bring-up hook initialises QSPI memory-mapped mode, so that
  payloads and XIP assets can live in QSPI with no bootloader.
- ~~An SDRAM destination~~ **Built 2026-12-19**: section 10. Whether
  libDaisy's own SDRAM init, run again on live hardware, is harmless is
  answered there by the `sdram-reinit` cases (register-level re-initialisation
  by an app): **harmless [measured 2026-12-19]**, section 10. libDaisy's
  code itself has not been tried.

## 6. QSPI usable limit **[decided]**

- **The tail.** The Daisy profiles declare QSPI usable only up to a limit
  short of the chip's end (`0x90800000`). The packer never places anything
  in the tail, and rejects an input whose XIP sections reach into it.
- **Why.** This keeps the image clear of the end-of-device behaviour behind
  STM32H750 erratum ES0392 2.7.5. Speculative and return fetches by code
  near the end of the device can wedge the bus.
- **The app's share.** Protection at run time (an MPU guard region) is the
  app's business: libDaisy's, for libDaisy apps. The stub executes near the
  region base and reads its payloads sequentially, well inside the image.
- **Size [open].** Set it from hardware measurements, not from memory. The
  measured exposure was code in the last 4 KiB.

## 7. Notes for libDaisy applications

These are not checked by the tool. Mixed XIP and RAM layouts make them
relevant.

1. **libDaisy initialises QSPI again when the vector table is not in QSPI**
   **[verified]**.
   - `DaisySeed::Init()` (`src/daisy_seed.cpp`) calls `qspi.Init()` unless
     `SCB->VTOR` is in QSPI.
   - After the stub hands off to a vector table in RAM, QSPI is therefore
     reconfigured during `DaisySeed::Init()`. While that runs, nothing may
     execute or read in place from QSPI, including `DaisySeed::Init()` itself
     and any interrupt handler.
   - The alternative is to keep the app's vector table in QSPI, so that the
     reinit is skipped.
2. **Writing to QSPI leaves memory-mapped mode.** Erases and programs
   (settings, banks) switch QSPI to indirect mode.
   - During that time no XIP code may run and no XIP asset may be read.
   - The write path, and every interrupt handler that may run during it,
     must live in RAM; or interrupts must be masked.
   - Failing this is a hard fault that appears only when saving.
   - After writing, invalidate the D-cache over the written range before
     reading it through the mapping, if the window is cacheable **[open:
     whether libDaisy's MPU configuration makes it so]**.
   - Declare any such range in the app config's `[reserve]`.
3. **Recovery path.** The `daisy-seed-stock-bl` failure hook is the
   equivalent of libDaisy's `ResetToBootloader(DAISY_INFINITE_TIMEOUT)`:
   write `boot_info.status = INF_TIMEOUT` and reset.
4. **libDaisy believes a bootloader exists whenever the app runs from RAM**
   **[verified in source; fix measured 2026-12-20]**.
   - **What libDaisy does.** `DaisySeed::Init()` reads
     `System::GetBootloaderVersion()`. That returns `NONE` only if
     `SCB->VTOR` is in internal flash. Otherwise it reads
     `boot_info.version` from backup SRAM (`.backup_sram`, `0x38800000`).
   - **With and without a bootloader.** Under the Daisy bootloader that word
     holds `v6_1`, written on every boot. With **no** bootloader nothing
     writes it, and after power-on it may well read `0`, which is
     `Version::LT_v6_0`.
   - **The effect.** With `LT_v6_0`, and VTOR not in internal flash,
     `DaisySeed::Init()` sets `syscfg.skip_clocks = true`. The app then keeps
     the reset clocks (64 MHz HSI), so audio and USB timing would be wrong. It
     also skips the LED, test-point and SDRAM init.
   - **Fix: the `daisy-seed-no-bl` hand-off hook** does what the bootloader's
     `startup_process()` does:
     - enables backup-SRAM access (`PWR->CR1 |= DBP`, BKPRAM clock on);
     - writes `boot_info.version = v6_1` (value `3`);
     - writes `boot_info.status = INVALID` (`0`).
   - **Reference values**, from libDaisy's `src/sys/system.h`:
     - layout: `{ u32 status; u32 data; u32 version; }`;
     - status: `INVALID 0`, `JUMP 0xDEADBEEF`, `SKIP_TIMEOUT 0x5AFEB007`,
       `INF_TIMEOUT 0xB0074EFA`;
     - version: `LT_v6_0 0`, `NONE 1`, `v6_0 2`, `v6_1 3`.
   - **Consequence.** In that profile, `ResetToBootloader(...)` just resets
     into the stub, which is harmless.
   - **Measured on a libDaisy app (2026-12-20).** A `BOOT_SRAM` libDaisy
     app (USB audio, about 146 KB) was packed unchanged under both
     profiles:
     - `daisy-seed-no-bl`, deflate: 99,401 B in internal flash;
     - `daisy-seed-stock-bl`, lz4: 112,137 B in QSPI behind the stock
       bootloader v6.4.

     The method:
     - Before each reset, `boot_info` was cleared to zeros over SWD, so
       every value read afterwards was written during that boot.
     - The core was halted once the app was running, and these were read.

     | | no-bl | stock-bl |
     |---|---|---|
     | `SystemCoreClock` | 480000000 | 480000000 |
     | `RCC_CFGR` | `0x1B` (PLL1) | `0x1B` (PLL1) |
     | `boot_info` (status, data, version) | `0, 0, 3`: from the stub | `0, 0x90040000, 3`: from the bootloader |
     | `SCB->VTOR` | `0x24000000` | `0x24000000` |
     | `CFSR` | 0 | 0 |

     The stock-bl stub leaves `boot_info` alone, as designed. Under both
     profiles the app enumerated on USB, and audio played through its audio
     device and its serial ports, tested by hand.

## 8. Open questions for this board

- ~~How long decompression takes at reset clocks~~ **Measured** (timing
  stubs, DWT cycles entry to hand-off, 64 MHz HSI, caches off; one LZ4 row of
  145,944 B decoded from 111,121 B into AXI SRAM):
  - from internal flash (no-bl): 6.09 M cycles, **95 ms**;
  - from QSPI (stock-bl): 62.9 M cycles, **983 ms**, about 10x slower.

  The self-test images (about 6 KB) take 11 ms (no-bl) and 110 to 117 ms
  (stock-bl).
- ~~Whether caches in the stub are worth their size~~ **Measured
  2026-12-18**: yes, by far.

  **Variants.** These are the experiment variants (`make experiments`;
  the components `ds_cache_enable` and `ds_probe`, section 9):
  - the entry hook turns the caches on;
  - the hand-off hook puts CCR back as the launcher left it. It cleans and
    invalidates the D-cache and invalidates the I-cache.

  **Real app** (the same LZ4 row as above), entry to hand-off:
  - stock-bl (QSPI):
    - caches off: 62.9 M cycles, 983 ms;
    - I-cache: 1.55 M cycles, 24.2 ms;
    - I+D: 0.894 M cycles, **14.0 ms** (70x faster).
  - no-bl (internal flash):
    - caches off: 6.09 M cycles, 95 ms;
    - I-cache: 1.56 M cycles, 24.3 ms;
    - I+D: 0.904 M cycles, **14.1 ms**.

  **Self-test images** with I+D: 2.8 to 3.1 ms on both hosts, against 11 ms
  and 110 to 117 ms before. All 8 self-test runs (ram/mixed, both hosts,
  I and I+D) pass. The real app enumerates USB after the I+D stub on
  stock-bl.

  **Deflate, same app [measured 2026-12-19]** (one deflate row, 96,669 B
  payload; linked stubs with `ds_timing`, and `ds_cache_enable` for I+D;
  LZ4 re-measured alongside in brackets):
  - no-bl: caches off 79.2 M cycles, 1,238 ms (LZ4 92 ms); I+D 19.0 M
    cycles, **297 ms** (LZ4 14.0 ms);
  - stock-bl: caches off 709 M cycles, 11,075 ms (LZ4 859 ms); I+D 19.0 M
    cycles, **297 ms** (LZ4 13.9 ms).

  That is `dec_deflate`, bit-at-a-time (design section 9). The table-driven
  `dec_deflate_tab`, now the default **[measured 2026-12-20]**:
  - no-bl: caches off 18.7 M cycles, 292 ms; I+D 5.78 M cycles, **90 ms**;
  - stock-bl: caches off 149 M cycles, 2,324 ms; I+D 5.75 M cycles,
    **90 ms**.

  With deflate rows the cache component is effectively required; on
  stock-bl without it the decode takes 2.3 s (11 s bit-at-a-time), which
  looks like a dead board.

  **Cost.** The I-cache adds 128 B to the stub, and I+D adds 268 B
  (timing stub 932 B, I+D 1200 B).

  **Why the gap was so large.** It was not mainly the data reads. The stub
  itself executes from where it is stored, so on stock-bl every instruction
  is an uncached fetch from QSPI. In internal flash each fetch costs 7 wait
  states (FLASH_ACR 0x37). With caches on, the two hosts take the same
  time, so the source medium stops mattering.

  **State the launcher leaves** (probe at stub entry, both hosts):
  - clocks: HSI 64 MHz, PLLs off, VOS reset value;
  - caches and the MPU off (CCR 0x00040200);
  - the stock bootloader leaves QSPI memory-mapped (CR 0x01400001, which
    is prescaler 1, so 32 MHz; CCR 0x1F18EDEB).

  So "raising the clock" would mean bringing up VOS and PLL1 in the stub.
  That might give another 5x or so. It is **[open]**, and is probably not
  worth it at 14 ms.

  Caches are the obvious first candidate for a component (design section
  13), on by default for Daisy.
- **Cache maintenance at the hand-off [measured 2026-12-18].** Every
  variant does this in the component `ds_cache_handoff`, whoever turned the
  caches on:
  1. clean and invalidate the D-cache if it is on;
  2. invalidate the I-cache;
  3. leave the launcher's enables.

  This added about 150 B to the default stubs (as one source file: stock-bl
  1008 B, no-bl 1124 B; as components, section 9: 1164 B and 1340 B).

  **It is the last hand-off hook** (sort key 99999). Before 2026-12-18 it ran
  first, so the `boot_info` and diagnostic words that the other hand-off hooks
  write to backup SRAM (cacheable under the default memory map) could stay
  dirty in a D-cache the launcher had left on. The failure path has the same
  need: `ds_fail_dfu` and `ds_fail_blink` call `ds_dcache_clean_all` after
  their writes and before the reset or the blink.

  **Test.** The component `ds_sim_launcher_caches` fakes a launcher that left
  both caches on. Before turning them on, it writes 0xDEADBEEF over the first
  128 KiB of AXI SRAM, so the previous run's bytes cannot hide a missing
  clean.

  **Results** (self-test, `make experiments`):
  - the simulated launcher, with no-bl, stock-bl, and stock-bl plus the
    cache component: all pass;
  - the negative control (`daisy-seed-no-bl-simlc-nomaint`: no
    `ds_cache_handoff`): the ram image **fails**, with no app result
    written. The loaded code was still in
    the D-cache when the app fetched it.

  The mixed image passed even uncleaned. Its code runs in place or from
  ITCM, which the L1 caches do not cover. Its AXI table is only read by the
  CPU, through the same D-cache that holds it. The standard hardware cases
  still pass with the cache maintenance in place.

  These are now regular `tests/target/run_target.py` cases, not only
  `make experiments` results: `simlc-ram-<profile>` and
  `simlc-mixed-<profile>` for both profiles, and for no-bl the negative
  control `nomaint-ram-no-bl` (which must not pass) and `nomaint-mixed-no-bl`
  (which passes). On no-bl, the runner also checks that `boot_info` reached
  backup SRAM (version 3, status 0 after being armed with the opposite),
  which shows that the hand-off clean got through. See
  `tests/target/README.md`.
- CRC-32 in software, or the H7's hardware CRC unit (the stub runs before
  any HAL init).
- The largest image the stock bootloader's DFU and SD paths accept in QSPI.
- The size of the QSPI tail (section 6).

## 9. Components

The stub is a list of separately compiled components (`components/*.c`, and
the generic ones in `../common/`), not one source with `#ifdef`s. Each is
compiled once into `build/stubs/daisy-seed/obj/` and archived as
`build/stubs/daisy-seed/daisy-seed.a` (checked by `daisypack check-library`
as it is built). The packer links a stub from that archive at pack time
(`pack --stub-library`), with the profile's `components`; each variant in
`variants.mk` is a component list that the Makefile links with `stub.ld`, the
reference the packer's linker is tested against. The metadata (keys, sort
keys, roles, the rule for multiply defined symbols) is documented in
`../common/daisypack_comp.h` and `../common/README.md`.

| Component | Phase, order | Provides (alternatives group) | Parameters |
|---|---|---|---|
| `ds_bkp` | none (helper `ds_bkp_enable`) | | |
| `ds_d2sram_clock` | bringup 500 | | |
| `ds_sdram_16mx32` | bringup 600 | | none (every value is a constant); linked only when a row loads into SDRAM (section 10) |
| `ds_cache_util` | none (helpers `ds_dcache_setway`, `ds_caches_on`) | | |
| `ds_cache_handoff` (`role=cache-maintenance`) | handoff 99999 | `ds_dcache_clean_all` (default) | |
| `ds_nomaint` (test only) | none | `ds_dcache_clean_all` | |
| `ds_ccr_now` | none | `ds_launcher_ccr` (default) | |
| `ds_cache_enable` | entry 200 | `ds_launcher_ccr` | `ds_cache_ic`, `ds_cache_dc` |
| `ds_boot_info` | handoff 500 | | |
| `ds_fpu_enable` | handoff 510 | | |
| `ds_timing` | entry 900, handoff 900 | | |
| `irq_quiesce` (generic, `../common/`; 64 B linked; in no variant, a linked stub gets it from `irq = "quiesce"`) | handoff 800 | | none |
| `ds_fail_dfu` | none | `daisypack_fail` (no default) | |
| `ds_fail_blink` | none | `daisypack_fail` (no default) | none (the LED, PC7, and the blink rate are constants) |
| `ds_probe` | entry 110 | | |
| `ds_sim_launcher_caches` | entry 100 | | |

Generic: `head`, `core`, `crc32`, `fill`, `dec_stored` (method 1), `dec_zero`
(method 4), `dec_lz4` (method 2), `irq_quiesce` (the `quiesce` interrupt
policy, above), and `dispatch` (the table walk; `ld`
builds only, the packer's linker generates its own).

Variants (component lists; the generic ones, `ds_bkp`, `ds_d2sram_clock` and
`ds_cache_util` are in all):

| Variant | Host and failure | Hand-off | Plus |
|---|---|---|---|
| `daisy-seed-stock-bl` | `ds_fail_dfu` | `ds_cache_handoff`, `ds_ccr_now` | |
| `daisy-seed-no-bl` | `ds_fail_blink`, `ds_boot_info`, `ds_fpu_enable` | as above | |
| `-timing` | | | `ds_timing` |
| `-probe` | | | `ds_timing`, `ds_probe` |
| `-ic`, `-icdc` | | `ds_cache_handoff`, `ds_cache_enable` (in place of `ds_ccr_now`) | `ds_timing`; `-ic` has `ds_cache_dc` = 0 |
| `-simlc` | | | `ds_timing`, `ds_sim_launcher_caches` |
| `daisy-seed-no-bl-simlc-nomaint` | as no-bl | `ds_nomaint` in place of `ds_cache_handoff` and `ds_ccr_now` | `ds_timing`, `ds_sim_launcher_caches` |
| `-sdram` (both hosts; experiments) | as the shipped variant | as above | `ds_sdram_16mx32`: what a linked stub gets when a row loads into SDRAM, as a prebuilt stub for the hardware cases |
| `-deflate`, `-deflate-bit` (both hosts; experiments) | as the shipped variant | as above | `dec_deflate_tab` (the table-driven method-3 decoder, the default), or `dec_deflate` (the smaller bit-at-a-time one, an `alt_decoder`: the packer links it only for `--stub-add dec_deflate`, never by itself) |

**Order of operations**, each phase a table in sort-key order:

- entry: `ds_sim_launcher_caches` (100), `ds_probe` (110), `ds_cache_enable`
  (200), `ds_timing` (900);
- bring-up: `ds_d2sram_clock` (500), `ds_sdram_16mx32` (600, only when linked);
- hand-off: `ds_boot_info` (500), `ds_fpu_enable` (510), `irq_quiesce` (800,
  only with `irq = "quiesce"`), `ds_timing` (900), `ds_cache_handoff` (99999). (`ds_fpu_enable` was 500 and came after
  `ds_boot_info` by name only; check-library refuses that, so it is 510: the
  same order, now stated.)

Compared with the single `hooks.c`, one thing changed: the cache maintenance
is last in the hand-off (section 8), not first. A consequence: the `ds_timing`
cycle count no longer includes the maintenance (a few hundred cycles; the
D-cache clean is a walk over the sets and ways, so it is longer if the D-cache
is on).

**Alternatives.** `ds_launcher_ccr` returns the CCR the launcher left: either
the current one (`ds_ccr_now`, the default) or the one `ds_cache_enable` saved
in backup SRAM before it turned caches on. `daisypack_fail` has two
definitions, by host, with no default. `ds_dcache_clean_all` is the failure
path's clean of a D-cache that may be on; the negative control swaps in a
no-op so that its failure path does not pull `ds_cache_handoff` back in.

**Size.** The shipped variants grew by 156 to 240 B over the single source
(as one file: 1008 to 1184 B; as components: 1164 to 1424 B), since each
component has its own literal pool and table entry, and the decoders, hooks
and failure path are reached through tables or by symbol. Moving the table
walks out of `core.c` into `dispatch.c` (so that the packer's linker can
replace them) added 36 B more to the `ld` builds (1200 to 1460 B).

The packer's linker wins it back by deciding offline what the `ld` build
decides at run time (measured 2026-12-19, `daisy-seed.a`, the variants'
component lists; bytes of loadable stub):

| Variant | one file | `ld` | linked, table mode | generated dispatch | + decoders used, LZ4+zero rows | + decoders used, stored+zero rows |
|---|---|---|---|---|---|---|
| `daisy-seed-stock-bl` | 1008 | 1200 | 1200 | 1072 | 1036 | 844 |
| `daisy-seed-no-bl` | 1124 | 1328 | 1328 | 1208 | 1172 | 980 |
| `daisy-seed-stock-bl-timing` | 1084 | 1284 | 1284 | 1160 | 1124 | 932 |
| `daisy-seed-no-bl-timing` | 1184 | 1412 | 1412 | 1288 | 1252 | 1060 |

(The last two columns also have the padding-aware layout, which saves 0 to
4 B.) With LZ4 rows the stub is still 28 to 68 B over the single source; with
stored rows it is 124 to 164 B under it. Two parts of that are measured:
duplicate literal-pool words across components (the RCC/PWR page base in up
to three pools, the DWT base in two: 4 to 12 B, and merging them would mean
rewriting code, not relinking, so the linker does not try), and, until
2026-12-19, the patchable parameters of `ds_fail_blink` (48 B: 12 B of
words, and 36 B more code to load them than to use constants). Those are
constants now: the Daisy Seed's user LED is fixed at PC7, so there is
nothing to decide after the build, and a board with another LED would have
its own fail component. The no-bl rows above are the figures after that
change (before it: `ld` 1376 and 1460, linked 1220 and 1300 with LZ4 rows,
1028 and 1108 with stored rows). The rest is what separate compilation
costs in general: calls and literal pools the compiler could share or
inline within one file.

The history, in bytes of loadable stub with LZ4 rows (the default), for the
four shipped compositions in the order of the table above:

| Stage | Sizes |
|---|---|
| one source with `#ifdef`s (before the split) | 1008, 1124, 1084, 1184 |
| components linked by `ld` (end of stage A) | 1164, 1340, 1248, 1424 |
| components linked by the packer (now) | 1036, 1172, 1124, 1252 |

## 10. SDRAM (`ds_sdram_16mx32`) **[built 2026-12-19]**

Rows can load into the 64 MB SDRAM at `0xC0000000` (size `0x4000000`). Both
profiles declare `[memory.sdram]` available with `requires = ["ds_sdram_16mx32"]`:
the packer links the component only when some row loads into that range, so
an app with no row there pays nothing (with a prebuilt `--stub` it can only
warn; the `-sdram` variants of `variants.mk` have the component).

**Why the name.** An SDRAM bring-up is board-specific: the pins are the
board's wiring, and the geometry, CAS latency, refresh and timings are the
chip's. The component is named for the class of chip it drives, a 16M x 32
SDR SDRAM (4 banks, 13 row and 9 column address bits, CAS 3, 8192 refreshes
in 64 ms, datasheet minimums within the counts below at 100 MHz), not one
part number, because more than one part fits:
- IS42SM32160E-6 (ISSI): fitted on the board tested **[hardware]**;
- AS4C16M32MSA-6 (Alliance): the part the vendor library names **[on paper:
  same geometry, CAS and refresh; its tRAS 48 ns and tRC 60 ns, as the vendor
  library quotes them, fit; the rest not checked]**.

A Daisy fitted with a chip outside that class needs a new component, and the
board's profile names it in `[memory.sdram] requires`. Splitting the FMC
controller sequence from the pin table and timings (parameters) is left
until a second H7 board with SDRAM appears: parameters cost bytes.

**What the launcher leaves [measured on the board].** After the stock
bootloader hands over, `RCC_AHB3ENR` is `0x4000` (QSPI only; the FMC clock,
bit 12, is off) and every FMC register reads 0. With no bootloader it is the
reset state. Either way the core runs on HSI 64 MHz with the prescalers at
reset (HCLK 64 MHz), the PLLs off, and the FMC kernel clock at its reset
source, HCLK. So SDCLK, at HCLK/2, is 32 MHz. **The component assumes this**;
it does not read the clock tree.

**Sequence** (our own register-level code, in the bring-up phase after the D2
clocks; every value is a compile-time constant):
1. `RCC_AHB3ENR` FMCEN (bit 12); `RCC_AHB4ENR` GPIOC..GPIOI (bits 2..8); read
   back.
2. FMC pins to AF12, push-pull, very high speed, no pull (the last two are the
   reset state), from a table of one 16-bit pin mask per port:
   C:0; D:0,1,8,9,10,14,15; E:0,1,7..15; F:0..5,11..15; G:0,1,2,4,5,8,15;
   H:2,3,5,8..15; I:0..7,9,10. The write enable is on PC0 on some board
   revisions and on PH5 on others (both are SDNWE); both are configured, as
   the vendor library does.
3. `FMC_BCR1` FMCEN (bit 31): on the H7 the whole FMC is off until it is set.
4. `FMC_SDCR1` = `0x19E9`: 9 column bits, 13 row bits, 32-bit bus, 4 banks,
   CAS 3, no write protection, SDCLK = HCLK/2, read burst on, no read pipe.
   `FMC_SDTR1` = `0x02227591`: the fields are cycles minus one; in cycles
   TMRD 2, TXSR 10, TRAS 6, TRC 8, TWR 3, TRP 3, TRCD 3.
5. Commands through `FMC_SDCMR` (bank 1), waiting for `FMC_SDSR` BUSY to clear
   before each: clock configuration enable; a counted delay (8192 iterations,
   over 100 us at 64 MHz even at one cycle an iteration); precharge all;
   auto-refresh x8; load mode register `0x232` (burst length 4, sequential,
   CAS 3, single-location write burst); then `FMC_SDRTR` COUNT = 230.

**Where the numbers come from.** The fitted part is an IS42SM32160E-6 (tRP =
tRCD = 18 ns, tWR 15 ns, tRAS 42 ns, tRC 60 ns). The timings are chosen to be
legal at 100 MHz SDCLK (10 ns), not only at 32 MHz, so that they stay legal
if an app raises the clock without initialising the SDRAM again; they also
satisfy RM0433's TWR >= TRAS - TRCD and TWR >= TRC - TRCD - TRP, and TWR is not
above TRCD (so no tRCD clamp). The refresh count is 64 ms / 8192 rows x
32 MHz = 250, less the 20 clocks RM0433 asks for: 230. If an app later raises
SDCLK without reprogramming it, refresh only becomes more frequent, which is
safe.

**Device memory.** With the MPU off, `0xC0000000` is Device memory in the
ARMv7-M default map: unaligned accesses fault, and it is not cached. The
stub's decoders use bytes or aligned words, so that is fine; a host test
(`test_sdram_access_is_device_safe`) watches for any unaligned halfword or
word access to SDRAM in the emulator. The self-test app is built with
`-mno-unaligned-access` for the sdram layouts and uses bytes (and aligned
words for its 1 MiB zero check). An app that turns the caches on must set up
the MPU for this range itself.

**Size.** `ds_sdram_16mx32` is 294 B, stack 32 B. A linked stub with LZ4, stored and
zero rows grows from 1068 to 1376 B (stock-bl) and from 1208 to 1512 B
(no-bl): the component plus its hook-table entry and literal pool. The
prebuilt `-sdram` variants are 1500 and 1628 B.

**Self-test.** The `sdram` layout has an LZ4 row at the first byte of SDRAM,
a stored row, an LZ4 row at an odd address with an odd size, a 1 MiB
zero-filled row, an LZ4 row ending on the last byte (`0xC3FFFFFF`), and one
row in DTCM (checks 19 to 24). The runner cannot poison SDRAM before the reset
(the FMC is off, and unrefreshed SDRAM can hold data for seconds), so the app
overwrites the first, last and (for rows of 4 KiB or more) middle word of each
SDRAM row with `0xDEADBEEF` after its checks pass, and the next run starts
from poison. The `sdram-reinit` layout then initialises the SDRAM again at
register level, as an app would, and checks again; a failure only in that
second pass is reported as 100 + the check number. Cases: `sdram-<host>` and
`sdram-reinit-<host>` (`tests/target/README.md`).

**Timing of the stock-bl cases.** The verdict takes 5 to 6 s after reset
with the stock bootloader (2 s of it the DFU window): the stub and the app run
from QSPI with the caches off, and the 1 MiB zero row is filled and checked
once each. (Bytewise, the check alone took several seconds more; the app
reads that row as aligned words.)

**Re-initialising live SDRAM [measured 2026-12-19].** An app that runs the
full initialisation again keeps what the stub loaded. The `sdram-reinit`
cases pass on both hosts, in every link mode (glue, table, prebuilt, and
through unpack): after the second initialisation (SDCR1 and SDTR1 rewritten,
clock configuration enable, delay, precharge all, auto-refresh, load mode
register, refresh rate) every SDRAM row still checks. This fits the
datasheet: none of those commands touches the array's contents, and the
precharge only closes open rows. Not tried: libDaisy's own code, which does
the same sequence through the HAL (its timings and refresh count differ,
which does not matter to the contents).
