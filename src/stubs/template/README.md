# stubs/template: start a new board's stub here

A minimal generic Cortex-M stub. It has no hooks (its one component,
`fail.c`, defines `daisypack_fail`, which spins), and it decodes methods 0 (in place), 1 (stored), 2 (LZ4) and 4
(zero-fill). It is also the stub the host tests run in an emulator.

## Build

Needs `arm-none-eabi-gcc` and GNU make. From the repo root:

    make -C src/stubs/template

or, with the toolchain in a Docker image (here named `ds3-arm`), from Git
Bash:

    MSYS_NO_PATHCONV=1 docker run --rm -v "$(pwd -W)":/w -w /w ds3-arm make -C src/stubs/template

Outputs go in `build/stubs/template/`:

- `template.elf`: the stub, linked at 0 with `--emit-relocs`. This is the
  prebuilt-stub form, which the packer reads with `pack --stub
  build/stubs/template/template.elf` (the override; the Daisy Seed profiles
  link their stub from a component library instead, see
  `../daisy-seed/README.md`). The host tests run it in an emulator.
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

Copy this directory to `src/stubs/<board>/`. Fill in `fail.c`, add components
for your hooks, and edit `info.c` (raise `stack` if your components use any),
add the profile TOMLs, and run `make`. To have the packer link the stub at pack
time, as the Daisy Seed does, build the components into an archive and name it
in the profile with `stub_library` (see `../daisy-seed/Makefile`, and run
`daisypack check-library` on the archive); otherwise users pass the `ld`-built
stub with `--stub`.

It depends only on `../common/` and `libs/`. See `docs/stub-authoring.md`.
