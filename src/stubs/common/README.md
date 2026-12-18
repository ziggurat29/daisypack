# stubs/common: the stub SDK

This directory is shared by every board's stub. To come:

- the core loop (design section 6);
- `sli.h`, the header and row layout. It must match the tool's ABI version;
- the hook interface: `entry`, `bring-up`, `hand-off`, `failure`;
- the LZ4 block decoder (hand-written);
- `.daisypack.info`, the self-description layout;
- a linker-script template: linked at 0, one segment, `--emit-relocs`;
- a make fragment that a board's Makefile includes.

Nothing here may refer to a particular board. See `docs/stub-authoring.md`.
