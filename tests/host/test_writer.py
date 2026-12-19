"""Tests for the output ELF writer: structure, 0xFF gap fill, CRCs, a
reference unpack of the payloads, determinism, and (if the template stub is
built) an end-to-end run of the packed output in the emulator.

Everything about the output is checked from its own bytes: the PT_LOADs, the
stub head and the SLI header are parsed here, not taken from the planner.
"""

import os
import random
import struct
import zlib
from pathlib import Path

import pytest

import daisypack as dp
from conftest import PROFILE_DIR
from elfbuild import Sec, write_elf
from stubbuild import write_stub

ROOT = Path(__file__).resolve().parents[2]
AXI = 0x24000000
DTCM = 0x20000000
QSPI = 0x90040000

SYN_PROFILE = (
    'stub = "stub.elf"\nvectors = "g_pfnVectors"\n[scratch]\nmemory = "dtcm"\n'
    'place = "top"\n'
    '[memory.dtcm]\nkind = "ram"\nstart = 0x20000000\nsize = 0x20000\n'
    '[memory.ram]\nkind = "ram"\nstart = 0x24000000\nsize = 0x80000\n'
    '[memory.nv]\nkind = "nv"\nstart = 0x90000000\nsize = 0x800000\n'
    '[region]\nstart = 0x90040000\nlimit = 0x90100000\n')


def vec(sp, reset, n=0x100):
    return struct.pack("<II", sp, reset) + bytes((i * 13 + 7) & 255
                                                 for i in range(n - 8))


def blob(n, seed):
    rnd = random.Random(seed)
    out = bytearray()
    while len(out) < n:
        if rnd.random() < 0.5:
            out += bytes(rnd.randrange(256) for _ in range(rnd.randrange(8, 64)))
        else:
            out += bytes([rnd.randrange(256)]) * rnd.randrange(8, 64)
    return bytes(out[:n])


def ram_app():
    """All-RAM app: synthesised vector. Two payload rows and a zero row."""
    secs = [Sec(".isr_vector", AXI, vec(0x24080000, AXI + 0x101)),
            Sec(".text", AXI + 0x100, blob(0x733, 1)),
            Sec(".dtcm_data", DTCM + 0x100, blob(0x45, 2)),
            Sec(".bss", DTCM + 0x1000, nobits=0x200),
            Sec(".zbss", DTCM + 0x2000, nobits=0x123)]
    syms = [("g_pfnVectors", AXI, ".isr_vector")]
    toml = ('[sections.".dtcm_data"]\nmethod = "stored"\nverify = true\n'
            '[sections.".zbss"]\nzero = true\n')
    return secs, syms, toml


def xip_app():
    """XIP app with a hole, an odd end, and a .data copied by the app (AT>),
    plus RAM-LMA rows: patched vector."""
    secs = [Sec(".isr_vector", QSPI, vec(0x20010000, QSPI + 0x101)),
            Sec(".text", QSPI + 0x200, blob(0x200, 3)),       # 0x100 hole
            Sec(".rodata", QSPI + 0x400, blob(0x13, 4)),      # odd end
            Sec(".data", DTCM, blob(0x40, 5), lma=QSPI + 0x414),
            Sec(".itcm", AXI + 0x1000, blob(0x300, 6)),
            Sec(".ram2", AXI + 0x2000, blob(0x81, 7))]
    syms = [("g_pfnVectors", QSPI, ".isr_vector")]
    toml = '[sections.".isr_vector"]\nverify = true\n'
    return secs, syms, toml


def pack(tmp_path, secs, syms, toml, profile_text=None, profile=None, tag="a"):
    """Pack with the synthetic stub (default) or a given profile; returns
    (input path, output path, layout)."""
    if profile is None:
        write_stub(tmp_path / "stub.elf")
        (tmp_path / "p.toml").write_text(profile_text or SYN_PROFILE,
                                         encoding="utf-8")
        profile = "p.toml"
    elf = write_elf(tmp_path / f"{tag}.elf", secs, syms)
    cfg = tmp_path / f"{tag}.toml"
    cfg.write_text(f'profile = "{profile}"\n{toml}\n', encoding="utf-8")
    config = dp.load_config(cfg, [PROFILE_DIR])
    e = dp.read_elf(elf)
    lay = dp.plan(e, config, dp.resolve_stub(config, e, None, False))
    out = tmp_path / f"{tag}-out.elf"
    dp.write_output(out, dp.build_output(e, lay))
    return elf, out, lay


