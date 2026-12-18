# stubs/template: start a new board's stub here

A minimal generic Cortex-M stub. All its hooks are empty (the failure hook
spins), and it decodes methods 0 (in place), 1 (stored), 2 (LZ4) and 4
(zero-fill). It is also the stub the host tests run in an emulator.

## Build

Needs `arm-none-eabi-gcc` and GNU make. From the repo root:

    make -C src/stubs/template

or, with the toolchain in a Docker image (here named `ds3-arm`), from Git
Bash:

    MSYS_NO_PATHCONV=1 docker run --rm -v "$(pwd -W)":/w -w /w ds3-arm make -C src/stubs/template

Outputs go in `build/stubs/template/`:

- `template.elf`: the stub, linked at 0 with `--emit-relocs`. This is what
  the packer reads.
- `template-ref.elf`: the same objects linked by `ld` at a chosen base and
  with chosen scratch addresses (`--defsym DAISYPACK_BASE=0x90041234`,
  `daisypack_stack_top=0x20020000`, `daisypack_work=0x2001F700`). The tests
  compare the packer's rebase of `template.elf` against it, byte for byte.
- `*.map`, `*.su`: link map and stack-usage files.

Then run `python -m pytest tests/host`; the stub tests skip if the build is
absent.

## What the linker emits for the scratch symbols

With `-q`, `ld` keeps the relocations in `.rel.text`. The two scratch
literals (`daisypack_stack_top`, `daisypack_work`) stay `R_ARM_ABS32`
relocations whose symbol index resolves to a symtab entry of that name with
`st_shndx == SHN_ABS` (0xFFF1). So the packer tells them apart by symbol
name; no special section is needed.

## Use for a new board

Copy this directory to `src/stubs/<board>/`. Fill in `hooks.c` and `info.c`
(raise `stack` if your hooks use any), add the profile TOMLs, and run
`make`.

It depends only on `../common/` and `libs/`. See `docs/stub-authoring.md`.
