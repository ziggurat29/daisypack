"""Tests for the stub linker (design section 13): the ar reader, every
relocation type against ld, selection and its errors, parameters, the cache
maintenance safety flag, equivalence with ld for every Daisy Seed variant,
the generated dispatch, decoder pruning, the info and the output's record,
and linked stubs running in the emulator.

The ld comparisons need the docker builds (make -C src/stubs/daisy-seed all
experiments; make -C tests/stublink; make -C tests/apps/selftest); they skip
without them. The selection and check tests use synthetic objects
(objbuild.py) and need nothing.
"""

import dataclasses
import re
import struct
import subprocess
import sys

import pytest

import daisypack as dp
import stubvariants as sv
from conftest import PROFILE_DIR, ROOT, SCRIPT
from objbuild import archive, basic_library, component

FIX = ROOT / "build" / "tests" / "stublink"
FIX_LIB = FIX / "fixture.a"
FIX_COMPS = ("head core crc32 fill dec_stored dec_zero dec_lz4 dispatch "
             "template_fail reloc_probe").split()
REF_BASE, REF_STACK, REF_WORK = 0x90041234, 0x20020000, 0x2001F700
TABLE = dp.LinkOptions(glue=False, prune=False, pack=False)
SHIPPED = sv.shipped() if sv.VARIANTS_MK.exists() else []


def need(*paths):
    for p in paths:
        if not p.exists():
            pytest.skip(f"{p.name} not built: run the docker builds "
                        f"(make -C src/stubs/daisy-seed all experiments; "
                        f"make -C tests/stublink)")


def load_bytes(path):
    """(vaddr, bytes) of an ELF's single PT_LOAD."""
    e = dp.read_elf(path)
    seg = next(s for s in e.segments if s.type == dp.PT_LOAD and s.memsz)
    return seg.vaddr, e.data[seg.offset:seg.offset + seg.filesz]


def lib_of(tmp_path, members):
    p = tmp_path / "lib.a"
    p.write_bytes(archive(members))
    return dp.load_library(p)


def daisy_lib():
    need(sv.ARCHIVE)
    return dp.load_library(sv.ARCHIVE)


def variant_lib(comps):
    """The library as `ld` sees one variant's list: a decoder-only component
    the list does not name (dec_deflate_tab, in the shipped variants) is not
    there. Without this, linking with every decoder (prune off) would pull it
    in, as it should, but then not be what ld links for the list."""
    lib = daisy_lib()
    keep = {n: c for n, c in lib.comps.items()
            if n in comps or not (c.decoders and not c.hooks)}
    definers = {}
    for c in keep.values():
        for s in c.defs:
            definers.setdefault(s, []).append(c.name)
    return dataclasses.replace(lib, comps=keep, definers=definers)


# ---------------------------------------------------------------------------
# ar reader

def test_ar_reader_long_names_and_padding():
    members = [("a.o", b"x"), ("a_rather_long_member_name.o", b"yz"),
               ("b.o", b"123"), ("another_long_member_name.o", b"")]
    got = dp.parse_archive(archive(members), "t")
    assert got == members


def test_ar_reader_without_symbol_index():
    members = [("one.o", b"abc"), ("two.o", b"defg")]
    assert dp.parse_archive(archive(members, symtab=False), "t") == members


def test_ar_reader_errors():
    with pytest.raises(dp.DaisypackError, match="not an ar archive"):
        dp.parse_archive(b"<arch>\n", "t")
    good = archive([("a.o", b"abcd")])
    with pytest.raises(dp.DaisypackError, match="truncated"):
        dp.parse_archive(good[:-2], "t")
    with pytest.raises(dp.DaisypackError, match="bad member header"):
        dp.parse_archive(good[:8] + b"x" * 60, "t")


def test_ar_reader_reads_the_real_archive():
    need(sv.ARCHIVE)
    names = [n for n, _ in dp.read_archive(sv.ARCHIVE)]
    assert "core.o" in names and "ds_sim_launcher_caches.o" in names


# ---------------------------------------------------------------------------
# Relocation fields

@pytest.mark.parametrize("t,values", [
    (dp.R_ARM_THM_CALL, [-(1 << 24), -4, 0, 2, 0x123456, (1 << 24) - 2]),
    (dp.R_ARM_THM_JUMP24, [-(1 << 24), -6, 0, 0xABCDE, (1 << 24) - 2]),
    (dp.R_ARM_THM_JUMP19, [-(1 << 20), -2, 0, 0x7FFFE, (1 << 20) - 2]),
    (dp.R_ARM_THM_JUMP11, [-2048, -2, 0, 2046]),
    (dp.R_ARM_THM_JUMP8, [-256, -2, 0, 254]),
    (dp.R_ARM_ABS32, [0, 1, -1, 0x7FFFFFFF]),
    (dp.R_ARM_REL32, [0, -8, 0x1234]),
])
def test_branch_fields_round_trip(t, values):
    # instruction templates: the opcode bits must survive the field write
    tmpl = {dp.R_ARM_THM_CALL: (0xF000, 0xD000), dp.R_ARM_THM_JUMP24: (0xF000, 0x9000),
            dp.R_ARM_THM_JUMP19: (0xF000 | 1 << 6, 0x8000),
            dp.R_ARM_THM_JUMP11: (0xE000, 0xBF00), dp.R_ARM_THM_JUMP8: (0xD100, 0xBF00),
            dp.R_ARM_ABS32: (0, 0), dp.R_ARM_REL32: (0, 0)}[t]
    for v in values:
        buf = bytearray(struct.pack("<HH", *tmpl))
        dp._rel_put(buf, 0, t, v)
        assert dp._rel_get(buf, 0, t) == v, (t, v)
        hw1, hw2 = struct.unpack("<HH", buf)
        if t in (dp.R_ARM_THM_CALL, dp.R_ARM_THM_JUMP24, dp.R_ARM_THM_JUMP19):
            assert hw1 >> 11 == 0x1E and hw2 & 0xD000 == tmpl[1] & 0xD000
        if t == dp.R_ARM_THM_JUMP19:
            assert hw1 >> 6 & 0xF == 1          # the condition (ne) kept
        if t == dp.R_ARM_THM_JUMP11:
            assert hw1 >> 11 == 0x1C
        if t == dp.R_ARM_THM_JUMP8:
            assert hw1 >> 8 == 0xD1


@pytest.mark.parametrize("t", [dp.R_ARM_THM_MOVW_ABS_NC, dp.R_ARM_THM_MOVT_ABS])
def test_movw_movt_fields(t):
    for x in (0, 0x12345678, 0xFFFFFFFF, 0x0000FFFF, 0x90041235):
        buf = bytearray(struct.pack("<HH", 0xF240 if t == dp.R_ARM_THM_MOVW_ABS_NC
                                    else 0xF2C0, 0x0300))   # movw/movt r3
        dp._rel_put(buf, 0, t, x)
        half = x & 0xFFFF if t == dp.R_ARM_THM_MOVW_ABS_NC else x >> 16
        got = dp._rel_get(buf, 0, t) & 0xFFFF
        assert got == half
        hw1, hw2 = struct.unpack("<HH", buf)
        assert hw1 & 0xFBF0 == (0xF240 if t == dp.R_ARM_THM_MOVW_ABS_NC else 0xF2C0)
        assert hw2 >> 8 & 0xF == 3               # Rd kept