# ---------------------------------------------------------------------------
# Independent readers

def raw_elf(path):
    d = path.read_bytes()
    (entry, phoff, shoff) = struct.unpack_from("<III", d, 24)
    phnum, = struct.unpack_from("<H", d, 44)
    shnum, shstrndx = struct.unpack_from("<HH", d, 48)
    phs = [struct.unpack_from("<8I", d, phoff + 32 * i) for i in range(phnum)]
    shs = [struct.unpack_from("<10I", d, shoff + 40 * i) for i in range(shnum)]
    so = shs[shstrndx][4]
    names = [d[so + s[0]:d.index(b"\0", so + s[0])].decode() for s in shs]
    return d, entry, phs, shs, names


def loads(path):
    """{paddr: bytes} of every PT_LOAD with file bytes."""
    d, _e, phs, _s, _n = raw_elf(path)
    return [(p[3], d[p[1]:p[1] + p[4]]) for p in phs if p[0] == 1 and p[4]]


def nv_image(path, base):
    """The contiguous bytes from `base` covered by the output's PT_LOADs."""
    segs = sorted(loads(path))
    img = bytearray()
    for pa, data in segs:
        if pa < base:
            continue
        assert pa == base + len(img), f"PT_LOAD gap or overlap at {pa:#x}"
        img += data
    return bytes(img)


def parse_image(img, base):
    entry, = struct.unpack_from("<I", img, 4)
    assert entry & 1
    a = (entry & ~1) - base
    assert img[a + 4:a + 8] == b"DPAK"
    hdr_addr, = struct.unpack_from("<I", img, a + 8)
    h = struct.unpack_from(dp.HEADER_FMT, img, hdr_addr - base)
    keys = ("magic version header_size app_vectors app_reset flags seg_count "
            "seg_size image_size image_crc table_crc").split()
    h = dict(zip(keys, h))
    t0 = hdr_addr - base + h["header_size"]
    rows = [struct.unpack_from(dp.ROW_FMT, img, t0 + i * h["seg_size"])
            for i in range(h["seg_count"])]
    return hdr_addr, h, rows, t0


def input_lma_bytes(path, lma, size):
    """Bytes at [lma, lma+size) per the input's PT_LOADs (paddr), from the
    test's own reader. A merged row may span adjacent PT_LOADs."""
    out = bytearray()
    for pa, data in sorted(loads(path)):
        want = lma + len(out)
        if pa <= want < pa + len(data):
            out += data[want - pa:want - pa + size - len(out)]
    assert len(out) == size, f"{lma:#x} not in input PT_LOADs"
    return bytes(out)


# ---------------------------------------------------------------------------
# Structure

@pytest.mark.parametrize("app", ["ram", "xip"])
def test_structure(tmp_path, app):
    secs, syms, toml = ram_app() if app == "ram" else xip_app()
    inp, out, lay = pack(tmp_path, secs, syms, toml)
    _, _, iphs, ishs, inames = raw_elf(inp)
    d, entry, phs, shs, names = raw_elf(out)
    e = dp.read_elf(out)                     # the packer re-reads its output
    assert entry == e.entry == lay.vector_words[1]
    assert entry == (lay.stub_start + lay.stub.entry_off) | 1
    assert names[:len(inames)] == inames     # order and indices kept
    added = names[len(inames):]
    # the provenance record (not loaded) always comes last
    assert added[-1] == ".daisypack.src" and shs[-1][2] == 0
    added = added[:-1]
    assert added[-1] == ".daisypack"
    if app == "ram":
        assert added == [".daisypack.vector", ".daisypack"]
    else:
        # hole after the vectors, 1 B after .rodata, pad before the stub
        assert added == [".daisypack.fill.0", ".daisypack.fill.1",
                         ".daisypack.fill.2", ".daisypack"]
    ram_names = {n for r in lay.rows if r.method in dp.COMPRESSORS for n in r.names}
    for i, n in enumerate(inames):
        old, new = ishs[i], shs[i]
        if n in ram_names:
            assert new[1] == dp.SHT_NOBITS
            assert (new[0], new[2], new[3], new[5]) == (old[0], old[2], old[3], old[5])
        elif i and n != ".shstrtab":
            assert new[1:4] == old[1:4] and new[5:] == old[5:], n
            if old[1] not in (dp.SHT_NOBITS, 0) and n != ".shstrtab":
                ob = inp.read_bytes()[old[4]:old[4] + old[5]]
                nb = d[new[4]:new[4] + new[5]]
                if not (n == ".isr_vector" and app == "xip"):
                    assert ob == nb, n
    # symbols survive unchanged
    assert e.symbols == dp.read_elf(inp).symbols
    dsec = e.sections[names.index(".daisypack")]
    assert dsec.addr == lay.stub_start
    assert dsec.addr + dsec.size == lay.image_end
    assert dsec.flags == dp.SHF_ALLOC | dp.SHF_EXECINSTR


