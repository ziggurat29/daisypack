# daisypack

This is an optional tool to create 'self-loading' executable images.  It was
motivated by the Daisy Seed 3, but ostensibly can be used with other ARM
firmware images.  The gist is that an image can be created with a self-loading
stub that copies sections to destinations, e.g. RAM, with optional compression.
Not every section needs to be processed this way, so some parts may remain in
place as XIP or constants, where other parts are decompressed to RAM for
faster execution or whatever is the motivation.

(The name is interim: the tool is meant to be board-agnostic, with the Daisy
Seed as its first target profile. Its scope is Cortex-M, ARMv7-M and later;
see section 1 and 13.13 of the design.)


## Status

Working on the Daisy Seed: `pack`, `info`, `unpack`, `check-library` and
`bundle`; stored, LZ4 and deflate; stubs for the stock Daisy bootloader and
for no bootloader, verified on hardware (`tests/target/`). The stub is linked
at pack time from a component library (a bundle, `pack --stub-library`, or the
profile's `stub_library`); `pack --stub` still takes a prebuilt one. The
design is
[docs/self-loading-image.md](docs/self-loading-image.md).

## Documents

- [docs/user-guide.md](docs/user-guide.md): using the tool.
- [docs/stub-authoring.md](docs/stub-authoring.md): writing a stub for a new
  board.
- [docs/format.md](docs/format.md): the packed image's header and table.
- [docs/self-loading-image.md](docs/self-loading-image.md): the design, and
  why it is that way.

## What is vended

The vended form is not this repo. It is the tool, `daisypack.py` (one file,
stdlib only), plus one `*.dpb` file per platform, a platform bundle. A bundle
holds the stub component objects, the profiles and a manifest (design 13.8;
user guide section 5a). `daisypack bundle` makes one from the component
library the build produces, with `--default-profile NAME` naming the profile
used when none is given. Drop the `.dpb` next to `daisypack.py` and run
`python daisypack.py app.elf` to get `app.packed.elf`; `pack --bundle` and
`$DAISYPACK_BUNDLES` name a bundle explicitly. Bundles are built into `dist/`
and attached to GitHub releases.

## Clone

## Build

## Flash and debug

The output is an ELF. Debug it as it is, or convert it with
`arm-none-eabi-objcopy -O binary` or `-O ihex` to flash it. See user guide
section 6.

## Layout

```
src/tool/            daisypack.py
src/stubs/common/    stub SDK shared by every board
src/stubs/template/  starting point for a new board's stub
src/stubs/<board>/   one board's hooks and profiles (daisy-seed/)
libs/                third-party submodules
tests/host/          host-side tests
tests/apps/          target test apps
docs/                see above
tools/               dev helpers
```

