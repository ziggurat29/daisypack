# stubs/template: start a new board's stub here

This will be a minimal generic Cortex-M stub. All its hooks are empty, and
it has one example profile TOML.

To use it, copy this directory to `src/stubs/<board>/`. Then fill in
`hooks.c` and the profile TOMLs, and run `make`.

It depends only on `../common/` and `libs/`. See `docs/stub-authoring.md`.
