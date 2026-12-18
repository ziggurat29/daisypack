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

Cases are named `<layout>-<profile>[-timing]` and `badcrc-<profile>`. They
run with the `no-bl` cases first. The stock bootloader is then written once,
before the first `stock-bl` case. Outputs go to `build/target/`
(`<case>.elf`, `<case>.hex`). The exit status is 1 if any case fails, and 2
for a usage error.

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
4. Attach with `mode=HOTPLUG`. Set `RCC_AHB4ENR.BKPRAMEN` and `PWR_CR1.DBP`
   by read-modify-write. Clear the diagnostic words and `boot_info.status`,
   then reset (`-hardRst`; `--reset soft` uses `-rst`).
5. Wait 1 s (`no-bl`) or 4 s (`stock-bl`, which has a DFU window of about
   2 s). Then attach with HOTPLUG and read `boot_info` and the diagnostic
   words.

## Verdict

| Word | Address | Pass case | `badcrc-*` |
|---|---|---|---|
| `DIAG_FAIL` | `0x38800FF0` | `0` | `0xFA110005` (table CRC) |
| `DIAG_CYCLES` | `0x38800FF4` | printed (`-timing` stubs) | - |
| `DIAG_APP_RESULT` | `0x38800FF8` | `0x600DF00D` | `0` (app never ran) |

`0xBAD00000 | n` in `DIAG_APP_RESULT` means that self-test check `n`
failed. Cycle counts are shown as cycles and as ms at 64 MHz. A `-timing`
case that leaves no cycle count is only noted, not failed. Under `stock-bl`,
a failed stub writes `boot_info.status = INF_TIMEOUT` (`0xB0074EFA`) and
resets into the bootloader. The runner prints the status, so a `badcrc` run
should show it.