# ---------------------------------------------------------------------------
# Every relocation type, against ld (tests/stublink/reloc_probe.S)

def test_reloc_probe_uses_every_supported_type():
    need(FIX_LIB)
    lib = dp.load_library(FIX_LIB)
    used = {t for lst in lib.comps["reloc_probe"].relocs.values()
            for _o, t, _s in lst}
    assert set(dp.LINK_RELOCS) <= used, set(dp.LINK_RELOCS) - used


def test_fixture_link_matches_ld_at_0():
    need(FIX_LIB, FIX / "fixture.elf")
    st = dp.link_stub(dp.load_library(FIX_LIB), dp.StubRequest(FIX_COMPS), TABLE)
    va, want = load_bytes(FIX / "fixture.elf")
    assert va == 0 and st.image == want


def test_fixture_rebase_matches_ld_at_a_base():
    """MOVW/MOVT, ABS32 (with Thumb bits and addends), REL32 and the scratch
    symbols, rebased by the packer's rebase_stub, equal ld's link at the
    base with the scratch symbols defined."""
    need(FIX_LIB, FIX / "fixture-ref.elf")
    st = dp.link_stub(dp.load_library(FIX_LIB), dp.StubRequest(FIX_COMPS), TABLE)
    out = dp.rebase_stub(st, REF_BASE, {"daisypack_stack_top": REF_STACK,
                                        "daisypack_work": REF_WORK})
    va, want = load_bytes(FIX / "fixture-ref.elf")
    assert va == REF_BASE and out == want


def test_fixture_drops_unreferenced_sections():
    need(FIX_LIB)
    st = dp.link_stub(dp.load_library(FIX_LIB), dp.StubRequest(FIX_COMPS), TABLE)
    assert "rp_unused" not in st.symbols and "rp_main" in st.symbols


def test_blx_to_thumb_becomes_bl():
    need(FIX_LIB)
    st = dp.link_stub(dp.load_library(FIX_LIB), dp.StubRequest(FIX_COMPS), TABLE)
    at = st.symbols["rp_main"] & ~1
    for o in (at + 2, at + 6):          # bl rp_far; blx rp_far
        hw2 = struct.unpack_from("<H", st.image, o + 2)[0]
        assert hw2 & 0xD000 == 0xD000   # BL, not BLX
        assert o + 4 + dp._rel_get(st.image, o, dp.R_ARM_THM_CALL) == \
            st.symbols["rp_far"] & ~1


def test_unsupported_relocation_is_refused(tmp_path):
    need(FIX_LIB)
    data = bytearray(dict(dp.read_archive(FIX_LIB))["reloc_probe.o"])
    e = dp.parse_elf(bytes(data), "x")
    rel = next(s for s in e.sections if s.name == ".rel.text.rp_main")
    data[rel.offset + 4] = 5            # first entry: R_ARM_ABS16
    members = [(n, b if n != "reloc_probe.o" else bytes(data))
               for n, b in dp.read_archive(FIX_LIB)]
    lib = lib_of(tmp_path, members)
    errs = dp.check_library(lib)
    assert any("reloc_probe" in x and "R_ARM_ABS16" in x and ".text.rp_main" in x
               and "rp_far" in x for x in errs), errs
    with pytest.raises(dp.DaisypackError, match=r"R_ARM_ABS16 against rp_far"):
        dp.link_stub(lib, dp.StubRequest(FIX_COMPS), TABLE)


# ---------------------------------------------------------------------------
# Equivalence: every variant list, table mode, against ld (design 13.9)

@pytest.mark.parametrize("name,comps,params", sv.variants() if sv.VARIANTS_MK.exists()
                         else [], ids=lambda x: x if isinstance(x, str) else "")
def test_equivalent_to_ld(name, comps, params):
    ref = sv.stub_elf(name)
    need(sv.ARCHIVE, ref)
    o = dp.LinkOptions(glue=False, prune=False, pack=False,
                       unsafe_no_cache_maintenance="nomaint" in name)
    st = dp.link_stub(variant_lib(comps),
                      dp.StubRequest(comps, params={k: (v, "variants.mk")
                                                    for k, v in params.items()}), o)
    va, want = load_bytes(ref)
    assert va == 0
    assert st.image == want, "linked image differs from ld's"
    ld = dp.read_stub(ref)
    assert sorted((r.offset, r.scratch) for r in st.relocs) == \
        sorted((r.offset, r.scratch) for r in ld.relocs)
    # and both rebase to the same bytes
    sc = {"daisypack_stack_top": REF_STACK, "daisypack_work": REF_WORK}
    assert dp.rebase_stub(st, REF_BASE, sc) == dp.rebase_stub(ld, REF_BASE, sc)


def test_variants_mk_is_what_the_makefile_uses():
    mk = (ROOT / "src" / "stubs" / "daisy-seed" / "Makefile").read_text(encoding="utf-8")
    assert "include variants.mk" in mk and "COMPS_daisy" not in mk


# ---------------------------------------------------------------------------
# Selection (synthetic libraries)

def helper(name, sym, extra=""):
    return (f"{name}.o", component(name, extra=extra, funcs=[(sym, [], True)]))


def user(name, needs, hooks=True):
    return (f"{name}.o", component(name, funcs=[(f"{name}_fn", list(needs), False)],
                                   hooks=[("handoff", "00500" if name < "m" else "00600",
                                           f"{name}_fn")] if hooks else ()))


def why(st, n):
    return st.linked.why[n]


def test_always_and_profile_components(tmp_path):
    st = dp.link_stub(lib_of(tmp_path, basic_library()), dp.StubRequest(["dec_one"]))
    assert why(st, "head") == "always" and why(st, "core") == "always"
    assert why(st, "dec_one") == "profile"
    assert "default" not in why(st, "fail")
    assert why(st, "fail") == "needed by core for daisypack_fail"


def test_sole_definer_is_pulled(tmp_path):
    lib = lib_of(tmp_path, basic_library(user("a", ["util"]), helper("u", "util")))
    st = dp.link_stub(lib, dp.StubRequest(["a"]))
    assert why(st, "u") == "needed by a for util"


def test_several_definers_without_default(tmp_path):
    lib = lib_of(tmp_path, basic_library(
        user("a", ["util"]), helper("u1", "util", "provides=util\n"),
        helper("u2", "util", "provides=util\n")))
    with pytest.raises(dp.DaisypackError,
                       match=r"util, needed by a, has several providers: u1, u2"):
        dp.link_stub(lib, dp.StubRequest(["a"]))


