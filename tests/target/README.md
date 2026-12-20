# tests/target: Daisy Seed hardware tests

`run_target.py` packs the self-test app (`tests/apps/selftest`) with each
Daisy Seed stub variant (`src/stubs/daisy-seed`). It flashes the result
through an ST-LINK, resets the board, and reads back the diagnostic words
that the stub and the app leave in backup SRAM. The normal host test run
(`pytest tests/host`) does not collect it. Its pure parts are tested in
`tests/host/test_target_runner.py`.

It erases whatever is on the board: internal flash for `no-bl` cases, and
the bootloader plus QSPI for `stock-bl` cases.

## Needs

- An ST-LINK on the Daisy Seed's SWD pins.
- STM32CubeProgrammer. The default path is
  `C:/Program Files/STMicroelectronics/STM32Cube/STM32CubeProgrammer/bin/STM32_Programmer_CLI.exe`;
  override it with `CUBEPROG_CLI`. The QSPI external loader
  `IS25LP064A_DaisySeed3.stldr` must be in its `ExternalLoader/` directory.
- For `stock-bl` cases: the stock Daisy bootloader as Intel HEX, named by
  `DAISYPACK_BOOTLOADER_HEX`. If it is unset, those cases are skipped.
- For `--build`: Docker with the `ds3-arm` image.

## Use

```
python tests/target/run_target.py --list
python tests/target/run_target.py --dry-run          # print every command; no board
python tests/target/run_target.py --no-board         # pack, check, write .hex only
python tests/target/run_target.py --build            # build, then run all cases
python tests/target/run_target.py 'ram-*' badcrc-no-bl -v
python tests/target/run_target.py flash-packed OUT.elf --profile stock-bl --read-diag
```

The cases, for each profile (`no-bl` first, then `stock-bl`):

| Case | Self-test layout | Stub | Expected |
|---|---|---|---|
| `ram-<p>`, `mixed-<p>` | `ram`, `mixed` | the profile's stub | app passes; `DIAG_APP_IRQ` is shown. `ram-stock-bl` is the control for `quiesce-*`: it needs some bit 0..3 set (something left live reached the app), or it fails. Not bit 0 alone: the bootloader's SysTick tick is usually taken at the hand-off, and the app's handler stops SysTick before `Reset_Handler` looks, so the board shows `0x1A00000A` [measured 2026-12-20] |
| `quiesce-<p>` | `ram` (config `ram-quiesce-<p>.toml`: `[stub] irq = "quiesce"`) | the profile's stub plus `irq_quiesce`, linked (the prebuilt variants have none: skipped with `--linked prebuilt`) | app passes, and `DIAG_APP_IRQ` is exactly `0x1A000000` (nothing live, no early handler) |
| `ram-<p>-timing`, `mixed-<p>-timing` | `ram`, `mixed` | plus `ds_timing` | app passes; cycle count shown |
| `regions-<p>` | `regions` | the profile's stub | app passes |
| `sdram-<p>` | `sdram` | the profile's stub plus `ds_sdram_16mx32` (linked because a row loads into SDRAM; the prebuilt variant is `-sdram`) | app passes |
| `sdram-reinit-<p>` | `sdram-reinit` | as `sdram-<p>` | app passes; it initialised the SDRAM again and checked again |
| `deflate-<p>` | `deflate` | the profile's stub plus `dec_deflate_tab`, the table-driven default decoder (linked because the rows use method 3; the prebuilt variant is `-deflate`) | app passes |
| `deflate-bit-<p>` | `deflate` | as `deflate-<p>` with `dec_deflate`, the smaller bit-at-a-time decoder, in place of `dec_deflate_tab` (linked by `--stub-add dec_deflate`; the prebuilt variant is `-deflate-bit`) | app passes |
| `simlc-ram-<p>`, `simlc-mixed-<p>` | `ram`, `mixed` | plus `ds_timing`, `ds_sim_launcher_caches` | app passes |
| `nomaint-ram-no-bl` | `ram` | `ds_nomaint` in place of `ds_cache_handoff` and `ds_ccr_now`, plus the `simlc` components | app must NOT pass (negative control) |
| `nomaint-mixed-no-bl` | `mixed` | as above | app passes |
| `badcrc-<p>` | `ram` | the profile's stub; `table_crc` inverted | stub fails, app never runs |

