"""Already-packed detection (pack refuses), the .daisypack.src provenance
record, and `daisypack unpack`.

The key property: for every layout, pack(orig) == pack(unpack(pack(orig)))
byte for byte with the same config and stub, and unpack(pack(orig)) has the
same loadable content as orig (address -> bytes by LMA and VMA, NOBITS
ranges). Everything goes through the CLI (dp.main), as a user would run it.
"""

import struct
from pathlib import Path

import pytest

import daisypack as dp
from conftest import PROFILE_DIR, ROOT
from elfbuild import Sec, write_elf
from stubbuild import info_blob, write_stub
from test_info import flip
from test_writer import (AXI, DTCM, QSPI, SYN_PROFILE, blob, nv_image,
                         parse_image, ram_app, vec, xip_app)

LIB = ROOT / "build" / "stubs" / "daisy-seed" / "daisy-seed.a"
SELFTEST = ROOT / "build" / "apps" / "selftest"
CFG_DIR = ROOT / "tests" / "apps" / "selftest"


# ---------------------------------------------------------------------------
# Helpers

def cli(capsys, *argv):
    rc = dp.main([str(a) for a in argv])
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def syn_setup(tmp_path):
    """The synthetic stub (every method, deflate included) and profile."""
    write_stub(tmp_path / "stub.elf",
               info=info_blob(methods=(0, 1, 2, 3, 4), work=[0, 0, 0, 2048, 0, 0, 0, 0]))
    (tmp_path / "p.toml").write_text(SYN_PROFILE, encoding="utf-8")


def config(tmp_path, toml, profile="p.toml", tag="a"):
    cfg = tmp_path / f"{tag}.toml"
    cfg.write_text(f'profile = "{profile}"\n{toml}\n', encoding="utf-8")
    return cfg


def content(path):
    """What an image means to the packer: {(lma, vma): bytes} of the loadable
    sections and {vma: size} of the NOBITS ones."""
    e = dp.read_elf(path)
    return ({(s.lma, s.addr): bytes(e.section_bytes(s)) for s in dp.loadable_sections(e)},
            {s.addr: s.size for s in dp.nobits_sections(e)})


def round_trip(capsys, tmp_path, app, cfg, *opts, tag="rt"):
    """pack, unpack, repack; returns (packed, unpacked, repacked) paths after
    checking the two key properties."""
    p1, u, p2 = (tmp_path / f"{tag}-{k}.elf" for k in ("p1", "u", "p2"))
    common = ["-c", cfg, "--profile-dir", PROFILE_DIR, *opts]
    rc, _o, err = cli(capsys, "pack", app, *common, "-o", p1)
    assert rc == 0, err
    rc, out, err = cli(capsys, "unpack", p1, "-o", u)
    assert rc == 0, err
    assert out.startswith("unpack     exact"), out
    assert "warning" not in out
    rc, _o, err = cli(capsys, "pack", u, *common, "-o", p2)
    assert rc == 0, err
    assert p1.read_bytes() == p2.read_bytes()
    assert content(u) == content(app)
    # the unpacked ELF carries nothing of ours, and its entry and symbols are
    # the input's
    ue, ae = dp.read_elf(u), dp.read_elf(app)
    assert not any(s.name.startswith(".daisypack") for s in ue.sections)
    assert dp.is_packed(ue) is None
    assert ue.entry == ae.entry and ue.symbols == ae.symbols
    assert [(s.type, s.paddr, s.vaddr, s.filesz, s.memsz, s.flags)
            for s in ue.segments] == \
        [(s.type, s.paddr, s.vaddr, s.filesz, s.memsz, s.flags) for s in ae.segments]
    return p1, u, p2


# ---------------------------------------------------------------------------
# Synthetic layouts

def mixed_segment_app():
    secs = [Sec(".isr_vector", QSPI, vec(0x20010000, QSPI + 0x101), group="g"),
            Sec(".text", QSPI + 0x100, blob(0x100, 8), group="g"),
            Sec(".data", DTCM, blob(0x24, 9), group="g"),
            Sec(".fast", AXI, blob(0x80, 10))]
    return secs, [("g_pfnVectors", QSPI, ".isr_vector")], ""