def test_default_provider(tmp_path):
    lib = lib_of(tmp_path, basic_library(
        user("a", ["util"]), helper("u1", "util", "provides=util\n"),
        helper("u2", "util", "provides=util\ndefault=util\n")))
    st = dp.link_stub(lib, dp.StubRequest(["a"]))
    assert why(st, "u2") == "default for util (needed by a)"
    assert "u1" not in st.linked.order


def test_explicit_choice_beats_default(tmp_path):
    lib = lib_of(tmp_path, basic_library(
        user("a", ["util"]), helper("u1", "util", "provides=util\n"),
        helper("u2", "util", "provides=util\ndefault=util\n")))
    st = dp.link_stub(lib, dp.StubRequest(["a"], add=["u1"]))
    assert why(st, "u1") == "added" and "u2" not in st.linked.order


def test_two_selected_definers(tmp_path):
    lib = lib_of(tmp_path, basic_library(
        helper("u1", "util", "provides=util\n"),
        helper("u2", "util", "provides=util\ndefault=util\n")))
    with pytest.raises(dp.DaisypackError,
                       match=r"u1 \(profile\) and u2 \(added\) both define util: "
                             r"they are alternatives"):
        dp.link_stub(lib, dp.StubRequest(["u1"], add=["u2"]))


def test_requires_closure(tmp_path):
    lib = lib_of(tmp_path, basic_library(
        (f"a.o", component("a", extra="requires=b\n")), (f"b.o", component("b"))))
    st = dp.link_stub(lib, dp.StubRequest(["a"]))
    assert why(st, "b") == "required by a"


def test_remove(tmp_path):
    lib = lib_of(tmp_path, basic_library(user("a", []), user("z", [])))
    st = dp.link_stub(lib, dp.StubRequest(["a", "z"], remove=["z"]))
    assert "z" not in st.linked.order
    assert ("z", "removed") in st.linked.dropped


def test_remove_a_required_component(tmp_path):
    lib = lib_of(tmp_path, basic_library(
        (f"a.o", component("a", extra="requires=b\n")), (f"b.o", component("b"))))
    with pytest.raises(dp.DaisypackError, match="b was removed, but it is required by a"):
        dp.link_stub(lib, dp.StubRequest(["a"], remove=["b"]))


def test_remove_a_needed_definer(tmp_path):
    lib = lib_of(tmp_path, basic_library(user("a", ["util"]), helper("u", "util")))
    with pytest.raises(dp.DaisypackError, match="needs util, but its definer u was removed"):
        dp.link_stub(lib, dp.StubRequest(["a"], remove=["u"]))


def test_remove_unknown_and_always(tmp_path):
    lib = lib_of(tmp_path, basic_library())
    with pytest.raises(dp.DaisypackError, match="--stub-remove nope: no such"):
        dp.link_stub(lib, dp.StubRequest([], remove=["nope"]))
    with pytest.raises(dp.DaisypackError, match="core cannot be removed"):
        dp.link_stub(lib, dp.StubRequest([], remove=["core"]))


def test_unknown_component(tmp_path):
    with pytest.raises(dp.DaisypackError, match="'nope' \\(added\\) is not in lib.a"):
        dp.link_stub(lib_of(tmp_path, basic_library()), dp.StubRequest([], add=["nope"]))


def test_undefined_symbol(tmp_path):
    lib = lib_of(tmp_path, basic_library(user("a", ["nowhere"])))
    with pytest.raises(dp.DaisypackError, match=r"a: .*undefined symbol nowhere"):
        dp.link_stub(lib, dp.StubRequest(["a"]))


def test_broken_component_is_refused(tmp_path):
    lib = lib_of(tmp_path, basic_library(("w.o", component("w", writable=4))))
    with pytest.raises(dp.DaisypackError, match="w .*writable section .data.*check-library"):
        dp.link_stub(lib, dp.StubRequest(["w"]))


def test_hook_order_by_section_name(tmp_path):
    lib = lib_of(tmp_path, basic_library(
        ("b.o", component("b", funcs=[("fb", [], False)], hooks=[("handoff", "00300", "fb")])),
        ("a.o", component("a", funcs=[("fa", [], False)], hooks=[("handoff", "00700", "fa")])),
        ("c.o", component("c", funcs=[("fc", [], False)], hooks=[("handoff", "00100", "fc")]))))
    st = dp.link_stub(lib, dp.StubRequest(["a", "b", "c"]))
    assert [f for f, _n, _o in st.linked.hooks["handoff"]] == ["fc", "fb", "fa"]


# ---------------------------------------------------------------------------
# Parameters

def param_lib(tmp_path):
    return lib_of(tmp_path, basic_library(
        ("p.o", component("p", extra="params=p_level\n", params=[("p_level", 3)],
                          funcs=[("p_fn", ["p_level"], False)],
                          hooks=[("bringup", "00500", "p_fn")])),
        ("q.o", component("q", extra="params=q_level\n", params=[("q_level", 9)]))))


def test_param_default_and_patch(tmp_path):
    lib = param_lib(tmp_path)
    st = dp.link_stub(lib, dp.StubRequest(["p"]))
    at = st.symbols["p_level"]
    assert struct.unpack_from("<I", st.image, at)[0] == 3
    assert st.linked.params == [("p_level", 3, "default", "p")]
    st = dp.link_stub(lib, dp.StubRequest(["p"], params={"p_level": (0x1234, "cli")}))
    assert struct.unpack_from("<I", st.image, at)[0] == 0x1234
    assert st.linked.params == [("p_level", 0x1234, "cli", "p")]
    assert "param.p_level=0x1234 (4660) source=cli component=p" in st.linked.record


def test_unknown_param(tmp_path):
    with pytest.raises(dp.DaisypackError, match="unknown stub parameter nope.*p_level"):
        dp.link_stub(param_lib(tmp_path), dp.StubRequest(["p"], params={"nope": (1, "cli")}))


def test_param_of_an_unselected_component(tmp_path):
    with pytest.raises(dp.DaisypackError, match="q_level .*belongs to q, which is not"):
        dp.link_stub(param_lib(tmp_path), dp.StubRequest(["p"],
                                                         params={"q_level": (1, "cli")}))


def test_param_range(tmp_path):
    with pytest.raises(dp.DaisypackError, match="not a 32-bit unsigned"):
        dp.link_stub(param_lib(tmp_path), dp.StubRequest(["p"],
                                                         params={"p_level": (-1, "cli")}))


def test_param_matches_a_compiled_default():
    """The -ic variants compile ds_cache_dc = 0; the packer patches the same
    value into the shared object, and the images agree (equivalence)."""
    lib = daisy_lib()
    comps = dict((n, c) for n, c, _p in sv.variants())["daisy-seed-stock-bl-ic"]
    st = dp.link_stub(lib, dp.StubRequest(comps, params={"ds_cache_dc": (0, "t")}), TABLE)
    assert ("ds_cache_dc", 0, "t", "ds_cache_enable") in st.linked.params
    assert ("ds_cache_ic", 1, "default", "ds_cache_enable") in st.linked.params