@pytest.mark.parametrize("app", ["ram", "xip"])
def test_loads_cover_image_and_fill(tmp_path, app):
    secs, syms, toml = ram_app() if app == "ram" else xip_app()
    inp, out, lay = pack(tmp_path, secs, syms, toml)
    img = nv_image(out, QSPI)                 # asserts contiguity
    assert len(img) == lay.image_end - QSPI
    for pa, data in loads(out):               # nothing outside the image span
        assert QSPI <= pa and pa + len(data) <= lay.image_end
    _d, _e, phs, _s, _n = raw_elf(out)
    for p in phs:
        assert p[4] == p[5]                   # no memsz-only (RAM) parts
    # section bytes (objcopy -O binary view): ALLOC PROGBITS by LMA, no holes
    pk = lay.packed
    if app == "xip":
        assert img[0x100:0x200] == b"\xFF" * 0x100       # hole between XIP
        assert img[0x413] == 0xFF                        # odd end pad
        xip_end = 0x414 + 0x40                           # .data's LMA end
        assert img[xip_end:lay.stub_start - QSPI] == b"\xFF" * (
            lay.stub_start - QSPI - xip_end)
        # word 1 patched, word 0 kept
        assert struct.unpack_from("<II", img, 0) == (0x20010000, lay.vector_words[1])
        # .data stored in place (AT>): its PT_LOAD keeps VMA != LMA
        dseg = [p for p in phs if p[0] == 1 and p[3] == QSPI + 0x414]
        assert dseg and dseg[0][2] == DTCM
    else:
        assert struct.unpack_from("<II", img, 0) == lay.vector_words
    fills = sum(1 for i in range(len(img)) if img[i] == 0xFF
                and not any(s.lma <= QSPI + i < s.lma + s.size for s in lay.xip_secs))
    assert pk.fill <= fills


def test_mixed_input_segment_is_split(tmp_path):
    """One input PT_LOAD holding XIP sections and an AT> .data (VMA in RAM,
    LMA in flash): the output splits it by VMA - LMA, keeps every byte, and
    a separate RAM-LMA section's segment is dropped."""
    secs = [Sec(".isr_vector", QSPI, vec(0x20010000, QSPI + 0x101), group="g"),
            Sec(".text", QSPI + 0x100, blob(0x100, 8), group="g"),
            Sec(".data", DTCM, blob(0x24, 9), group="g"),
            Sec(".fast", AXI, blob(0x80, 10))]
    syms = [("g_pfnVectors", QSPI, ".isr_vector")]
    inp, out, lay = pack(tmp_path, secs, syms, "")
    _d, _e, phs, _s, _n = raw_elf(out)
    pl = [(p[2], p[3], p[4]) for p in phs if p[0] == 1]
    assert pl[0] == (QSPI, QSPI, 0x200)
    assert pl[1] == (DTCM, QSPI + 0x200, 0x24)
    assert all(not (AXI <= va < AXI + 0x80000) for va, _pa, _n in pl)
    img = nv_image(out, QSPI)
    assert img[0x200:0x224] == input_lma_bytes(inp, QSPI + 0x200, 0x24)
    assert img[8:0x200] == input_lma_bytes(inp, QSPI + 8, 0x1F8)
    assert [r.names for r in lay.rows] == [[".fast"]]


def test_objcopy_view_has_no_holes(tmp_path):
    secs, syms, toml = xip_app()
    _inp, out, lay = pack(tmp_path, secs, syms, toml)
    d, _e, phs, shs, names = raw_elf(out)
    # emulate objcopy -O binary: ALLOC non-NOBITS sections, placed by LMA
    lma_of = {}
    for s in shs:
        if s[2] & dp.SHF_ALLOC and s[1] != dp.SHT_NOBITS and s[5]:
            for p in phs:
                if p[0] == 1 and p[1] <= s[4] and s[4] + s[5] <= p[1] + p[4]:
                    lma_of[s[4]] = p[3] + s[4] - p[1]
    spans = sorted((lma_of[s[4]], lma_of[s[4]] + s[5]) for s in shs
                   if s[4] in lma_of and s[2] & dp.SHF_ALLOC and s[1] != dp.SHT_NOBITS
                   and s[5])
    pos = QSPI
    for a, b in spans:
        assert a == pos, f"hole at {pos:#x}"
        pos = b
    assert pos == lay.image_end


