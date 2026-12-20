"""Tests for the stub component split: the metadata every component object
carries (.daisypack.comp), and the hook tables an ld-linked stub comes out
with. The library-wide rules (declared alternatives, hook orders, params, ...)
are checked by `daisypack check-library`: see test_check_library.py.

They need the Daisy Seed stubs built (make -C src/stubs/daisy-seed, and
"make experiments" for the experiment variants); they skip without them.
"""

import struct

import pytest

import daisypack
from conftest import ROOT

BUILD = ROOT / "build" / "stubs" / "daisy-seed"
ARCHIVE = BUILD / "daisy-seed.a"


def need(path):
    if not path.exists():
        pytest.skip(f"{path.name} not built: run the docker builds "
                    f"(make -C src/stubs/daisy-seed)")


def library():
    need(ARCHIVE)
    return daisypack.load_library(ARCHIVE)


# ---------------------------------------------------------------------------
# Metadata

def test_every_member_has_parseable_metadata():
    lib = library()
    assert not lib.problems
    assert {"head", "core", "dispatch", "crc32", "fill", "dec_stored",
            "dec_zero", "dec_lz4", "dec_deflate", "ds_bkp", "ds_cache_handoff",
            "ds_fail_dfu",
            "ds_fail_blink", "ds_cache_enable", "ds_ccr_now"} <= set(lib.comps)
    for name, c in lib.comps.items():
        assert not c.problems, (name, c.problems)
        assert c.member == name + ".o", (c.member, name)
        for k in ("version", "stack", "work", "leaves", "desc"):
            assert k in c.meta, f"{name}: no {k}"
        assert int(c.meta["stack"]) % 4 == 0


def test_dec_deflate_metadata():
    lib = library()
    c = lib.comps["dec_deflate"]
    assert c.meta["work"] == "1024" and c.meta["stack"] == "168"
    assert c.meta["alt_decoder"] == "1"
    assert [d.method for d in c.decoders] == [3]
    # it is the bit-at-a-time alternative; dec_deflate_tab is the default
    assert "alt_decoder" not in lib.comps["dec_deflate_tab"].meta
    # the other decoders have no work area
    assert all(lib.comps[n].meta["work"] == "0"
               for n in ("dec_stored", "dec_lz4", "dec_zero"))


def test_dec_deflate_tab_metadata():
    lib = library()
    c = lib.comps["dec_deflate_tab"]
    assert c.meta["work"] == "2176" and "alt_decoder" not in c.meta
    assert [d.method for d in c.decoders] == [3]
    assert int(c.meta["stack"]) >= 168 and int(c.meta["stack"]) % 4 == 0


def test_roles():
    lib = library()
    roles = {n: c.role for n, c in lib.comps.items() if c.role}
    assert roles == {"ds_cache_handoff": "cache-maintenance",
                     "dispatch": "dispatch"}


def test_alternatives_groups():
    lib = library()

    def group(sym):
        return {n: sym in c.keys("default") for n, c in lib.comps.items()
                if sym in c.keys("provides")}
    assert group("daisypack_fail") == {"ds_fail_dfu": False,
                                       "ds_fail_blink": False}
    assert group("ds_launcher_ccr") == {"ds_ccr_now": True,
                                        "ds_cache_enable": False}
    assert group("ds_dcache_clean_all") == {"ds_cache_handoff": True,
                                            "ds_nomaint": False}


# ---------------------------------------------------------------------------
# The tables of an ld-linked stub