# ---------------------------------------------------------------------------
# Cache maintenance: leaving it out needs the unsafe flag

def nomaint_comps():
    return dict((n, c) for n, c, _p in sv.variants())["daisy-seed-no-bl-simlc-nomaint"]


def test_no_cache_maintenance_needs_the_flag():
    lib = daisy_lib()
    with pytest.raises(dp.DaisypackError, match="no hand-off cache maintenance.*"
                                                "--unsafe-no-cache-maintenance"):
        dp.link_stub(lib, dp.StubRequest(nomaint_comps()), TABLE)
    st = dp.link_stub(lib, dp.StubRequest(nomaint_comps()), dp.LinkOptions(
        glue=False, prune=False, pack=False, unsafe_no_cache_maintenance=True))
    assert st.linked.unsafe and "NO CACHE MAINTENANCE" in st.linked.unsafe[0]
    assert "unsafe=NO CACHE MAINTENANCE" in st.linked.record


def test_removing_the_maintenance_swaps_in_the_other_definer():
    """Removing ds_cache_handoff leaves ds_nomaint the only definer of
    ds_dcache_clean_all (which the failure path calls): pulled in, and the
    stub then has no maintenance, which needs the flag."""
    lib = daisy_lib()
    comps = ["ds_d2sram_clock", "ds_fail_blink", "ds_cache_handoff"]
    with pytest.raises(dp.DaisypackError, match="no hand-off cache maintenance"):
        dp.link_stub(lib, dp.StubRequest(comps, remove=["ds_cache_handoff"]))
    st = dp.link_stub(lib, dp.StubRequest(comps, remove=["ds_cache_handoff"]),
                      dp.LinkOptions(unsafe_no_cache_maintenance=True))
    assert "(the other definers were removed)" in st.linked.why["ds_nomaint"]


# ---------------------------------------------------------------------------
# Generated dispatch (glue) and decoder pruning

def bl_target(img, at):
    hw2 = struct.unpack_from("<H", img, at + 2)[0]
    assert hw2 & 0xD000 == 0xD000, f"not a BL at {at:#x}"
    return at + 4 + dp._rel_get(img, at, dp.R_ARM_THM_CALL)


def glue_link(name, methods=frozenset({0, 1, 2, 4}), **kw):
    comps = dict((n, c) for n, c, _p in sv.variants())[name]
    return dp.link_stub(variant_lib(comps),
                        dp.StubRequest(comps, methods=set(methods)),
                        dp.LinkOptions(**kw))


def test_glue_handoff_is_a_bl_sequence():
    st = glue_link("daisy-seed-no-bl-timing")
    s, img = st.symbols, st.image
    at = s["dp_run_handoff"] & ~1
    assert struct.unpack_from("<H", img, at)[0] == 0xB508            # push {r3, lr}
    want = ["boot_info", "fpu_enable", "timing_capture", "caches_handoff"]
    for k, fn in enumerate(want):
        assert bl_target(img, at + 2 + 4 * k) == s[fn] & ~1, fn
    assert struct.unpack_from("<H", img, at + 2 + 4 * len(want))[0] == 0xBD08  # pop
    assert st.linked.dispatch["handoff"] == "generated: " + ", ".join(want)


def test_glue_single_hook_binds_directly():
    st = glue_link("daisy-seed-no-bl-timing")
    s = st.symbols
    assert s["dp_run_entry"] == s["timing_start"]
    assert s["dp_run_bringup"] == s["d2sram_clock"]
    core = s["daisypack_core"] & ~1
    # the core's BLs land on the hooks themselves
    targets = {bl_target(st.image, o) for o in range(core, core + 0xE0, 2)
               if struct.unpack_from("<H", st.image, o)[0] >> 11 == 0x1E and
               struct.unpack_from("<H", st.image, o + 2)[0] & 0xD000 == 0xD000}
    assert s["timing_start"] & ~1 in targets and s["d2sram_clock"] & ~1 in targets


def test_glue_no_entry_hooks_returns_0():
    st = glue_link("daisy-seed-stock-bl")
    s = st.symbols
    assert s["dp_run_entry"] == s["dp_ret0"]
    at = s["dp_ret0"] & ~1
    assert struct.unpack_from("<HH", st.image, at) == (0x2000, 0x4770)  # movs r0,#0; bx lr


def test_glue_entry_hooks_stop_on_nonzero():
    st = glue_link("daisy-seed-stock-bl-icdc-simlc")
    s, img = st.symbols, st.image
    at = s["dp_run_entry"] & ~1
    hw = lambda o: struct.unpack_from("<H", img, at + o)[0]  # noqa: E731
    assert hw(0) == 0xB508
    assert bl_target(img, at + 2) == s["sim_launcher_caches"] & ~1
    assert hw(6) & 0xFD07 == 0xB900                 # cbnz r0
    assert bl_target(img, at + 8) == s["cache_enable"] & ~1
    assert hw(12) & 0xFD07 == 0xB900
    assert bl_target(img, at + 14) == s["timing_start"] & ~1
    assert hw(18) == 0xBD08                         # the cbnz target: pop
    for o in (6, 12):
        imm = (hw(o) >> 9 & 1) << 6 | (hw(o) >> 3 & 0x1F) << 1
        assert at + o + 4 + imm == at + 18


def test_glue_decode_dispatch():
    st = glue_link("daisy-seed-stock-bl", methods={0, 2, 4})
    s, img = st.symbols, st.image
    at = s["dp_decode"] & ~1
    hw = lambda o: struct.unpack_from("<H", img, at + o)[0]  # noqa: E731
    assert hw(0) == 0x7C02                          # ldrb r2, [r0, #16]
    for k, (m, fn) in enumerate(((2, "decode_lz4"), (4, "decode_zero"))):
        o = 2 + 6 * k
        assert hw(o) == 0x2A00 | m                  # cmp r2, #m
        assert o + at + 2 + 4 + dp._rel_get(img, at + o + 2, dp.R_ARM_THM_JUMP19) \
            == s[fn] & ~1                           # beq.w decoder
    assert (hw(14), hw(16), hw(18), hw(20)) == (0x2006, 0xB902, 0x2000, 0x4770)
    assert "dec_stored" not in st.linked.order
    assert ("dec_stored", "decoder for stored, which no row uses") in st.linked.dropped
    assert st.info.methods == {0, 2, 4}


def test_no_tables_in_glue_mode():
    st = glue_link("daisy-seed-no-bl")
    for t in dp.TABLE_SYMBOLS.values():
        assert t not in st.symbols
    assert "dispatch" not in st.linked.order
    assert ("dispatch", "replaced by the generated dispatch") in st.linked.dropped


def test_pruning_keeps_a_used_decoder_and_its_helper():
    st = glue_link("daisy-seed-stock-bl", methods={0, 4})
    assert "dec_zero" in st.linked.order and "fill" in st.linked.order
    assert "dec_lz4" not in st.linked.order