# ---------------------------------------------------------------------------
# Header and CRCs, recomputed from the output bytes

@pytest.mark.parametrize("app", ["ram", "xip"])
def test_header_and_crcs(tmp_path, app):
    secs, syms, toml = ram_app() if app == "ram" else xip_app()
    inp, out, lay = pack(tmp_path, secs, syms, toml)
    img = nv_image(out, QSPI)
    hdr_addr, h, rows, t0 = parse_image(img, QSPI)
    assert hdr_addr == lay.header_addr
    assert (h["magic"], h["version"], h["header_size"], h["seg_size"],
            h["flags"]) == (b"SLI1", 1, 36, 24, 0)
    assert h["image_size"] == len(img)
    assert h["seg_count"] == len(lay.rows)
    if app == "ram":
        assert (h["app_vectors"], h["app_reset"]) == (AXI, AXI + 0x101)
    else:
        assert (h["app_vectors"], h["app_reset"]) == (QSPI, QSPI + 0x101)

    # image_crc: whole span with both CRC fields 0
    z = bytearray(img)
    o = hdr_addr - QSPI
    z[o + 28:o + 36] = bytes(8)
    assert zlib.crc32(z) == h["image_crc"]
    # table_crc: header with table_crc 0 (image_crc filled) + table
    hb = bytearray(img[o:o + 36])
    hb[32:36] = bytes(4)
    table = img[t0:t0 + 24 * len(rows)]
    assert zlib.crc32(table, zlib.crc32(hb)) == h["table_crc"]
    assert (h["image_crc"], h["table_crc"]) == (lay.packed.image_crc,
                                                lay.packed.table_crc)

    for lma, size, src, src_size, method, flags, res, crc in rows:
        assert res == 0
        if method == dp.METHOD_ZERO:
            want = bytes(size)
            assert src_size == 0
        elif method == dp.METHOD_IN_PLACE:
            want = img[lma - QSPI:lma - QSPI + size]   # as flashed (patched)
            assert src == lma
        else:
            want = input_lma_bytes(inp, lma, size)
            # reference unpack of the payload as it sits in the output
            payload = img[src - QSPI:src - QSPI + src_size]
            assert dp.unpack_row(method, payload, size) == want
        assert crc == zlib.crc32(want), hex(lma)
        verify = any(r.verify for r in lay.rows if r.lma == lma)
        assert flags == (dp.ROW_FLAG_VERIFY if verify else 0)
    if app == "ram":
        assert any(f for *_x, f, _r, _c in rows)        # .dtcm_data verify
        assert dp.METHOD_ZERO in [r[4] for r in rows]
    else:
        (xr,) = [r for r in rows if r[4] == dp.METHOD_IN_PLACE]
        assert xr[0] == QSPI and xr[5] == dp.ROW_FLAG_VERIFY


def test_report_has_image_line(tmp_path):
    secs, syms, toml = xip_app()
    _inp, _out, lay = pack(tmp_path, secs, syms, toml)
    rep = dp.format_report(lay)
    pk = lay.packed
    assert (f"image      0x90040000 .. {dp.hexa(lay.image_end)}   "
            f"{dp.num(pk.size)} B  image_crc 0x{pk.image_crc:08X}  "
            f"table_crc 0x{pk.table_crc:08X}  fill 0xFF {dp.num(pk.fill)} B") in rep
    assert pk.fill >= 0x100


def test_dry_run_without_stub_reports_no_crcs(tmp_path):
    secs, syms, toml = ram_app()
    elf = write_elf(tmp_path / "a.elf", secs, syms)
    cfg = tmp_path / "a.toml"
    cfg.write_text(f'profile = "daisy-seed-stock-bl"\n{toml}\n', encoding="utf-8")
    config = dp.load_config(cfg, [PROFILE_DIR])
    e = dp.read_elf(elf)
    stub = dp.resolve_stub(config, e, None, True)
    if stub.present:
        pytest.skip("board stub is built")
    lay = dp.plan(e, config, stub)
    assert lay.packed is None
    assert "CRCs not computed (stub not built)" in dp.format_report(lay)