def deflate_app():
    secs, syms, _t = ram_app()
    return secs, syms, ('[defaults]\nmethod = "deflate"\n'
                        '[sections.".dtcm_data"]\nmethod = "stored"\n'
                        '[sections.".zbss"]\nzero = true\n')


def reserve_app():
    secs, syms, toml = xip_app()
    return secs, syms, toml + ('\n[reserve.settings]\nstart = 0x900F0000\n'
                               'size = 0x10000\n')


def regions_app():
    """Rows into three RAM regions, verify on some, a zero row, an AT> copy,
    and an app symbol beyond the vectors."""
    secs = [Sec(".isr_vector", QSPI, vec(0x20010000, QSPI + 0x101)),
            Sec(".text", QSPI + 0x100, blob(0x180, 21)),
            Sec(".data", DTCM + 0x400, blob(0x30, 22), lma=QSPI + 0x280),
            Sec(".dtcm_code", DTCM + 0x1000, blob(0x90, 23)),
            Sec(".axi_tab", AXI, blob(0x400, 24)),
            Sec(".axi_tab2", AXI + 0x400, blob(0x40, 25)),
            Sec(".bss", DTCM + 0x2000, nobits=0x80),
            Sec(".nb", AXI + 0x3000, nobits=0x100)]
    syms = [("g_pfnVectors", QSPI, ".isr_vector"), ("main", QSPI + 0x101, ".text")]
    toml = ('[sections.".axi_tab"]\nverify = true\n'
            '[sections.".dtcm_code"]\nmethod = "stored"\n'
            '[sections.".text"]\nverify = true\n'
            '[sections.".nb"]\nzero = true\n')
    return secs, syms, toml


def odd_names_app():
    """Section names a packer that went by name would trip on: '=', ',',
    '%', spaces, a newline, a tab, '$', leading dashes and a non-UTF-8 byte.
    The packer decides by LMA, so they pack; the record must round-trip
    them exactly."""
    secs = [Sec(".isr_vector", QSPI, vec(0x20010000, QSPI + 0x101)),
            Sec("zz.my$weird_ram", AXI, blob(0x200, 31)),
            Sec("Kalimba..dtcm-init", DTCM + 0x100, blob(0x40, 32), lma=QSPI + 0x100),
            Sec("a=b,c d%20e", AXI + 0x1000, blob(0x80, 33)),
            Sec("line\none\ttab", AXI + 0x2000, blob(0x60, 34)),
            Sec("bad\udcffbyte", DTCM + 0x800, blob(0x20, 35)),
            Sec("--odd_bss", DTCM + 0x4000, nobits=0x100)]
    return secs, [("g_pfnVectors", QSPI, ".isr_vector")], ""


SYNTHETIC = {"ram": ram_app, "xip": xip_app, "mixed-segment": mixed_segment_app,
             "deflate": deflate_app, "reserve": reserve_app,
             "regions": regions_app, "odd-names": odd_names_app}


@pytest.mark.parametrize("name", sorted(SYNTHETIC))
def test_round_trip_synthetic(tmp_path, capsys, name):
    syn_setup(tmp_path)
    secs, syms, toml = SYNTHETIC[name]()
    app = write_elf(tmp_path / "app.elf", secs, syms)
    round_trip(capsys, tmp_path, app, config(tmp_path, toml))


def test_odd_names_are_escaped_and_exact(tmp_path, capsys):
    syn_setup(tmp_path)
    secs, syms, toml = odd_names_app()
    app = write_elf(tmp_path / "app.elf", secs, syms)
    p1, u, _p2 = round_trip(capsys, tmp_path, app, config(tmp_path, toml))
    e = dp.read_elf(p1)
    sec = next(s for s in e.sections if s.name == dp.SRC_SECTION)
    rec = bytes(e.section_bytes(sec))
    assert rec.isascii() and b"\t" not in rec and b"\r" not in rec
    assert b"name=a%3Db%2Cc%20d%2520e " in rec
    assert b"name=line%0Aone%09tab " in rec
    assert b"name=bad%FFbyte " in rec
    assert b"name=zz.my$weird_ram " in rec and b"name=--odd_bss " in rec
    # the names come back as the same bytes
    def names(p):
        d = p.read_bytes()
        shoff, = struct.unpack_from("<I", d, 32)
        shnum, shstrndx = struct.unpack_from("<HH", d, 48)
        shs = [struct.unpack_from("<10I", d, shoff + 40 * i) for i in range(shnum)]
        so = shs[shstrndx][4]
        return [d[so + s[0]:d.index(b"\0", so + s[0])] for s in shs]
    assert names(u) == names(app)
    assert b"line\none\ttab" in names(u) and b"bad\xffbyte" in names(u)