def test_pruning_off_keeps_every_decoder():
    st = glue_link("daisy-seed-stock-bl", methods={0, 4}, prune=False)
    assert {"dec_stored", "dec_zero", "dec_lz4"} <= set(st.linked.order)


def test_method_with_no_decoder_in_the_library(tmp_path):
    lib = lib_of(tmp_path, basic_library())
    with pytest.raises(dp.DaisypackError, match="the rows use lz4, but no component"):
        dp.link_stub(lib, dp.StubRequest([], methods={0, 2}))


@pytest.mark.parametrize("name", SHIPPED)
def test_glue_is_smaller(name):
    t = glue_link(name, glue=False, prune=False, pack=False)
    g = glue_link(name, methods={0, 2, 4})
    assert g.size < t.size


# ---------------------------------------------------------------------------
# Info and the record

@pytest.mark.parametrize("name", SHIPPED)
def test_info_stack_rule(name):
    """table mode: core 16 + dispatch 8 + deepest component 32 + 32 = 88,
    under the 96 the ld-built variants' info.c states (which counts the same
    chains with 8 B of rounding slack)."""
    st = glue_link(name, glue=False, prune=False, pack=False)
    assert st.info.stack == 88
    need(sv.stub_elf(name))
    assert dp.read_stub(sv.stub_elf(name)).info.stack == 96
    g = glue_link(name)
    assert g.info.stack in (80, 88)       # 80 when no phase needs a frame
    assert "exception frame 32" in g.linked.stack_rule


def test_info_id_names_the_composition():
    a = glue_link("daisy-seed-stock-bl")
    b = glue_link("daisy-seed-stock-bl-timing")
    assert a.info.id != b.info.id and len(a.info.id) <= 31
    assert a.info.id.startswith("daisy-seed:")


def test_emit_stub_round_trip(tmp_path):
    st = glue_link("daisy-seed-no-bl")
    p = tmp_path / "s.elf"
    dp.write_stub_elf(p, st)
    back = dp.read_stub(p)
    assert back.image == st.image and back.info == st.info
    assert sorted((r.offset, r.scratch) for r in back.relocs) == \
        sorted((r.offset, r.scratch) for r in st.relocs if r.type == dp.R_ARM_ABS32)
    r = subprocess.run([sys.executable, str(SCRIPT), "info", str(p)],
                       capture_output=True, text=True)
    assert r.returncode == 0 and "stub record (.daisypack.stub):" in r.stdout
    assert "component=ds_fail_blink version=1" in r.stdout


# ---------------------------------------------------------------------------
# Through the CLI and profiles: report, record, overrides

APPS = ROOT / "build" / "apps" / "selftest"
APP_CFG = ROOT / "tests" / "apps" / "selftest"


def pack(tmp_path, layout, host, *extra, cfg=None, ok=True):
    app = APPS / f"selftest-{layout}-{host}.elf"
    need(sv.ARCHIVE, app)
    out = tmp_path / f"{layout}-{host}.elf"
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "pack", str(app), "-c",
         str(cfg or APP_CFG / f"{layout}-{host}.toml"), "--profile-dir",
         str(PROFILE_DIR), "--stub-library", str(sv.ARCHIVE), *extra, "-o", str(out)],
        capture_output=True, text=True, cwd=ROOT)
    if ok:
        assert r.returncode == 0, r.stderr
    return r, out


def test_pack_report_and_record(tmp_path):
    r, out = pack(tmp_path, "mixed", "no-bl")
    rep = r.stdout
    assert "linked   daisy-seed.a: dispatch=generated decoders=used layout=packed" in rep
    assert "ds_boot_info" in rep and "profile" in rep
    assert "needed by ds_fail_blink for ds_bkp_enable" in rep
    # the profile's ds_cache_enable fills ds_launcher_ccr, so the default
    # (ds_ccr_now) is not pulled in
    assert re.search(r"comp     ds_cache_enable +v\d+ +\d+ B  profile", rep)
    assert "ds_ccr_now" not in rep
    assert "comp     dispatch" not in rep      # never pulled in
    assert "comp     (generated)" in rep
    # the only parameters are ds_cache_enable's (ds_fail_blink's LED is constant)
    params = [ln for ln in rep.splitlines() if ln.lstrip().startswith("param    ")]
    assert params == ["  param    ds_cache_dc = 0x1 (1)  default, ds_cache_enable",
                      "  param    ds_cache_ic = 0x1 (1)  default, ds_cache_enable"]
    assert "handoff  boot_info (ds_boot_info 00500), fpu_enable (ds_fpu_enable 00510)" \
        ", caches_handoff (ds_cache_handoff 99999)" in rep
    assert "stack    core 16" in rep
    # what the stub leaves changed for the app (design 13.6a); components
    # whose leaves= says "nothing" are not listed
    assert re.search(r"leaves   ds_fpu_enable +CP10 and CP11 full access", rep)
    assert re.search(r"leaves   ds_d2sram_clock +D2 SRAM1\.\.3 clocks on", rep)
    assert not re.search(r"leaves   dec_", rep)
    assert re.search(r"on fail  ds_fail_blink +does not return", rep)
    info = subprocess.run([sys.executable, str(SCRIPT), "info", str(out)],
                          capture_output=True, text=True)
    assert info.returncode == 0 and "all checks OK" in info.stdout
    assert "stub record (.daisypack.stub):" in info.stdout
    assert "component=ds_fpu_enable version=1" in info.stdout
    assert "leaves.ds_fpu_enable=CP10 and CP11 full access" in info.stdout
    rec = dp.stub_record(dp.read_elf(out))
    assert rec.startswith("daisypack-stub-record=1\n")
    assert "leaves.dec_" not in rec


def test_pack_cache_enable_opt_out(tmp_path):
    # an app that removes the profile's ds_cache_enable gets ds_ccr_now back
    # for ds_launcher_ccr, and no parameters
    r, _ = pack(tmp_path, "mixed", "no-bl", "--stub-remove", "ds_cache_enable")
    rep = r.stdout
    assert "comp     ds_cache_enable" not in rep
    assert "comp     ds_ccr_now" in rep
    assert "param    " not in rep


def test_pack_param_in_report_and_record(tmp_path):
    r, out = pack(tmp_path, "mixed", "no-bl", "--stub-add", "ds_cache_enable",
                  "--stub-param", "ds_cache_ic=0")
    rep = r.stdout
    assert "param    ds_cache_ic = 0x0 (0)  --stub-param, ds_cache_enable" in rep
    assert "param    ds_cache_dc = 0x1 (1)  default" in rep
    info = subprocess.run([sys.executable, str(SCRIPT), "info", str(out)],
                          capture_output=True, text=True)
    assert info.returncode == 0 and "all checks OK" in info.stdout
    assert "param.ds_cache_ic=0x0 (0) source=--stub-param" in info.stdout


