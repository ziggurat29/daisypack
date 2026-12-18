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
  (`0x30000000`), D3 SRAM (`0x38000000`). SDRAM later (section 5).
- **Non-volatile:**
  - internal flash at `0x08000000`, 128 KB;
  - QSPI at `0x90000000`, 8 MB, but usable only up to the QSPI limit
    (section 6).
- **Do not load into D3 SRAM at `0x38000000`.** It is kept free as the
  debugger's flash-loader scratch (`debug/openocd.cfg`).
- **Backup SRAM** (`0x38800000`) holds libDaisy's `boot_info` (section 7).

## 2. Stock Daisy bootloader **[verified]**

From the DaisyBootloader source, `shared/bootloader.cpp` (`startup_process`,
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

## 5. Later profiles **[open]**

These are deferred until needed and tested on hardware:
- **`daisy-seed-no-bl-qspi`** (working name). The stub runs from internal
  flash, and its bring-up hook initialises QSPI memory-mapped mode, so that
  payloads and XIP assets can live in QSPI with no bootloader.
- **An SDRAM destination.** The bring-up hook starts the FMC and SDRAM.
  libDaisy's own SDRAM init then runs again on live hardware **[open: check
  that this is harmless]**.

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
   **[verified in source; effect not measured]**.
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
  `DS_ICACHE`, `DS_DCACHE`, `DS_PROBE` in `hooks.c`):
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
  variant now does this in `caches_handoff`, whoever turned the caches on:
  1. clean and invalidate the D-cache if it is on;
  2. invalidate the I-cache;
  3. leave the launcher's enables.

  This adds about 150 B to the default stubs (stock-bl 1008 B, no-bl
  1124 B).

  **Test.** `DS_SIM_LAUNCHER_CACHES` fakes a launcher that left both caches
  on. Before turning them on, it writes 0xDEADBEEF over the first 128 KiB
  of AXI SRAM, so the previous run's bytes cannot hide a missing clean.

  **Results** (self-test, `make experiments`):
  - the simulated launcher, with no-bl, stock-bl, and stock-bl plus the
    cache component: all pass;
  - the negative control (`DS_TEST_SKIP_HANDOFF_MAINT`): the ram image
    **fails**, with no app result written. The loaded code was still in
    the D-cache when the app fetched it.

  The mixed image passed even uncleaned. Its code runs in place or from
  ITCM, which the L1 caches do not cover. Its AXI table is only read by the
  CPU, through the same D-cache that holds it. The 10 standard hardware cases still
  pass.
- CRC-32 in software, or the H7's hardware CRC unit (the stub runs before
  any HAL init).
- The largest image the stock bootloader's DFU and SD paths accept in QSPI.
- The size of the QSPI tail (section 6).