@pytest.mark.parametrize("raw", [b"", b"plain", b"a=b", b"x,y", b"%", b"%41",
                                 b" ", b"\n\r\t", bytes(range(1, 256))])
def test_escape_round_trip(raw):
    s = dp.esc(raw)
    assert s.isascii() and all(c not in s for c in " =,\n\r\t")
    assert dp.unesc(s) == raw


def test_unescape_rejects_bad_text():
    for bad in ("%4", "%GG", "a b", "a=b"):
        with pytest.raises(dp.DaisypackError):
            dp.unesc(bad)


# ---------------------------------------------------------------------------
# Real self-test apps and the Daisy Seed library (the target cases' layouts)

def _selftest_cases():
    out = []
    for prof in ("stock-bl", "no-bl"):
        for layout in ("ram", "mixed"):
            for timing in (False, True):
                out.append((layout, prof, timing))
    return out


@pytest.mark.parametrize("layout,prof,timing", _selftest_cases())
def test_round_trip_selftest(tmp_path, capsys, layout, prof, timing):
    app = SELFTEST / f"selftest-{layout}-{prof}.elf"
    if not app.exists() or not LIB.exists():
        pytest.skip("self-test app or daisy-seed.a not built")
    opts = ["--stub-library", LIB] + (["--stub-add", "ds_timing"] if timing else [])
    p1, u, _p2 = round_trip(capsys, tmp_path, app, CFG_DIR / f"{layout}-{prof}.toml",
                            *opts)
    # the whole input file comes back, but for the meaningless file offset of
    # a NOBITS section
    a, b = app.read_bytes(), u.read_bytes()
    assert len(a) == len(b)
    diff = [i for i in range(len(a)) if a[i] != b[i]]
    ae = dp.read_elf(app)
    shoff, = struct.unpack_from("<I", a, 32)
    nob = {shoff + 40 * s.index + 16 + k for s in ae.sections
           if s.type == dp.SHT_NOBITS for k in range(4)}
    assert set(diff) <= nob


# ---------------------------------------------------------------------------
# Refusal

def _pack_ok(capsys, tmp_path, app, cfg, *opts, out="p.elf"):
    out = tmp_path / out
    rc, _o, err = cli(capsys, "pack", app, "-c", cfg, "--profile-dir", PROFILE_DIR,
                      *opts, "-o", out)
    assert rc == 0, err
    return out


def strip_sections(src, dst):
    """A copy with no section table at all: only the ELF header, program
    headers and their bytes remain meaningful."""
    d = bytearray(src.read_bytes())
    struct.pack_into("<I", d, 32, 0)            # e_shoff
    struct.pack_into("<HHH", d, 46, 40, 0, 0)   # e_shentsize, e_shnum, e_shstrndx
    dst.write_bytes(bytes(d))
    return dst


def drop_src_section(src, dst):
    """A copy without .daisypack.src (it is the last section header)."""
    d = bytearray(src.read_bytes())
    shoff, = struct.unpack_from("<I", d, 32)
    shnum, = struct.unpack_from("<H", d, 48)
    e = dp.read_elf(src)
    assert e.sections[-1].name == dp.SRC_SECTION
    struct.pack_into("<H", d, 48, shnum - 1)
    dst.write_bytes(bytes(d))
    return dst