def test_pack_unsafe_flag(tmp_path):
    r, _ = pack(tmp_path, "mixed", "no-bl", "--stub-remove", "ds_cache_handoff",
                ok=False)
    assert r.returncode == 1 and "--unsafe-no-cache-maintenance" in r.stderr
    r, _ = pack(tmp_path, "mixed", "no-bl", "--stub-remove", "ds_cache_handoff",
                "--unsafe-no-cache-maintenance")
    assert "WARNING  NO CACHE MAINTENANCE" in r.stdout


# ---------------------------------------------------------------------------
# [memory.X] requires: a row loading into the range pulls components in

def test_range_requires_pulls_the_component(tmp_path):
    for host in ("no-bl", "stock-bl"):
        r, _ = pack(tmp_path, "sdram", host, "--dry-run")
        assert "ds_sdram_16mx32" in r.stdout
        assert ("required by [memory.sdram], which row .r_sd_lz4 loads into"
                in r.stdout), r.stdout
        assert "sdram_up (ds_sdram_16mx32 00600)" in r.stdout      # after d2sram_clock


def test_range_requires_not_linked_without_a_row_there(tmp_path):
    for layout in ("mixed", "regions"):
        r, _ = pack(tmp_path, layout, "no-bl", "--dry-run")
        assert "ds_sdram_16mx32" not in r.stdout and "sdram_up" not in r.stdout, r.stdout


def test_range_requires_cannot_be_removed(tmp_path):
    r, _ = pack(tmp_path, "sdram", "no-bl", "--stub-remove", "ds_sdram_16mx32", ok=False)
    assert r.returncode == 1
    assert ("stub component ds_sdram_16mx32 was removed, but it is required by "
            "[memory.sdram], which row .r_sd_lz4 loads into") in r.stderr


# ---------------------------------------------------------------------------
# Method 3: rows packed as deflate pull dec_deflate_tab in (it is in the
# library, in none of the shipped variants)

TABLE_FLAGS = ("--stub-table", "--stub-all-decoders", "--stub-ld-order")


def has_bit(text):
    """Whether the bit-at-a-time dec_deflate (not dec_deflate_tab) is named."""
    return re.search(r"\bdec_deflate\b", text) is not None


def test_deflate_rows_link_dec_deflate_tab(tmp_path):
    for host in ("no-bl", "stock-bl"):
        r, _ = pack(tmp_path, "deflate", host, "--dry-run")
        assert "dec_deflate_tab" in r.stdout and not has_bit(r.stdout)
        assert "decoder for method 3 (deflate), which the rows use" in r.stdout
        assert "decoders 3 decode_deflate (dec_deflate_tab)" in r.stdout
        assert "dec_lz4" not in r.stdout and "dec_zero" not in r.stdout
        # the scratch is sized by the component's own work=, not the estimate
        assert "+ deflate work 2,176 B" in r.stdout, r.stdout
        assert "estimate" not in r.stdout and "decodes deflate" in r.stdout


def test_dec_deflate_tab_dropped_when_no_row_uses_it(tmp_path):
    for layout in ("mixed", "regions", "sdram"):
        r, _ = pack(tmp_path, layout, "no-bl", "--dry-run")
        assert "dec_deflate" not in r.stdout, layout
        assert "deflate" not in r.stdout.split("scratch", 1)[1].splitlines()[0]


def test_deflate_in_table_mode(tmp_path):
    # every decoder of the library, as ld-order does for a variant list
    r, _ = pack(tmp_path, "mixed", "no-bl", *TABLE_FLAGS, "--dry-run")
    assert "decoder for method 3 (deflate); all decoders" in r.stdout
    # left out on request (what the hardware runner does for the other cases);
    # no row needs it, so that is not an error
    r, _ = pack(tmp_path, "mixed", "no-bl", *TABLE_FLAGS, "--stub-remove",
                "dec_deflate_tab", "--dry-run")
    assert "dec_deflate" not in r.stdout
    # but a row that uses it refuses the removal
    r, _ = pack(tmp_path, "deflate", "no-bl", *TABLE_FLAGS, "--stub-remove",
                "dec_deflate_tab", "--dry-run", ok=False)
    assert r.returncode == 1
    assert ("the rows use deflate, but its decoder dec_deflate_tab was removed"
            in r.stderr)
    r, _ = pack(tmp_path, "deflate", "no-bl", *TABLE_FLAGS, "--dry-run")
    assert "decoders 1 decode_stored" in r.stdout and "3 decode_deflate" in r.stdout


def test_alt_decoder_is_never_picked_unasked(tmp_path):
    # both decoders of method 3 are in the library; the default (the
    # table-driven one) is used, whether the rows use deflate or every decoder
    # is wanted
    for extra in ((), TABLE_FLAGS):
        r, _ = pack(tmp_path, "deflate", "no-bl", *extra, "--dry-run")
        assert "dec_deflate_tab" in r.stdout and not has_bit(r.stdout)
    r, _ = pack(tmp_path, "mixed", "no-bl", *TABLE_FLAGS, "--dry-run")
    assert not has_bit(r.stdout)
    # removing the default does not bring the alternative in
    r, _ = pack(tmp_path, "deflate", "no-bl", "--stub-remove", "dec_deflate_tab",
                "--dry-run", ok=False)
    assert ("the rows use deflate, but its decoder dec_deflate_tab was removed"
            in r.stderr)
    r, _ = pack(tmp_path, "mixed", "no-bl", *TABLE_FLAGS, "--stub-remove",
                "dec_deflate_tab", "--dry-run")
    assert "dec_deflate" not in r.stdout


def test_alt_decoder_by_stub_add(tmp_path):
    for extra in ((), TABLE_FLAGS):
        r, _ = pack(tmp_path, "deflate", "no-bl", "--stub-add", "dec_deflate",
                    *extra, "--dry-run")
        assert has_bit(r.stdout)
        if not extra:
            assert "decoders 3 decode_deflate (dec_deflate)" in r.stdout
        assert "+ deflate work 1,024 B" in r.stdout, r.stdout
        assert "dec_deflate_tab" not in r.stdout
    # two decoders of one method in one stub is an error
    r, _ = pack(tmp_path, "deflate", "no-bl", "--stub-add", "dec_deflate",
                "--stub-add", "dec_deflate_tab", "--dry-run", ok=False)
    assert r.returncode == 1 and "both decode deflate: choose one" in r.stderr


def test_glue_link_of_the_deflate_bit_variant():
    comps = dict((n, c) for n, c, _p in sv.variants())["daisy-seed-no-bl-deflate-bit"]
    assert "dec_deflate" in comps and "dec_deflate_tab" not in comps
    st = glue_link("daisy-seed-no-bl-deflate-bit", methods={0, 3})
    assert "dec_deflate" in st.linked.order
    assert "dec_deflate_tab" not in st.linked.order
    assert st.info.work[3] == 1024 and set(st.info.methods) >= {0, 3}
    assert st.info.stack == 224