def test_deterministic(tmp_path):
    secs, syms, toml = xip_app()
    _i, out1, _l = pack(tmp_path, secs, syms, toml, tag="a")
    _i, out2, _l = pack(tmp_path, secs, syms, toml, tag="b")
    assert out1.read_bytes() == out2.read_bytes()


def test_write_error_is_clean(tmp_path):
    with pytest.raises(dp.DaisypackError, match="cannot write"):
        dp.write_output(tmp_path / "no" / "such" / "dir.elf", b"x")


# ---------------------------------------------------------------------------
# End to end: the real template stub, only the output's PT_LOAD bytes

def _template_profile(tmp_path):
    elf, _ref = __import__("stubemu").require_stub(ROOT)
    (tmp_path / "tpl.toml").write_text(
        'extends = "daisy-seed-stock-bl"\n'
        f'stub = "{elf.as_posix()}"\n', encoding="utf-8")
    return "tpl.toml"


def _run_packed(out, inp, lay, stop, sp):
    stubemu = pytest.importorskip("stubemu")
    from unicorn.arm_const import UC_ARM_REG_SP
    emu = stubemu.Emu.get()
    for pa, data in loads(out):
        emu.uc.mem_write(pa, data)
    base = lay.region_start
    sp0, entry = struct.unpack("<II", bytes(emu.uc.mem_read(base, 8)))
    got = emu.run(entry, {"app": stop & ~1})
    assert got == "app", "stub did not reach the app"
    assert emu.uc.reg_read(UC_ARM_REG_SP) == sp
    assert struct.unpack("<I", bytes(emu.uc.mem_read(stubemu.VTOR, 4)))[0] \
        == lay.app_vectors
    # every row's bytes exist at its LMA, as in the input
    ie = dp.read_elf(inp)
    secs = {s.name: s for s in dp.loadable_sections(ie)}
    for r in lay.rows:
        got = bytes(emu.uc.mem_read(r.lma, r.size))
        if r.method == "zero":
            assert got == bytes(r.size), r.names
        elif r.method != "xip":
            want = b"".join(ie.section_bytes(secs[n]) for n in r.names)
            assert got == want, r.names
    return emu


def test_e2e_synthesised(tmp_path):
    pytest.importorskip("unicorn")
    prof = _template_profile(tmp_path)
    secs, syms, _toml = ram_app()
    toml = ('[sections.".dtcm_data"]\nmethod = "stored"\nverify = true\n'
            '[sections.".zbss"]\nzero = true\n')
    inp, out, lay = pack(tmp_path, secs, syms, toml, profile=prof)
    assert lay.vector_kind == "synthesised"
    _run_packed(out, inp, lay, AXI + 0x101, 0x24080000)


def test_e2e_patched(tmp_path):
    pytest.importorskip("unicorn")
    prof = _template_profile(tmp_path)
    secs, syms, toml = xip_app()
    inp, out, lay = pack(tmp_path, secs, syms, toml, profile=prof)
    assert lay.vector_kind == "patched"
    _run_packed(out, inp, lay, QSPI + 0x101, 0x20010000)


@pytest.mark.skipif(not os.environ.get("DAISYPACK_TEST_ELF"),
                    reason="DAISYPACK_TEST_ELF unset")
def test_e2e_external_elf(tmp_path):
    pytest.importorskip("unicorn")
    prof = _template_profile(tmp_path)
    cfg = tmp_path / "app.toml"
    cfg.write_text(f'profile = "{prof}"\n', encoding="utf-8")
    config = dp.load_config(cfg, [PROFILE_DIR])
    inp = Path(os.environ["DAISYPACK_TEST_ELF"])
    ie = dp.read_elf(inp)
    lay = dp.plan(ie, config, dp.load_stub(config.profile, False))
    out = tmp_path / "ext-out.elf"
    dp.write_output(out, dp.build_output(ie, lay))
    vsec = next(s for s in ie.sections if s.addr <= lay.app_vectors < s.addr + s.size
                and s.size)
    sp, = struct.unpack_from("<I", ie.data, vsec.offset + lay.app_vectors - vsec.addr)
    # (no capsys here: faulthandler needs a real stderr when the shared
    # emulator is first created; run with -s to see the report)
    print("\n" + dp.format_report(lay))
    _run_packed(out, inp, lay, lay.app_reset, sp)