def tables(elf):
    """{table name: [function name, ...]} of a linked stub, from its image."""
    stub = daisypack.read_stub(elf)
    e = daisypack.read_elf(elf)
    byaddr = {}
    for s in e.symtab:
        if s.shndx and s.shndx < 0xFF00 and s.name and not s.name.startswith("$"):
            byaddr.setdefault(s.value & ~1, s.name)
    where = {n: v for n, v in e.symbols.items() if n.startswith("dp_")}
    out = {}
    for t, nxt in (("dp_entry_fns", "dp_bringup_fns"),
                   ("dp_bringup_fns", "dp_handoff_fns"),
                   ("dp_handoff_fns", "dp_decoders")):
        words = struct.unpack_from(f"<{(where[nxt] - where[t]) // 4}I",
                                   stub.image, where[t])
        assert words[-1] == 0 and all(words[:-1])
        assert all(w & 1 for w in words[:-1]), "Thumb bit on every hook"
        out[t] = [byaddr[w & ~1] for w in words[:-1]]
    words = struct.unpack_from(f"<{(stub.size - where['dp_decoders']) // 4}I",
                               stub.image, where["dp_decoders"])
    assert words[-1] == 0
    pairs = list(zip(words[0:-1:2], words[1:-1:2]))
    out["dp_decoders"] = [(m, byaddr[f & ~1]) for m, f in pairs]
    return out


def stub_elf(name):
    p = BUILD / name / f"{name}.elf"
    need(p)
    return p


def test_tables_of_the_no_bl_timing_stub():
    t = tables(stub_elf("daisy-seed-no-bl-timing"))
    assert t["dp_entry_fns"] == ["timing_start"]
    assert t["dp_bringup_fns"] == ["d2sram_clock"]
    # work at 500 and 510, timing at 900, cache maintenance last
    assert t["dp_handoff_fns"] == ["boot_info", "fpu_enable", "timing_capture",
                                   "caches_handoff"]
    assert t["dp_decoders"] == [(1, "decode_stored"), (2, "decode_lz4"),
                                (4, "decode_zero")]


@pytest.mark.parametrize("host", ["stock-bl", "no-bl"])
def test_decoder_table_of_the_deflate_variants(host):
    t = tables(stub_elf(f"daisy-seed-{host}-deflate"))
    assert t["dp_decoders"] == [(1, "decode_stored"), (2, "decode_lz4"),
                                (3, "decode_deflate"), (4, "decode_zero")]
    # the bit-at-a-time one has the same table
    t = tables(stub_elf(f"daisy-seed-{host}-deflate-bit"))
    assert t["dp_decoders"] == [(1, "decode_stored"), (2, "decode_lz4"),
                                (3, "decode_deflate"), (4, "decode_zero")]
    # and the shipped variants are untouched
    assert [m for m, _ in tables(stub_elf(f"daisy-seed-{host}"))["dp_decoders"]] \
        == [1, 2, 4]


def test_entry_tables_are_in_sort_key_order():
    t = tables(stub_elf("daisy-seed-stock-bl-timing"))
    assert t["dp_entry_fns"] == ["timing_start"]
    assert t["dp_handoff_fns"] == ["timing_capture", "caches_handoff"]


@pytest.mark.parametrize("name,entry", [
    ("daisy-seed-stock-bl-icdc-simlc",
     ["sim_launcher_caches", "cache_enable", "timing_start"]),
    ("daisy-seed-stock-bl-probe", ["probe_entry", "timing_start"]),
])
def test_experiment_entry_order(name, entry):
    t = tables(stub_elf(name))
    assert t["dp_entry_fns"] == entry


@pytest.mark.parametrize("name", [
    "daisy-seed-stock-bl", "daisy-seed-no-bl", "daisy-seed-stock-bl-timing",
    "daisy-seed-no-bl-timing", "daisy-seed-stock-bl-simlc",
    "daisy-seed-no-bl-simlc", "daisy-seed-stock-bl-icdc-simlc"])
def test_cache_maintenance_is_the_last_handoff_entry(name):
    assert tables(stub_elf(name))["dp_handoff_fns"][-1] == "caches_handoff"


def test_negative_control_has_no_cache_maintenance():
    t = tables(stub_elf("daisy-seed-no-bl-simlc-nomaint"))
    assert "caches_handoff" not in t["dp_handoff_fns"]
    assert t["dp_handoff_fns"][-1] == "timing_capture"