def test_glue_link_of_the_deflate_variant():
    comps = dict((n, c) for n, c, _p in sv.variants())["daisy-seed-no-bl-deflate"]
    assert "dec_deflate_tab" in comps and "dec_deflate" not in comps
    st = glue_link("daisy-seed-no-bl-deflate", methods={0, 3})
    assert "dec_deflate_tab" in st.linked.order and "dec_lz4" not in st.linked.order
    assert st.info.work[3] == 2176 and set(st.info.methods) >= {0, 3}
    assert st.info.stack == 344
    # a stub without rows that use deflate has no dec_deflate_tab and no work area
    st = glue_link("daisy-seed-no-bl-deflate", methods={0, 2, 4})
    assert "dec_deflate_tab" not in st.linked.order and st.info.work[3] == 0


def test_prebuilt_deflate_variant_packs_with_its_real_work_area(tmp_path):
    for host in ("no-bl", "stock-bl"):
        elf = sv.stub_elf(f"daisy-seed-{host}-deflate")
        app = APPS / f"selftest-deflate-{host}.elf"
        need(elf, app)
        r = subprocess.run(
            [sys.executable, str(SCRIPT), "pack", str(app), "-c",
             str(APP_CFG / f"deflate-{host}.toml"), "--profile-dir",
             str(PROFILE_DIR), "--stub", str(elf), "--dry-run"],
            capture_output=True, text=True, cwd=ROOT)
        assert r.returncode == 0, r.stderr
        assert "deflate work 2,176 B" in r.stdout and "estimate" not in r.stdout
    # a shipped variant has no deflate decoder: the packer refuses
    elf = sv.stub_elf("daisy-seed-no-bl")
    need(elf)
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "pack", str(APPS / "selftest-deflate-no-bl.elf"),
         "-c", str(APP_CFG / "deflate-no-bl.toml"), "--profile-dir",
         str(PROFILE_DIR), "--stub", str(elf), "--dry-run"],
        capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 1 and "method deflate is not decoded by stub" in r.stderr


def write_profile(tmp_path, body):
    need(sv.ARCHIVE)
    p = tmp_path / "p.toml"
    p.write_text('extends = "daisy-seed-no-bl"\n'
                 f'stub_library = "{sv.ARCHIVE.as_posix()}"\n' + body, encoding="utf-8")
    cfg = tmp_path / "app.toml"
    cfg.write_text((APP_CFG / "sdram-no-bl.toml").read_text(encoding="utf-8")
                   .replace('profile = "daisy-seed-no-bl"', 'profile = "p.toml"'),
                   encoding="utf-8")
    return cfg


def test_range_requires_on_an_nv_range_is_refused(tmp_path):
    cfg = write_profile(tmp_path, '[memory.flash]\nrequires = ["ds_sdram_16mx32"]\n')
    with pytest.raises(dp.DaisypackError,
                       match=r"memory\.flash.*requires applies only to RAM ranges"):
        dp.load_config(cfg, [PROFILE_DIR])


