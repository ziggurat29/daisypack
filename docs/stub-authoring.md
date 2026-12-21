# Writing a daisypack stub

Status: **partial outline**. The component SDK is documented in
`src/stubs/common/README.md`, which is the reference for components, hooks,
sort keys, metadata, parameters and `check-library`. This file is the map:
what to write, and where each part is described. The reasons behind the
contract are in `self-loading-image.md` (sections 4.2, 5.2, 6 and 13).

## 1. When you need one

- A stub and its TOML make up a *profile*: one board, under one host (a
  particular bootloader, or none).
- You need a new stub when your board, or the way it is started, differs
  from every existing profile.
- If only the memory map or the region differs, write a TOML that
  `extends` an existing profile instead.

## 2. Start from the template

- Copy `src/stubs/template/` to `src/stubs/<board>/`.
- It depends only on `src/stubs/common/` and `libs/`.
- A real board builds its components once into an archive (a component
  library) rather than into one stub; `src/stubs/daisy-seed/` is the example,
  and its `Makefile` and `variants.mk` show how.

## 3. The hooks

A stub is a set of *components*. A component registers hooks by phase, ordered
by a five-digit key (`src/stubs/common/README.md`):

- `entry`: the very first thing; returns nonzero to report "already loaded".
- `bring-up`: what loading needs that the launcher has not set up.
- `hand-off`: after loading, before the jump. The cache maintenance is the
  last one (order 99999).
- failure: not a hook table but one function, `daisypack_fail(reason)`, which
  exactly one component defines and which never returns.

For each hook: when it runs, the chip state it can assume, and what it must
leave behind (the `leaves` and `state` metadata, which the packer reports and
checks against the app's `needs`).

## 4. Rules for stub code

- No `.data` and no `.bss`. Scratch is declared, not allocated.
- The stub is linked at address 0 and rebased by the packer. `R_ARM_ABS32`
  is the one relocation it rewrites, and PC-relative ones that stay inside
  the stub are fine. Anything else that refers outside the stub is refused.
- Interrupts are masked throughout, and nothing may rely on the app's
  vector table.
- Undo any speed-ups before hand-off, unless you use the reset trick
  (design section 6).

## 5. The self-description

- A stub linked by the packer gets its record written for it (`.daisypack.info`
  and the component record `.daisypack.stub`, which `daisypack info` prints).
  An `ld`-built stub carries one `struct daisypack_info` in `.daisypack.info`.
- It holds the ABI version, the decoders included, the stack and decoder
  work area, and the id.
- What belongs in the stub, and what belongs in the TOML: each fact lives
  in exactly one place.

## 6. The profile TOML

- `stub_library` (a library built from your components) and `components`,
  the memory map (`[memory.NAME]`), `[region]`, `[scratch]`, `[host]`
  acceptance rules, `[handoff]`, `[defaults]` and the default `vectors`
  symbol. `src/stubs/daisy-seed/profiles/` has commented examples.
- `extends`.
- A profile in a bundle may not name a prebuilt `stub`.

## 7. Building and checking

- `make` in your stub directory.
- `daisypack check-library LIB.a` checks the library as it is built.
- The packer checks the stub when it loads it (the rules above).
- Test on the host (the decoders, and the stub in the emulator in
  `tests/host/`), then on the target (`tests/target/`).

## 8. Publishing

- Stubs are built and verified by their authors. The daisypack repo builds
  only the Daisy Seed stubs.
- To vend a platform, make a bundle with `daisypack bundle` (user guide,
  section 5a).
