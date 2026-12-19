"""The packer's stub contract checks and rebase, on synthetic stubs (no ARM
toolchain needed). The real stub's rebase is checked against ld in
test_stub.py."""

import struct

import pytest

import daisypack as dp
from stubbuild import (R_ARM_ABS32, R_ARM_THM_CALL, SHT_RELA, info_blob,
                       write_stub)


def _err(tmp_path, match, **kw):
    path, _ = write_stub(tmp_path / "s.elf", **kw)
    with pytest.raises(dp.DaisypackError, match=match):
        dp.read_stub(path)


def test_good_stub_reads(tmp_path):
    path, lay = write_stub(tmp_path / "s.elf")
    st = dp.read_stub(path)
    assert st.size == lay["size"] and st.end_off == lay["size"]
    assert st.entry_off == 0
    assert st.info.abi == 1 and st.info.methods == {0, 1, 2, 4}
    assert st.info.stack == 200 and st.info.id == "synthetic"
    assert st.rel_counts == {"R_ARM_ABS32": 3, "R_ARM_THM_CALL": 1}
    assert {r.scratch for r in st.relocs} == {"", "daisypack_stack_top",
                                              "daisypack_work"}


def test_rebase(tmp_path):
    path, lay = write_stub(tmp_path / "s.elf")
    st = dp.read_stub(path)
    out = dp.rebase_stub(st, 0x90040010, {"daisypack_stack_top": 0x20020000,
                                          "daisypack_work": 0x2001F700})
    assert len(out) == st.size
    w = lambda o: struct.unpack_from("<I", out, o)[0]
    assert w(8) == 0x90040010 + lay["size"]        # header word -> header
    assert w(lay["daisypack_stack_top"]) == 0x20020000
    assert w(lay["daisypack_work"]) == 0x2001F700
    assert out[lay["call"]:lay["call"] + 4] == st.image[lay["call"]:lay["call"] + 4]
    # nothing else changed
    diff = [i for i in range(st.size) if out[i] != st.image[i]]
    assert all(any(o <= i < o + 4 for o in (8, lay["daisypack_stack_top"],
                                            lay["daisypack_work"])) for i in diff)


def test_rebase_needs_scratch(tmp_path):
    path, _ = write_stub(tmp_path / "s.elf")
    with pytest.raises(dp.DaisypackError, match="no scratch was placed"):
        dp.rebase_stub(dp.read_stub(path), 0x90040000, {})


def test_no_relocs(tmp_path):
    _err(tmp_path, r"no relocations; link it with -q", emit_relocs=False)


def test_rela_refused(tmp_path):
    _err(tmp_path, "RELA", rel_type=SHT_RELA)


def test_unknown_reloc_type_refused(tmp_path):
    _err(tmp_path, "R_ARM_THM_MOVW_ABS_NC.*does not rebase",
         extra_relocs=[(12, 47, "daisypack_entry")])   # R_ARM_THM_MOVW_ABS_NC


def test_abs32_to_undefined_refused(tmp_path):
    _err(tmp_path, "undefined symbol", extra_relocs=[(12, R_ARM_ABS32, "undef")])


def test_pcrel_to_outside_refused(tmp_path):
    _err(tmp_path, "PC-relative to something outside",
         extra_relocs=[(12, R_ARM_THM_CALL, "undef")])
    _err(tmp_path, "PC-relative to something outside",
         extra_relocs=[(12, R_ARM_THM_CALL, "daisypack_work")])


def test_reloc_outside_image_refused(tmp_path):
    _err(tmp_path, "outside the image",
         extra_relocs=[(0x1000, R_ARM_ABS32, "daisypack_entry")])


def test_unknown_absolute_symbol_refused(tmp_path):
    _err(tmp_path, "absolute symbol; only",
         scratch=("daisypack_stack_top", "daisypack_other"))


def test_scratch_symbol_nonzero_refused(tmp_path):
    _err(tmp_path, "must be 0", scratch_values={"daisypack_work": 0x2001F700})