The layouts are described in `tests/apps/selftest/selftest.c`:

- `ram`: everything in AXI SRAM. `.data` is copied by the app itself.
- `mixed`: code runs in place; one function row in ITCM, one table each in
  AXI SRAM and D2 SRAM, and a zero-filled section.
- `regions`: code runs in place, and ten more rows reach every RAM the stub
  can load: ITCM, the low part of DTCM, and D2 SRAM1, SRAM2 and SRAM3. A
  24 KiB LZ4 row ends on the last byte of ITCM (`0x0000FFFF`), and an LZ4 row
  ends on the last byte of D2 SRAM3 (`0x30047FFF`). Four rows are zero-filled
  (ITCM, DTCM, SRAM1, SRAM2). A stored row, an LZ4 row and a zero-filled
  row each start at an odd address and have an odd size. The app checks each
  row by CRC-32 (or all zero), and reports a different check number for
  each. `gen_tables.py` lists the rows.

- `sdram`: code runs in place, and rows load into the 64 MiB SDRAM at
  `0xC0000000`: an LZ4 row at its first byte, a stored row, an LZ4 row at an
  odd address with an odd size, a 1 MiB zero-filled row, and an LZ4 row ending
  on the last byte (`0xC3FFFFFF`); one more row is in DTCM. Checks 19 to 24.
  The SDRAM is Device memory (MPU off): the app uses only byte and aligned
  word accesses (`-mno-unaligned-access`).
- `sdram-reinit`: the same, and after the first pass the app initialises the
  SDRAM again, at register level, as an app would, and runs the SDRAM checks
  a second time. A failure only in that second pass is reported as check
  100 + n. This is the experiment for whether a re-initialisation keeps what
  the stub loaded.

- `deflate`: code runs in place, and five rows are packed as raw deflate
  (method 3), which makes the packer link `dec_deflate_tab` into the stub. In
  AXI SRAM: a 20000-byte row with matches, a row at an odd address with an odd
  size (3001 bytes), a 4096-byte random row (zlib writes it as stored blocks,
  as level 0 would), and a 50000-byte row, larger than the 32 KiB window. One
  more row, 5000 bytes, is in D2 SRAM1. Checks 25 to 29.

The runner never poisons SDRAM rows: the FMC is off before the reset (so the
debugger cannot reach the SDRAM), and unrefreshed SDRAM can keep its data for
seconds anyway. So the sdram apps poison their own rows: after their checks
pass, and before writing the verdict, each row's first, last and (4 KiB or
more) middle four bytes are overwritten with `0xDEADBEEF`; the next run
starts from that, and a stub that skips a row cannot pass on stale data. (A
host test, `test_sdram_cases_needs_match_the_packer`, ties the cases'
declared extra component, `needs`, to what the packer computes.) The `stock-bl`
sdram cases take 5 to 6 s to a verdict: the DFU window, then the stub and the
app running uncached from QSPI over a 1 MiB zero row.

The `simlc` cases run the experiment stubs of `variants.mk`, which fake a
launcher that left both caches on (`ds_sim_launcher_caches`; see
`src/stubs/daisy-seed/NOTES.md`, section 8). `nomaint-ram-no-bl` is the
negative control: with no hand-off cache maintenance, loaded code is still
in the D-cache when the app fetches it, so the app must not pass. If it
passes, the control proves nothing, and the case fails. `mixed` runs in place
or from ITCM, which the L1 caches do not cover, so `nomaint-mixed-no-bl`
passes.