@pytest.mark.parametrize("name", ["ram", "xip"])
@pytest.mark.parametrize("variant", ["as-is", "stripped", "dry-run"])
def test_pack_refuses_packed(tmp_path, capsys, name, variant):
    syn_setup(tmp_path)
    secs, syms, toml = SYNTHETIC[name]()
    app = write_elf(tmp_path / "app.elf", secs, syms)
    cfg = config(tmp_path, toml)
    p1 = _pack_ok(capsys, tmp_path, app, cfg)
    if variant == "stripped":
        p1 = strip_sections(p1, tmp_path / "stripped.elf")
    tail = ["--dry-run"] if variant == "dry-run" else ["-o", tmp_path / "pp.elf"]
    rc, out, err = cli(capsys, "pack", p1, "-c", cfg, "--profile-dir", PROFILE_DIR,
                       *tail)
    assert rc == 1 and out == ""
    assert f"{p1} is already daisypacked (stub at 0x" in err
    assert "'synthetic'" not in err     # a prebuilt stub has no record
    assert "`daisypack unpack` it first" in err
    assert not (tmp_path / "pp.elf").exists()
    if variant == "stripped":
        assert "valid SLI header" in err and "section" not in err.split("found:")[1]


def test_refusal_names_a_linked_stub(tmp_path, capsys):
    app = SELFTEST / "selftest-mixed-stock-bl.elf"
    if not app.exists() or not LIB.exists():
        pytest.skip("self-test app or daisy-seed.a not built")
    cfg = CFG_DIR / "mixed-stock-bl.toml"
    p1 = _pack_ok(capsys, tmp_path, app, cfg, "--stub-library", LIB)
    for args in (["-o", tmp_path / "pp.elf"], ["--dry-run"]):
        rc, _o, err = cli(capsys, "pack", p1, "-c", cfg, "--profile-dir", PROFILE_DIR,
                          "--stub-library", LIB, *args)
        assert rc == 1
        assert "already daisypacked (stub at 0x90040558, 'daisy-seed-stock-bl:" in err
    # and the all-RAM one, which used to fail on its vectors symbol instead
    app = SELFTEST / "selftest-ram-stock-bl.elf"
    cfg = CFG_DIR / "ram-stock-bl.toml"
    p1 = _pack_ok(capsys, tmp_path, app, cfg, "--stub-library", LIB, out="r.elf")
    rc, _o, err = cli(capsys, "pack", p1, "-c", cfg, "--profile-dir", PROFILE_DIR,
                      "--stub-library", LIB, "--dry-run")
    assert rc == 1 and "already daisypacked (stub at 0x90040008" in err
    assert "g_pfnVectors" not in err


def test_no_false_positives(tmp_path):
    plain = []
    for name, fn in SYNTHETIC.items():
        secs, syms, _t = fn()
        plain.append(write_elf(tmp_path / f"{name}.elf", secs, syms))
    plain += sorted(SELFTEST.glob("selftest-*.elf"))
    # an app whose own vector happens to point at bytes that look like a
    # stub head, with a header pointer to garbage
    head = struct.pack("<HH4sI", 0xE004, 0, b"DPAK", QSPI + 0x200)
    secs = [Sec(".isr_vector", QSPI, vec(0x20010000, QSPI + 0x101)),
            Sec(".text", QSPI + 0x100, head + blob(0x1F4, 3))]
    plain.append(write_elf(tmp_path / "lookalike.elf", secs,
                           [("g_pfnVectors", QSPI, ".isr_vector")], entry=QSPI + 0x101))
    for p in plain:
        assert dp.is_packed(dp.read_elf(p)) is None, p
    # and stripped copies of them
    for p in plain:
        s = strip_sections(p, tmp_path / "s.elf")
        assert dp.is_packed(dp.read_elf(s)) is None, p


def test_nothing_to_load_output_is_not_packed(tmp_path, capsys):
    secs = [Sec(".isr_vector", QSPI, vec(0x20010000, QSPI + 0x101)),
            Sec(".text", QSPI + 0x100, blob(0x300, 11))]
    app = write_elf(tmp_path / "app.elf", secs, [("g_pfnVectors", QSPI, ".isr_vector")])
    cfg = config(tmp_path, "", profile="daisy-seed-stock-bl")
    out = _pack_ok(capsys, tmp_path, app, cfg)
    assert out.read_bytes() == app.read_bytes()
    assert dp.is_packed(dp.read_elf(out)) is None
    assert b".daisypack.src" not in out.read_bytes()
    # packing it again is fine (it is the app), and unpacking it is refused
    _pack_ok(capsys, tmp_path, out, cfg, out="again.elf")
    rc, _o, err = cli(capsys, "unpack", out, "-o", tmp_path / "u.elf")
    assert rc == 1 and "not a daisypacked image" in err