def test_range_requires_unknown_component(tmp_path):
    cfg = write_profile(tmp_path, '[memory.sdram]\nrequires = ["nope"]\n')
    app = APPS / "selftest-sdram-no-bl.elf"
    need(app)
    r = subprocess.run([sys.executable, str(SCRIPT), "pack", str(app), "-c", str(cfg),
                        "--profile-dir", str(PROFILE_DIR), "--dry-run"],
                       capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 1
    assert "'nope'" in r.stderr and "is not in daisy-seed.a" in r.stderr, r.stderr


def test_range_requires_with_a_prebuilt_stub_warns(tmp_path):
    app = APPS / "selftest-sdram-no-bl.elf"
    stub = sv.stub_elf("daisy-seed-no-bl")
    need(app, stub)
    r = subprocess.run([sys.executable, str(SCRIPT), "pack", str(app), "-c",
                        str(APP_CFG / "sdram-no-bl.toml"), "--profile-dir",
                        str(PROFILE_DIR), "--stub", str(stub), "-o",
                        str(tmp_path / "o.elf")],
                       capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stderr
    assert ("warning    the rows need stub component ds_sdram_16mx32 (required by "
            "[memory.sdram], which row .r_sd_lz4 loads into); a prebuilt stub "
            "cannot be checked for it") in r.stdout
    # the variant that has ds_sdram_16mx32 is the stub such a pack wants
    r = subprocess.run([sys.executable, str(SCRIPT), "info", str(tmp_path / "o.elf")],
                       capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0


def test_profiles_require_sdram_and_variants_have_it():
    for host in ("stock-bl", "no-bl"):
        prof = dp.load_config(APP_CFG / f"sdram-{host}.toml", [PROFILE_DIR]).profile
        assert prof.memory["sdram"].requires == ["ds_sdram_16mx32"]
        assert not prof.memory["sdram"].why and prof.memory["sdram"].available
    comps = {n: c for n, c, _ in sv.variants()}
    for host in ("stock-bl", "no-bl"):
        assert "ds_sdram_16mx32" in comps[f"daisy-seed-{host}-sdram"]
        assert "ds_sdram_16mx32" not in comps[f"daisy-seed-{host}"]


def test_pack_param_errors(tmp_path):
    # the profile has ds_cache_enable; remove it to orphan its parameter
    r, _ = pack(tmp_path, "mixed", "stock-bl", "--stub-remove", "ds_cache_enable",
                "--stub-param", "ds_cache_ic=0", ok=False)
    assert r.returncode == 1 and "belongs to ds_cache_enable, which is not in" in r.stderr
    r, _ = pack(tmp_path, "mixed", "stock-bl", "--stub-param", "nope=3", ok=False)
    assert r.returncode == 1 and "unknown stub parameter nope" in r.stderr
    r, _ = pack(tmp_path, "mixed", "stock-bl", "--stub-param", "x", ok=False)
    assert r.returncode == 1 and "want NAME=VALUE" in r.stderr


def test_stub_options_need_a_library(tmp_path):
    app = APPS / "selftest-mixed-no-bl.elf"
    need(app)
    r = subprocess.run([sys.executable, str(SCRIPT), "pack", str(app), "-c",
                        str(APP_CFG / "mixed-no-bl.toml"), "--profile-dir",
                        str(PROFILE_DIR), "--stub", str(SCRIPT),   # any existing file
                                                                   # passes the check
                        "--stub-add", "ds_timing", "--dry-run"],
                       capture_output=True, text=True)
    assert r.returncode == 1 and "--stub-add needs a stub linked" in r.stderr


def test_profile_and_app_stub_keys(tmp_path):
    need(sv.ARCHIVE)
    (tmp_path / "p.toml").write_text(
        'extends = "daisy-seed-no-bl"\n'
        f'stub_library = "{sv.ARCHIVE.as_posix()}"\n'
        '[stub.params]\nds_cache_ic = 0\nds_cache_dc = 0\n', encoding="utf-8")
    cfg = tmp_path / "app.toml"
    cfg.write_text((APP_CFG / "mixed-no-bl.toml").read_text(encoding="utf-8")
                   .replace('profile = "daisy-seed-no-bl"', 'profile = "p.toml"')
                   + '\n[stub]\nadd = ["ds_timing", "ds_cache_enable"]\n'
                   '[stub.params]\nds_cache_ic = 1\n',
                   encoding="utf-8")
    app = APPS / "selftest-mixed-no-bl.elf"
    need(app)
    r = subprocess.run([sys.executable, str(SCRIPT), "pack", str(app), "-c", str(cfg),
                        "--profile-dir", str(PROFILE_DIR), "--dry-run"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "ds_timing" in r.stdout and "added" in r.stdout
    assert "ds_cache_ic = 0x1 (1)  app config" in r.stdout
    assert "ds_cache_dc = 0x0 (0)  profile" in r.stdout


def test_profile_stub_and_library_exclusive(tmp_path):
    (tmp_path / "p.toml").write_text(
        'stub = "x.elf"\nstub_library = "x.a"\n[memory.r]\nkind = "ram"\n'
        'start = 0\nsize = 16\n[region]\nstart = 0\nlimit = 16\n', encoding="utf-8")
    cfg = tmp_path / "a.toml"
    cfg.write_text('profile = "p.toml"\n', encoding="utf-8")
    with pytest.raises(dp.DaisypackError, match="exclusive"):
        dp.load_config(cfg)


# ---------------------------------------------------------------------------
# Linked stubs in the emulator

unicorn = pytest.importorskip("unicorn")
import stubemu  # noqa: E402
import test_daisy_stubs as tds  # noqa: E402
import test_stub as ts  # noqa: E402


@pytest.mark.parametrize("mode", [[], ["--stub-table", "--stub-all-decoders",
                                       "--stub-ld-order"]], ids=["glue", "table"])
@pytest.mark.parametrize("layout", tds.LAYOUTS)
@pytest.mark.parametrize("host,timing", tds.VARIANTS)
def test_linked_selftest_passes(tmp_path, layout, host, timing, mode):
    extra = ["--stub-add", "ds_timing"] if timing else []
    _r, out = pack(tmp_path, layout, host, *extra, *mode)
    emu = stubemu.Emu.get()
    tds.load_image(emu, out)
    assert tds.boot(emu, host, {"app": tds.DIAG_APP}) == "app"
    assert emu.last_write == (tds.DIAG_APP, tds.APP_PASS)
    assert emu.word(tds.DIAG_FAIL) == tds.FILL_WORD
    if host == "no-bl":
        assert emu.word(tds.BOOT_VERSION) == 3 and emu.word(tds.BOOT_STATUS) == 0
    else:
        assert emu.word(tds.BOOT_VERSION) == tds.FILL_WORD
    if timing:
        assert emu.word(tds.DIAG_CYCLES) not in (0, tds.FILL_WORD)
    else:
        assert emu.word(tds.DIAG_CYCLES) == tds.FILL_WORD


@pytest.mark.parametrize("host", ["stock-bl", "no-bl"])
def test_linked_failure_path(tmp_path, host):
    _r, out = pack(tmp_path, "mixed", host)
    emu = stubemu.Emu.get()
    hdr = tds.find_header(emu, out)
    emu.uc.mem_write(hdr, struct.pack("<I", emu.word(hdr) ^ 1))   # bad magic
    if host == "stock-bl":
        assert tds.boot(emu, host, {"reset": tds.AIRCR}) == "reset"
        assert emu.word(tds.BOOT_STATUS) == tds.INF_TIMEOUT
    else:
        assert tds.boot(emu, host, {"led": tds.GPIOC_BSRR}) == "led"
        assert emu.last_write == (tds.GPIOC_BSRR, 1 << 7)
    assert emu.word(tds.DIAG_FAIL) == 0xFA110001


def linked_for_image(methods, **kw):
    """A stock-bl stub (failure: ds_fail_dfu, whose entry the Image stops
    at) linked for the test_stub image builder."""
    st = dp.link_stub(daisy_lib(), dp.StubRequest(
        ["ds_d2sram_clock", "ds_fail_dfu", "ds_cache_handoff"], methods=methods),
        dp.LinkOptions(**kw))
    return st, st.symbols


@pytest.mark.parametrize("glue", [True, False])
def test_linked_stored_lz4_zero_rows(glue):
    st, syms = linked_for_image({0, 1, 2, 4}, glue=glue)
    data = bytes(range(256)) * 8
    rows = [ts.stored(ts.APP_VECTORS, ts.row_vectors()),
            ts.lz4row(0x24001000, data, flags=1, crc=stubemu.crc32(data)),
            ts.zero(0x24004000, 0x200),
            ts.stored(0x20000101, bytes(range(33)))]
    img, exp = ts.make(rows, st, syms)
    ts.check_success(img, exp)
    assert img.mem(0x24004000, 0x200) == bytes(0x200)


@pytest.mark.parametrize("glue", [True, False])
def test_linked_deflate_rows(glue):
    """Deflate rows through a linked stub (scratch work area and all), with the
    row CRC check, one bad row, and a row of the wrong size."""
    st, syms = linked_for_image({0, 1, 3}, glue=glue)
    assert st.info.work[3] == 2176
    data = (b"deflate row text, " * 300) + bytes(range(256)) * 20
    rows = [ts.stored(ts.APP_VECTORS, ts.row_vectors()),
            (dict(lma=0x24001000, size=len(data), method=3, flags=1,
                  crc=stubemu.crc32(data), payload=daisypack_deflate(data)), data),
            (dict(lma=0x24010001, size=len(data), method=3,
                  payload=daisypack_deflate(data)), data)]
    img, exp = ts.make(rows, st, syms)
    ts.check_success(img, exp)
    bad = [rows[0], (dict(lma=0x24001000, size=len(data) + 1, method=3,
                          payload=daisypack_deflate(data)), b"")]
    img, _ = ts.make(bad, st, syms)
    assert img.run() == ("fail", ts.F_DECODE)


def daisypack_deflate(data):
    return dp.COMPRESSORS["deflate"][1](data)


def test_pruned_stub_fails_cleanly_on_an_unused_method():
    st, syms = linked_for_image({0, 2, 4})
    assert 1 not in st.info.methods
    rows = [ts.stored(ts.APP_VECTORS, ts.row_vectors())]
    img, _ = ts.make(rows, st, syms)
    assert img.run() == ("fail", ts.F_METHOD)


@pytest.mark.parametrize("method", [3, 5, 255])
def test_glue_unknown_method(method):
    st, syms = linked_for_image({0, 1, 2, 4})
    rows = [ts.stored(ts.APP_VECTORS, ts.row_vectors())[0],
            dict(lma=0x24001000, size=8, method=method, payload=b"12345678")]
    img, _ = ts.make([(rows[0], b""), (rows[1], b"")], st, syms)
    assert img.run() == ("fail", ts.F_METHOD)


def test_glue_bad_header_reason():
    st, syms = linked_for_image({0, 1, 2, 4})
    img, _ = ts.make([ts.stored(ts.APP_VECTORS, ts.row_vectors())], st, syms,
                     header=dict(seg_size=20))
    assert img.run() == ("fail", ts.F_SEG_SIZE)
