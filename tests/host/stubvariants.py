"""The Daisy Seed stub variants, read from src/stubs/daisy-seed/variants.mk:
the one list both ld (through the Makefile) and the packer's linker (through
these tests) build from. Only the subset of make syntax variants.mk
promises to use is understood (NAME := words, $(NAME) references,
comments); anything else is an error, so the file cannot drift into syntax
this reader would misread."""

import re

from conftest import ROOT

VARIANTS_MK = ROOT / "src" / "stubs" / "daisy-seed" / "variants.mk"
BUILD = ROOT / "build" / "stubs" / "daisy-seed"
ARCHIVE = BUILD / "daisy-seed.a"

_LINE = re.compile(r"^([A-Za-z0-9_.-]+)\s*:=\s*(.*)$")
_REF = re.compile(r"\$\(([A-Za-z0-9_.-]+)\)")


def read_vars(path=VARIANTS_MK):
    out = {}
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = _LINE.match(line)
        if not m:
            raise ValueError(f"{path.name}:{n}: not NAME := words: {raw!r}")

        def sub(r):
            if r.group(1) not in out:
                raise ValueError(f"{path.name}:{n}: $({r.group(1)}) used "
                                 f"before it is set")
            return out[r.group(1)]
        val = _REF.sub(sub, m.group(2))
        if "$" in val:
            raise ValueError(f"{path.name}:{n}: make syntax this reader does "
                             f"not understand: {raw!r}")
        out[m.group(1)] = " ".join(val.split())
    return out


def variants():
    """[(name, [components], {param: value})], shipped first."""
    v = read_vars()
    out = []
    for name in v["VARIANTS"].split() + v["EXPERIMENTS"].split():
        params = {}
        for kv in v.get(f"PARAMS_{name}", "").split():
            k, _eq, val = kv.partition("=")
            params[k] = int(val, 0)
        out.append((name, v[f"COMPS_{name}"].split(), params))
    return out


def shipped():
    return read_vars()["VARIANTS"].split()


def stub_elf(name):
    return BUILD / name / f"{name}.elf"