# ---------------------------------------------------------------------------
# Best effort, corruption, info

@pytest.mark.parametrize("name", ["ram", "xip", "regions"])
@pytest.mark.parametrize("how", ["no-src", "stripped"])
def test_best_effort_unpack(tmp_path, capsys, name, how):
    syn_setup(tmp_path)
    secs, syms, toml = SYNTHETIC[name]()
    app = write_elf(tmp_path / "app.elf", secs, syms)
    p1 = _pack_ok(capsys, tmp_path, app, config(tmp_path, toml))
    q = (drop_src_section if how == "no-src" else strip_sections)(
        p1, tmp_path / "q.elf")
    u = tmp_path / "u.elf"
    rc, out, err = cli(capsys, "unpack", q, "-o", u)
    assert rc == 0, err
    assert out.startswith("unpack     best effort")
    assert "warning    best effort" in out and "a repack may differ" in out
    assert dp.is_packed(dp.read_elf(u)) is None
    # every byte the stub would load or leave in place is there, by LMA, and
    # the zero rows come back as NOBITS
    ue = dp.read_elf(u)
    got = {}
    for s in dp.loadable_sections(ue):
        for i, b in enumerate(ue.section_bytes(s)):
            got[s.lma + i] = b
    ae = dp.read_elf(app)
    conf = dp.load_config(tmp_path / "a.toml", [PROFILE_DIR])
    lay = dp.plan(ae, conf, dp.resolve_stub(conf, ae))
    for s in dp.loadable_sections(ae):
        data = bytes(ae.section_bytes(s))
        if s.lma == lay.app_vectors:
            data = data[:4] + struct.pack("<I", lay.app_reset) + data[8:]
        assert all(got.get(s.lma + i) == data[i] for i in range(len(data))), s.name
    zero = {(r.lma, r.size) for r in lay.rows if r.method == "zero"}
    assert {(s.addr, s.size) for s in dp.nobits_sections(ue)} == zero
    assert ue.entry == lay.app_reset
    if how == "no-src":
        assert ue.symbols.get("g_pfnVectors") == lay.app_vectors
    # info says so
    rc, out, _e = cli(capsys, "info", q)
    assert rc == 0 and "unpack     best effort only" in out


def test_info_says_exact(tmp_path, capsys):
    syn_setup(tmp_path)
    secs, syms, toml = xip_app()
    app = write_elf(tmp_path / "app.elf", secs, syms)
    p1 = _pack_ok(capsys, tmp_path, app, config(tmp_path, toml))
    rc, out, _e = cli(capsys, "info", p1)
    assert rc == 0 and "unpack     exact (.daisypack.src present)" in out


def test_unpack_rejects_crc_corruption(tmp_path, capsys):
    syn_setup(tmp_path)
    secs, syms, toml = ram_app()
    app = write_elf(tmp_path / "app.elf", secs, syms)
    p1 = _pack_ok(capsys, tmp_path, app, config(tmp_path, toml))
    img = nv_image(p1, QSPI)
    _h, _hd, rows, _t = parse_image(img, QSPI)
    payload = next(r for r in rows if r[4] in (1, 2))
    flip(p1, payload[2] + payload[3] // 2)
    u = tmp_path / "u.elf"
    rc, _o, err = cli(capsys, "unpack", p1, "-o", u)
    assert rc == 1 and "fails its checks" in err
    assert not u.exists()
    rc, out, _e = cli(capsys, "info", p1)
    assert rc == 1 and "unpack     no: the checks above failed" in out


def test_unpack_rejects_plain_app(tmp_path, capsys):
    secs, syms, _t = xip_app()
    app = write_elf(tmp_path / "app.elf", secs, syms)
    rc, _o, err = cli(capsys, "unpack", app, "-o", tmp_path / "u.elf")
    assert rc == 1 and "not a daisypacked image" in err