Each stub case works with all three stub modes of `--linked`. `prebuilt`
uses the ld-built variant ELF (`make -C src/stubs/daisy-seed all
experiments`). In `glue` and `table` mode the packer links the profile's
components, with `--stub-add` and `--stub-remove` for the case, to the same
component set as the variant (checked by the host tests). `table` mode links
every decoder of the library, which would add `dec_deflate_tab` to every case; the
runner passes `--stub-remove dec_deflate_tab` for all but the `deflate` cases, so
that each case's stub matches its prebuilt variant.

Outputs go to `build/target/` (`<case>.elf`, `<case>.hex`). The exit status is
1 if any case fails, and 2 for a usage error.

`flash-packed` puts any packed image on the board with the same preparation.
If `DAISYPACK_BOOTLOADER_HEX` is unset for `stock-bl`, it assumes the
bootloader is already in place. With `--read-diag` it also resets and reads
the diagnostic words. Those are meaningful only for images whose stub or
app writes them.

## Per case

1. `daisypack pack` the self-test ELF with its config and
   `--stub build/stubs/daisy-seed/<variant>/<variant>.elf`. For `badcrc-*`,
   the header's `table_crc` is inverted, found the same way `info` finds it.
   Then `daisypack info`: it must pass, or for `badcrc-*` it must report
   `table_crc MISMATCH`.
2. Write `<case>.hex` straight from the packed ELF's PT_LOAD bytes. No
   objcopy is needed.
3. `no-bl`: write the hex to internal flash. `stock-bl`: make sure the stock
   bootloader is in internal flash, then write the hex to QSPI with the
   external loader. Both connect with `mode=UR reset=HWrst`.
4. Attach with `mode=HOTPLUG`, in one invocation:
   - Set `RCC_AHB4ENR.BKPRAMEN` and `PWR_CR1.DBP` by read-modify-write.
   - Poison (below).
   - Clear the diagnostic words.
   - Arm `boot_info` (below).
   - Reset (`-hardRst`; `--reset soft` uses `-rst`).
5. Wait 1 s (`no-bl`) or 4 s (`stock-bl`, which has a DFU window of about
   2 s). Then attach with HOTPLUG and read `boot_info` and the diagnostic
   words. If neither the app nor the stub has written a verdict yet, read
   again each second for up to 4 s more, and note how long it took. The
   `regions` app runs its checks in place from QSPI and needs about 4.5 s
   under `stock-bl` [measured]. With `--settle`, there is one read only.

### Poison

A copy of the same data left by the previous run, or RAM that is already
zero, could hide a stub that skipped a row. So before the reset, the runner
writes `0xDEADBEEF` over each RAM row of the packed image. It reads the rows
as `daisypack info` does, and takes every row except the in-place (XIP) ones,
which the stub only verifies. For each row it writes the aligned word that
holds the row's first byte, the one that holds its last byte, and the one
that holds the byte at row start + k * 1024 for every k that stays inside the
row (`POISON_STRIDE`). The app compares each row with its expected bytes, and
stale RAM from a previous identical run would pass; with this spacing, a stub
that skips any stretch of 1 KiB or more hits a poisoned word and fails. A row
at an odd address or with an odd size poisons the bytes next to it, too.

### Overrun guards

The same words catch a stub that writes past a row. For each RAM row (not
SDRAM) the four bytes before its start and the four after its end are guard
bytes; their words are poisoned with the rest. After the run, the same
invocation that reads the diagnostic words reads the guard words back (with
the D2 SRAM clocks on, if any is in D2), and each guard byte must still hold
its `0xDEADBEEF` byte (little-endian: offset 0 is `0xEF`, 1 `0xBE`, 2 `0xAD`,
3 `0xDE`). A changed byte fails a case that expects a pass, with a reason such
as `row 0x24001234+3001: byte 0x24001DED past its end overwritten (0x00)`; for
the `table_crc` and `no_pass` cases it is only a note.

