# daisypack

This is an optional tool to create 'self-loading' executable images.  It was
motivated by the Daisy Seed 3, but ostensibly can be used with other ARM
firmware images.  The gist is that an image can be created with a self-loading
stub that copies sections to destinations, e.g. RAM, with optional compression.
Not every section needs to be processed this way, so some parts may remain in
place as XIP or constants, where other parts are decompressed to RAM for
faster execution or whatever is the motivation.

(The name is interim: the tool is meant to be board-agnostic, with the Daisy
Seed as its first target profile.)


## Status

Working on the Daisy Seed: `pack` and `info`, LZ4, and stubs for the stock
Daisy bootloader and for no bootloader, verified on hardware
(`tests/target/`). The stub is linked at pack time from a component library
(`pack --stub-library`, or the profile's `stub_library`); `pack --stub` still
takes a prebuilt one. The design is
[docs/self-loading-image.md](docs/self-loading-image.md).

## Documents

- [docs/user-guide.md](docs/user-guide.md): using the tool.
- [docs/stub-authoring.md](docs/stub-authoring.md): writing a stub for a new
  board.
- [docs/format.md](docs/format.md): the packed image's header and table.
- [docs/self-loading-image.md](docs/self-loading-image.md): the design, and
  why it is that way.

## What is vended

The vended form is not this repo. It is a bundle: `daisypack.py` (one file,
stdlib only), plus a TOML per profile and one stub component library per
platform. It is built
into `dist/` and attached to GitHub releases.

## Clone

## Build

## Flash and debug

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