def test_bss_refused(tmp_path):
    _err(tmp_path, "no .data or .bss", bss=16)


def test_head_checks(tmp_path):
    _err(tmp_path, "does not start with a B.N",
         head=struct.pack("<HH4sI", 0xBF00, 0, b"DPAK", 0))
    _err(tmp_path, "head magic", head=struct.pack("<HH4sI", 0xE004, 0, b"XPAK", 0))
    _err(tmp_path, "head branch lands",
         head=struct.pack("<HH4sI", 0xE000, 0, b"DPAK", 0))


def test_entry_and_end_checks(tmp_path):
    _err(tmp_path, "Thumb function at offset 0", entry_value=0)
    _err(tmp_path, "Thumb function at offset 0", entry_value=5)
    _err(tmp_path, "daisypack_end", end_delta=-4)


def test_info_checks(tmp_path):
    _err(tmp_path, "no 'DPKI' magic", info=info_blob(magic=b"XXXX"))
    _err(tmp_path, "ABI 2", info=info_blob(abi=2))
    _err(tmp_path, "claims 96 B", info=info_blob(size=96))
    # allocated info: refused (it would be outside the one loadable segment)
    _err(tmp_path, "must not be allocated|outside its loadable segment",
         info_flags=2)


# ---- the stub's .daisypack.info drives the packer

def _profile(tmp_path, stub_kw=None):
    write_stub(tmp_path / "stub.elf", **(stub_kw or {}))
    (tmp_path / "p.toml").write_text(
        'stub = "stub.elf"\nvectors = "g_pfnVectors"\n'
        '[scratch]\nmemory = "dtcm"\nplace = "top"\n'
        '[memory.dtcm]\nkind = "ram"\nstart = 0x20000000\nsize = 0x20000\n'
        '[memory.ram]\nkind = "ram"\nstart = 0x24000000\nsize = 0x80000\n'
        '[memory.nv]\nkind = "nv"\nstart = 0x90000000\nsize = 0x800000\n'
        '[region]\nstart = 0x90040000\nlimit = 0x90100000\n', encoding="utf-8")


def _plan(tmp_path, method):
    from elfbuild import Sec, write_elf
    vec = struct.pack("<II", 0x24080000, 0x24000101) + b"\0" * 0xF8
    elf = dp.read_elf(write_elf(tmp_path / "a.elf",
                                [Sec(".isr_vector", 0x24000000, vec),
                                 Sec(".text", 0x24000100, b"\x11" * 0x300)],
                                [("g_pfnVectors", 0x24000000, ".isr_vector")]))
    (tmp_path / "app.toml").write_text(
        f'profile = "p.toml"\n[defaults]\nmethod = "{method}"\n', encoding="utf-8")
    config = dp.load_config(str(tmp_path / "app.toml"), [])
    return dp.plan(elf, config, dp.load_stub(config.profile, False))


def test_scratch_from_stub_info(tmp_path):
    _profile(tmp_path, {"info": info_blob(methods=(0, 1, 2, 3, 4), stack=104,
                                          work=[0, 0, 0, 1536, 0, 0, 0, 0])})
    lay = _plan(tmp_path, "lz4")
    assert (lay.scratch.stack, lay.scratch.work) == (104, 0)
    assert lay.scratch.start == 0x20020000 - 104 and not lay.scratch.estimated
    lay = _plan(tmp_path, "deflate")
    assert lay.scratch.size == 104 + 1536 and lay.scratch.work_method == "deflate"
    rep = dp.format_report(lay)
    assert "deflate work 1,536 B" in rep and "estimate" not in rep


def test_method_not_in_stub_refused(tmp_path):
    _profile(tmp_path)                      # synthetic stub: 0, 1, 2, 4
    with pytest.raises(dp.DaisypackError,
                       match="method deflate is not decoded by stub stub.elf"):
        _plan(tmp_path, "deflate")