A guard byte is left out when something legitimately owns it: any byte inside
a row (adjacent rows own each other's neighbours); any byte inside an
SHF_ALLOC section with a size in the app's ELF (the unpacked input; its
startup writes `.data`, `.bss` and the like); the top half of DTCM
(`0x20010000` to `0x2001FFFF`: stack and stub scratch); and any byte outside
ITCM, DTCM, AXI SRAM and D2 SRAM. On stock-bl, also what the stock
bootloader (v6.4) writes before it jumps (`STOCK_BL_RAM`, measured by
poisoning one word in 64 over that RAM: parts of the low DTCM, the top of AXI
SRAM and three small spans at the start of D2 SRAM). `flash-packed
--read-diag` has no app ELF, so only the rows (and the bootloader's RAM) are
owned there, and a changed guard byte is a note and never a failure.

Two board facts the poisoning depends on [measured 2026-12-20]. ITCM and AXI
SRAM hold a 32-bit write from the debugger in a buffer (their ECC works on
64-bit words) until the next write to the same RAM, and a reset drops it: so
the last word poisoned in each is written a second time. D2 SRAM writes stick,
and so does backup SRAM and DTCM.

The debugger can write D2 SRAM only while its bank clocks are on, so if any
row is in D2 SRAM the runner first sets `RCC_AHB2ENR` bits 29 to 31 (SRAM1EN,
SRAM2EN, SRAM3EN; address `0x580244DC`) by read-modify-write. `--dry-run`
shows all of it. If the packed image or the app ELF does not exist yet, the
dry run shows a placeholder in place of the poison and guard words.

### boot_info

The `no-bl` stub (`ds_boot_info`) writes libDaisy's `boot_info` at the
hand-off: `version` (`0x38800008`) is 3 (`DS_BOOT_VERSION_V6_1`) and `status`
(`0x38800000`) is 0 (`INVALID`). So for `no-bl` the runner arms `status` with
`0xFFFFFFFF` and `version` with 0, and a passing case must read back
`version` 3 and `status` 0. That proves the hand-off reached backup SRAM. It
matters most in the `simlc` cases, where the caches are on: a hand-off that
left those words dirty in the D-cache would show here.

For `stock-bl` the arming stays as before (`status` 0, `version` left alone).
The stock bootloader reads `boot_info.status`, and a strange value could
change its behaviour. The stub leaves `boot_info` alone in that profile, and
the runner does not check it.

## Verdict

| Word | Address | Pass case | `badcrc-*` | `nomaint-ram-no-bl` |
|---|---|---|---|---|
| `DIAG_FAIL` | `0x38800FF0` | `0` | `0xFA110005` (table CRC) | - |
| `DIAG_CYCLES` | `0x38800FF4` | printed (`-timing`, `simlc`, `nomaint` stubs) | - | - |
| `DIAG_APP_RESULT` | `0x38800FF8` | `0x600DF00D` | `0` (app never ran) | anything but `0x600DF00D` |
| `DIAG_APP_IRQ` | `0x38800FFC` | shown; `quiesce-*`: `0x1A000000`; `ram-stock-bl`: bit 0 set | - | - |

`DIAG_APP_IRQ` is `0x1A000000` plus what the app found at its first
instruction: bit 0 SysTick running, bit 1 an NVIC line enabled, bit 2 an NVIC
line pending, bit 3 an exception taken before its reset handler (the app's
`Quiet_Handler` sets it). Only `quiesce-*` and `ram-stock-bl` fail on it.
| `boot_info` | `0x38800000` | `no-bl`: `status` 0, `version` 3 | - | - |

`0xBAD00000 | n` in `DIAG_APP_RESULT` means that self-test check `n`
failed. Cycle counts are shown as cycles and as ms at 64 MHz. A case with
`ds_timing` that leaves no cycle count is only noted, not failed. Under
`stock-bl`, a failed stub writes `boot_info.status = INF_TIMEOUT`
(`0xB0074EFA`) and resets into the bootloader. The runner prints the status,
so a `badcrc` run should show it.

The negative control (`nomaint-ram-no-bl`) passes when the app does not pass:
the measured result is that no app result is written. If the app passes, the
case fails, because the control then proves nothing.
