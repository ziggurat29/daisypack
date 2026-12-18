# Writing a daisypack stub

Status: **outline**. To be filled in as `src/stubs/common/` takes shape.
The reasons behind the contract are in `self-loading-image.md` (sections
4.2, 5.2 and 6).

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

## 3. The hooks

- `entry`: the very first thing; may report "already loaded".
- `bring-up`: what loading needs that the launcher has not set up.
- `hand-off`: after loading, before the jump; it may not return.
- `failure`: the image is bad.

For each hook: when it runs, the chip state it can assume, and what it must
leave behind.

## 4. Rules for stub code

- No `.data` and no `.bss`. Scratch is declared, not allocated.
- Only `R_ARM_ABS32` may need rebasing. Anything else that refers outside
  the stub is refused.
- Interrupts are masked throughout, and nothing may rely on the app's
  vector table.
- Undo any speed-ups before hand-off, unless you use the reset trick.

## 5. The self-description: `.daisypack.info`

- The ABI version, the decoders included, the scratch range, and
  provenance.
- What belongs in the stub, and what belongs in the TOML: each fact lives
  in exactly one place.

## 6. The profile TOML

- `stub`, the memory map, the output region, the acceptance rules, and the
  default vectors symbol.
- `extends`.

## 7. Building and checking

- `make` in your stub directory.
- What the packer checks when it loads your stub.
- Testing on the host (the decoders), then on the target.

## 8. Publishing

- Stubs are built and verified by their authors. The daisypack repo builds
  only the Daisy Seed stubs.
