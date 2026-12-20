"""Tests for the pure parts of the hardware test runner (tests/target/
run_target.py): the Intel HEX writer, case enumeration, the table_crc
corruption for the failure-path case, -r32 output parsing, the verdict, and
the dry-run command list. Nothing here touches a board or runs a program.
"""

import struct
import subprocess
import sys
from pathlib import Path

import pytest

import daisypack as dp
from test_writer import pack, ram_app

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "target"))
import run_target as rt  # noqa: E402


# ---------------------------------------------------------------------------
# Intel HEX, checked with an independent parser

def parse_ihex(text):
    """{address: byte} from Intel HEX; checks every record's checksum."""
    mem, upper, ended = {}, 0, False
    for line in text.splitlines():
        assert line.startswith(":") and not ended
        rec = bytes.fromhex(line[1:])
        assert sum(rec) & 0xFF == 0, f"bad checksum: {line}"
        n, off, typ = rec[0], (rec[1] << 8) | rec[2], rec[3]
        data = rec[4:-1]
        assert len(data) == n
        if typ == 0:
            for i, b in enumerate(data):
                a = (upper << 16) + off + i
                assert a not in mem
                mem[a] = b
        elif typ == 4:
            upper = struct.unpack(">H", data)[0]
        elif typ == 1:
            ended = True
        else:
            raise AssertionError(f"unexpected record type {typ}")
    assert ended
    return mem


def test_ihex_round_trip():
    segs = [(0x0800FFF5, bytes(range(256)) * 3),        # crosses 64 KiB
            (0x90040000, b"\xAA" * 33),                  # far, odd length
            (0x08000000, b"\x01\x02\x03")]               # out of order
    text = rt.ihex(segs)
    mem = parse_ihex(text)
    want = {a + i: b for a, d in segs for i, b in enumerate(d)}
    assert mem == want
    assert text.endswith(":00000001FF\r\n")
    assert all(len(ln) <= 1 + 2 * (5 + 16) for ln in text.splitlines())


def test_ihex_empty_is_eof_only():
    assert rt.ihex([]) == ":00000001FF\r\n"


def test_write_hex_from_packed(tmp_path):
    secs, syms, toml = ram_app()
    _inp, out, lay = pack(tmp_path, secs, syms, toml)
    hx = tmp_path / "o.hex"
    rt.write_hex(out, hx, (0x90000000, 0x90800000))
    mem = parse_ihex(hx.read_text(encoding="ascii"))
    e = dp.read_elf(out)
    want = {}
    for s in e.segments:
        if s.type == dp.PT_LOAD and s.filesz:
            for i in range(s.filesz):
                want[s.paddr + i] = e.data[s.offset + i]
    assert mem == want
    assert min(mem) == lay.region_start
    assert max(mem) + 1 == lay.image_end


def test_write_hex_outside_region(tmp_path):
    secs, syms, toml = ram_app()
    _inp, out, _lay = pack(tmp_path, secs, syms, toml)
    with pytest.raises(rt.RunnerError, match="outside the profile region"):
        rt.write_hex(out, tmp_path / "o.hex", rt.PROFILES["no-bl"].region)


# ---------------------------------------------------------------------------
# Cases

def test_cases():
    cases = rt.all_cases()
    names = [c.name for c in cases]
    assert len(names) == len(set(names)) == 28
    for prof in ("stock-bl", "no-bl"):
        assert f"quiesce-{prof}" in names
        assert f"sdram-{prof}" in names and f"sdram-reinit-{prof}" in names
        assert f"deflate-{prof}" in names and f"deflate-bit-{prof}" in names
        for layout in ("ram", "mixed"):
            for t in ("", "-timing"):
                assert f"{layout}-{prof}{t}" in names
            assert f"simlc-{layout}-{prof}" in names
        assert f"regions-{prof}" in names
        assert f"badcrc-{prof}" in names
    # the negative control is no-bl only
    assert "nomaint-ram-no-bl" in names and "nomaint-mixed-no-bl" in names
    assert not [n for n in names if n.startswith("nomaint") and n.endswith("stock-bl")]
    # no-bl first, so the bootloader is written once and stays
    profs = [c.profile for c in cases]
    assert profs == sorted(profs, key=rt.PROFILE_ORDER.index)
    c = next(c for c in cases if c.name == "mixed-stock-bl-timing")
    assert c.stub == ("build/stubs/daisy-seed/daisy-seed-stock-bl-timing/"
                      "daisy-seed-stock-bl-timing.elf")
    assert c.app == "build/apps/selftest/selftest-mixed-stock-bl.elf"
    assert c.config == "tests/apps/selftest/mixed-stock-bl.toml"
    assert c.packed == "build/target/mixed-stock-bl-timing.elf"
    bad = next(c for c in cases if c.name == "badcrc-no-bl")
    assert bad.expect == "table_crc" and bad.variant == "daisy-seed-no-bl"
    reg = next(c for c in cases if c.name == "regions-stock-bl")
    assert reg.variant == "daisy-seed-stock-bl" and reg.layout == "regions"
    assert reg.app == "build/apps/selftest/selftest-regions-stock-bl.elf"
    assert reg.config == "tests/apps/selftest/regions-stock-bl.toml"
    # every case's app and config exist in the repo, and its prebuilt variant
    # is named in variants.mk
    mk = (ROOT / "src/stubs/daisy-seed/variants.mk").read_text(encoding="utf-8")
    for c in cases:
        assert (ROOT / c.config).is_file(), c.config
        assert f"COMPS_{c.variant} :=" in mk, c.variant


def test_case_stub_components_match_variants_mk():
    """A case's linked stub (profile components, plus `add`, less `remove`)
    (plus the `needs`: components that arrive by a RAM range's `requires`,
    not by `add`) is meant to have the component set of its ld variant."""
    import stubvariants as sv
    ld = {n: set(comps) for n, comps, _ in sv.variants()}
    base = {"no-bl": {"ds_d2sram_clock", "ds_boot_info", "ds_fpu_enable",
                      "ds_fail_blink", "ds_cache_handoff"},
            "stock-bl": {"ds_d2sram_clock", "ds_fail_dfu", "ds_cache_handoff"}}
    for c in rt.all_cases():
        assert not set(c.needs) & set(c.add), c.name
        linked = {x for x in (base[c.profile] | set(c.add) | set(c.needs))
                  if x.startswith("ds_")} - set(c.remove)
        want = {x for x in ld[c.variant] if x.startswith("ds_")}
        # the deflate decoder is in the variants of the deflate cases only
        assert (rt.DEFLATE in c.needs) == ("dec_deflate_tab" in ld[c.variant]), c.name
        assert (rt.DEFLATE_BIT in c.needs) == ("dec_deflate" in ld[c.variant]), c.name
        # helpers (ds_bkp, ds_cache_util, ds_ccr_now) are pulled in by symbol
        # in a linked stub, and the variant lists them
        helpers = {"ds_bkp", "ds_cache_util", "ds_ccr_now"}
        assert linked == want - helpers, c.name
    nm = next(c for c in rt.all_cases() if c.name == "nomaint-ram-no-bl")
    assert nm.expect == "no_pass" and "--unsafe-no-cache-maintenance" in nm.flags
    assert next(c for c in rt.all_cases() if c.name == "nomaint-mixed-no-bl").expect == "pass"


def test_stub_args():
    cases = {c.name: c for c in rt.all_cases()}
    nm = cases["nomaint-ram-no-bl"]
    args, f = rt.stub_args(nm, [])
    assert f == rt.STUB_LIBRARY
    assert args == ["--stub-library", rt.STUB_LIBRARY,
                    "--stub-add", "ds_nomaint", "--stub-add", "ds_timing",
                    "--stub-add", "ds_sim_launcher_caches",
                    "--stub-remove", "ds_cache_handoff", "--stub-remove", "ds_ccr_now",
                    "--unsafe-no-cache-maintenance"]
    args, f = rt.stub_args(nm, ["--stub-table"])
    assert args[-1] == "--stub-table"
    args, f = rt.stub_args(nm, False)
    assert args == ["--stub", "build/stubs/daisy-seed/daisy-seed-no-bl-simlc-nomaint/"
                    "daisy-seed-no-bl-simlc-nomaint.elf"]
    assert rt.stub_args(cases["regions-no-bl"], [])[0] == \
        ["--stub-library", rt.STUB_LIBRARY]


def test_deflate_cases():
    cases = {c.name: c for c in rt.all_cases()}
    for prof in ("no-bl", "stock-bl"):
        c = cases[f"deflate-{prof}"]
        assert c.layout == "deflate" and c.variant == f"daisy-seed-{prof}-deflate"
        assert c.needs == ("dec_deflate_tab",) and c.add == ()
        assert c.app == f"build/apps/selftest/selftest-deflate-{prof}.elf"
        assert c.config == f"tests/apps/selftest/deflate-{prof}.toml"
    table = ["--stub-table", "--stub-all-decoders", "--stub-ld-order"]
    # glue mode links the decoder because the rows use it, with nothing said
    assert rt.stub_args(cases["deflate-no-bl"], [])[0] == \
        ["--stub-library", rt.STUB_LIBRARY]
    # table mode (every decoder of the library): the deflate cases keep it, and
    # every other case leaves it out, as its prebuilt variant does
    assert "dec_deflate_tab" not in rt.stub_args(cases["deflate-no-bl"], table)[0]
    for name in ("ram-no-bl", "sdram-stock-bl", "regions-no-bl"):
        a = rt.stub_args(cases[name], table)[0]
        assert a[a.index("--stub-remove") + 1] == "dec_deflate_tab", name
        assert "--stub-remove" not in rt.stub_args(cases[name], [])[0]
        assert "dec_deflate" not in rt.stub_args(cases[name], table)[0]


def test_deflate_bit_cases():
    cases = {c.name: c for c in rt.all_cases()}
    table = ["--stub-table", "--stub-all-decoders", "--stub-ld-order"]
    for prof in ("no-bl", "stock-bl"):
        c = cases[f"deflate-bit-{prof}"]
        assert c.layout == "deflate" and c.variant == f"daisy-seed-{prof}-deflate-bit"
        assert c.needs == ("dec_deflate",) and c.add == ()
        # the same app and profile config as the other decoder's case
        assert c.app == cases[f"deflate-{prof}"].app
        assert c.config == cases[f"deflate-{prof}"].config
        # the packer would pick dec_deflate_tab by itself: the case asks for the
        # other, and does not remove (or get) the default in table mode either
        for linked in ([], table):
            a = rt.stub_args(c, linked)[0]
            assert a[a.index("--stub-add") + 1] == "dec_deflate"
            assert "dec_deflate_tab" not in a[a.index("--stub-add") + 2:]
            assert "--stub-remove" not in a


def test_select_cases():
    cases = rt.all_cases()
    assert rt.select_cases(cases, []) == cases
    got = [c.name for c in rt.select_cases(cases, ["*-timing", "badcrc-no-bl"])]
    assert got == ["ram-no-bl-timing", "mixed-no-bl-timing", "badcrc-no-bl",
                   "ram-stock-bl-timing", "mixed-stock-bl-timing"]
    with pytest.raises(rt.RunnerError, match="no case matches"):
        rt.select_cases(cases, ["nope*"])


def test_list_cli(capsys):
    assert rt.main(["--list", "ram-*"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert [ln.split()[0] for ln in out] == ["ram-no-bl", "ram-no-bl-timing",
                                             "ram-stock-bl", "ram-stock-bl-timing"]


# ---------------------------------------------------------------------------
# table_crc corruption

def test_corrupt_table_crc(tmp_path, capsys):
    secs, syms, toml = ram_app()
    _inp, out, lay = pack(tmp_path, secs, syms, toml)
    before = out.read_bytes()
    addr, off, old, new = rt.corrupt_table_crc(out)
    assert addr == lay.header_addr + 32
    after = out.read_bytes()
    diff = [i for i in range(len(before)) if before[i] != after[i]]
    assert diff == list(range(off, off + 4))
    # the offset is the header's last word, found independently
    e = dp.read_elf(out)
    seg = next(s for s in e.segments if s.type == dp.PT_LOAD
               and s.paddr <= lay.header_addr < s.paddr + s.filesz)
    hoff = seg.offset + lay.header_addr - seg.paddr
    assert off == hoff + 32
    assert struct.unpack_from(dp.HEADER_FMT, before, hoff)[-1] == old
    assert new == old ^ 0xFFFFFFFF
    rc = dp.main(["info", str(out)])
    text = capsys.readouterr().out
    assert rc == 1
    assert "table_crc  MISMATCH" in text
    # rows decode fine and image_crc ignores the CRC fields: only table_crc fails
    assert "image_crc  OK" in text
    assert "1 check failed" in text


def test_corrupt_not_packed(tmp_path):
    from elfbuild import write_elf
    secs, syms, _ = ram_app()
    p = write_elf(tmp_path / "plain.elf", secs, syms)
    with pytest.raises(rt.RunnerError, match="not a packed image"):
        rt.corrupt_table_crc(p)


# ---------------------------------------------------------------------------
# Poison

def test_poison_addrs():
    # aligned row: first word, last word, nothing else (small)
    assert rt.poison_addrs([(0x24000000, 0x100)]) == [0x24000000, 0x240000FC]
    # odd start and odd size: the words holding the first and last bytes
    # 0x30000001..0x300003E9 -> words 0x30000000 and 0x300003E8
    assert rt.poison_addrs([(0x30000001, 1001)]) == [0x30000000, 0x300003E8]
    # a one-byte row is one word; an end exactly on a word boundary
    assert rt.poison_addrs([(0x30047FFF, 1)]) == [0x30047FFC]
    assert rt.poison_addrs([(0x0000FFFC, 4)]) == [0x0000FFFC]
    # a row that ends on the last byte of ITCM: a word every 1 KiB
    got = rt.poison_addrs([(0x10000 - 24576, 24576)])
    assert got == [0xA000 + 1024 * k for k in range(24)] + [0xFFFC]
    # exactly 1024 bytes: no stride word (the last word is the one at +1020);
    # 1025: the word at +1024 is the last byte's
    assert rt.poison_addrs([(0x24000000, 1024)]) == [0x24000000, 0x240003FC]
    assert rt.poison_addrs([(0x24000000, 1025)]) == [0x24000000, 0x24000400]
    # an odd start: start + k * 1024 is aligned down
    assert rt.poison_addrs([(0x30000003, 2100)]) == \
        [0x30000000, 0x30000400, 0x30000800, 0x30000834]
    # distinct and sorted across rows that share a word
    assert rt.poison_addrs([(0x30002003, 3001), (0x30000001, 10),
                            (0x30000009, 3)]) == \
        [0x30000000, 0x30000008, 0x30002000, 0x30002400, 0x30002800, 0x30002BB8]
    assert rt.poison_addrs([]) == []
    # SDRAM rows are never poisoned from the debugger: the FMC is off
    assert rt.poison_addrs([(0xC0000000, 6144), (0xC3FFE890, 6000),
                            (0x20008000, 16)]) == [0x20008000, 0x2000800C]


def gb(rows, alloc=()):
    return [b for b, _, _ in rt.guard_bytes(rows, alloc)]


def test_guard_bytes_odd_and_aligned():
    # aligned row: the four bytes each side
    assert gb([(0x24001000, 0x100)]) == [0x24000FFC, 0x24000FFD, 0x24000FFE,
                                         0x24000FFF, 0x24001100, 0x24001101,
                                         0x24001102, 0x24001103]
    # odd start and end: the same, bytewise (the words are 0x...0FFC/..1100 and
    # ...1100/..1104 for 0x24001001..0x24001101)
    g = rt.guard_bytes([(0x24001001, 0x100)])
    assert [b for b, _, _ in g] == [0x24000FFD, 0x24000FFE, 0x24000FFF, 0x24001000,
                                    0x24001101, 0x24001102, 0x24001103, 0x24001104]
    assert all((a, n) == (0x24001001, 0x100) for _, a, n in g)
    assert rt.guard_words(g) == [0x24000FFC, 0x24001000, 0x24001100, 0x24001104]


def test_guard_bytes_owned():
    # adjacent rows own each other's neighbours; the outer sides stay
    assert gb([(0x24001000, 0x100), (0x24001100, 0x100)]) == \
        [0x24000FFC, 0x24000FFD, 0x24000FFE, 0x24000FFF,
         0x24001200, 0x24001201, 0x24001202, 0x24001203]
    # a gap of 2 bytes: the gap bytes are in both rows' guards, listed once
    g = gb([(0x24001000, 0x100), (0x24001102, 0x10)])
    assert g.count(0x24001100) == 1 and 0x24001102 not in g
    # app sections own bytes (.bss right after the row, and before it)
    g = gb([(0x24001000, 0x100)], [(0x24001100, 0x24001102), (0x24000000, 0x24000FFE)])
    assert g == [0x24000FFE, 0x24000FFF, 0x24001102, 0x24001103]
    # the top half of DTCM is owned: a row ending 2 bytes short of it keeps
    # only those 2 after-bytes; a row inside it has no guards at all
    assert gb([(0x2000F000, 0xFFE)]) == [0x2000EFFC, 0x2000EFFD, 0x2000EFFE,
                                         0x2000EFFF, 0x2000FFFE, 0x2000FFFF]
    assert gb([(0x20010004, 0x10)]) == []
    # outside the known RAM: below ITCM, the start of AXI SRAM, the end of
    # D2 SRAM, and the end of AXI SRAM
    assert gb([(0x00000000, 16)]) == [16, 17, 18, 19]
    assert gb([(0x24000000, 16)]) == [0x24000010 + i for i in range(4)]
    assert gb([(0x30047FF0, 16)]) == [0x30047FEC + i for i in range(4)]
    assert gb([(0x2407FFF0, 16)]) == [0x2407FFEC + i for i in range(4)]
    # SDRAM rows have no guards; and owned bytes of other RAM stay out
    assert gb([(0xC0000000, 6144), (0xC3FFE890, 6000)]) == []
    assert gb([(0xC0000000, 6144), (0x24000100, 8)]) == \
        [0x240000FC + i for i in range(4)] + [0x24000108 + i for i in range(4)]


def test_check_guards():
    rows = [(0x24001234, 3001)]
    g = rt.guard_bytes(rows)
    words = {w: rt.POISON for w in rt.guard_words(g)}
    assert rt.check_guards(g, words) == []
    # the first byte past the end is 0x24001DED: word 0x24001DEC, byte 1
    assert 0x24001DED in [b for b, _, _ in g] and 0x24001DEC in words
    words[0x24001DEC] = 0xDEADBEEF & ~0xFF00
    assert rt.check_guards(g, words) == [
        "row 0x24001234+3001: byte 0x24001DED past its end overwritten (0x00)"]
    words[0x24001DEC] = rt.POISON
    words[0x24001230] = 0x11ADBEEF      # byte before the start: 0x24001233 = byte 3
    assert rt.check_guards(g, words) == [
        "row 0x24001234+3001: byte 0x24001233 before its start overwritten (0x11)"]
    # 0x24001DEC is the row's own last byte: not a guard byte, may differ
    words[0x24001230] = rt.POISON
    words[0x24001DEC] = 0xDEADBE00
    assert rt.check_guards(g, words) == []


def test_poison_plan_adds_guard_words():
    p, g = rt.poison_plan([(0x24001001, 0x100)])
    assert p == [0x24000FFC, 0x24001000, 0x24001100, 0x24001104]
    p, g = rt.poison_plan([(0x24001000, 0x100)], [(0x24000000, 0x24002000)])
    assert g == [] and p == [0x24001000, 0x240010FC]


def test_alloc_ranges(tmp_path):
    from elfbuild import write_elf
    secs, syms, _ = ram_app()
    p = write_elf(tmp_path / "app.elf", secs, syms)
    al = rt.alloc_ranges(p)
    assert al and all(e > s for s, e in al)
    assert {(s.addr, s.addr + s.size) for s in dp.read_elf(p).sections
            if s.flags & dp.SHF_ALLOC and s.size} == set(al)


@pytest.mark.parametrize("name", ["sdram-no-bl", "sdram-stock-bl",
                                  "sdram-reinit-no-bl", "sdram-reinit-stock-bl"])
def test_sdram_cases_needs_match_the_packer(name):
    """A case's declared `needs` are what the packer computes from the app's
    rows and the profile's [memory.X] requires, and a linked stub gets them
    without a --stub-add."""
    c = next(c for c in rt.all_cases() if c.name == name)
    assert c.needs == ("ds_sdram_16mx32",) and c.add == ()
    assert c.layout.startswith("sdram") and c.variant.endswith("-sdram")
    app = ROOT / c.app
    if not app.is_file():
        pytest.skip(f"{c.app} not built")
    cfg = dp.load_config(ROOT / c.config, [ROOT / rt.PROFILE_DIR])
    assert set(dp.stub_needs(dp.read_elf(app), cfg)) == set(c.needs)
    assert "--stub-add" not in rt.stub_args(c, [])[0]


def test_ram_rows_skips_in_place(tmp_path):
    from test_writer import xip_app, QSPI
    secs, syms, toml = xip_app()
    _inp, out, lay = pack(tmp_path, secs, syms, toml)
    rows = rt.ram_rows(out)
    assert rows
    # the in-place (QSPI) rows are verify-only, never poisoned
    assert all(not QSPI <= a < QSPI + 0x100000 for a, _ in rows)
    assert (0x24002000, 0x81) in rows            # an odd size, in RAM
    pi = dp.inspect_packed(dp.read_elf(out))
    assert any(r.method == dp.METHOD_IN_PLACE for r in pi.rows)
    assert len(rows) == sum(r.method != dp.METHOD_IN_PLACE for r in pi.rows)
    # the odd-size row's last byte is 0x24002080, in the word at ...2080
    assert 0x24002080 in rt.poison_addrs(rows)


def test_ram_rows_odd_row(tmp_path):
    """An odd-address, odd-size stored row and a zero row, as read back."""
    from elfbuild import Sec
    from test_writer import blob, DTCM
    secs, syms, toml = ram_app()
    secs.append(Sec(".odd", DTCM + 0x4001, blob(1001, 9)))
    secs.append(Sec(".oddz", DTCM + 0x5005, nobits=777))
    toml += ('[sections.".odd"]\nmethod = "stored"\n'
             '[sections.".oddz"]\nzero = true\n')
    _inp, out, _lay = pack(tmp_path, secs, syms, toml)
    rows = rt.ram_rows(out)
    assert (DTCM + 0x4001, 1001) in rows and (DTCM + 0x5005, 777) in rows
    pw = rt.poison_addrs(rows)
    for a in (DTCM + 0x4000, DTCM + 0x43E8, DTCM + 0x5004, DTCM + 0x530C):
        assert a in pw


# ---------------------------------------------------------------------------
# STM32_Programmer_CLI output and the verdict

R32_SAMPLE = """\
      -------------------------------------------------------------------
                        STM32CubeProgrammer v2.17.0
      -------------------------------------------------------------------

ST-LINK SN  : 0000000000000000
Board       : --
Voltage     : 3.27V
Device ID   : 0x450
Reading 32-bit memory content
  Size          : 12 Bytes
  Address:      : 0x38800000

0x38800000 : B0074EFA 00000000 00000003

Reading 32-bit memory content
  Size          : 16 Bytes
  Address:      : 0x38800FF0

0x38800FF0 : FA110005 0001E240 00000000 00000000
"""


def test_parse_r32():
    w = rt.parse_r32(R32_SAMPLE)
    assert w[0x38800000] == rt.INF_TIMEOUT
    assert w[0x38800008] == 3
    assert w[rt.DIAG_FAIL] == rt.FAIL_TABLE_CRC
    assert w[rt.DIAG_CYCLES] == 123456
    assert w[rt.DIAG_APP_RESULT] == 0
    assert 0x450 not in w and len(w) == 7


def diag(app=0, fail=0, cycles=0, status=0, version=3, irq=None):
    return rt.Diag(status, 0, version, fail, cycles, app, irq=irq)


def test_quiesce_cases():
    cases = {c.name: c for c in rt.all_cases()}
    for prof in ("no-bl", "stock-bl"):
        c = cases[f"quiesce-{prof}"]
        assert c.irq == "quiesce" and c.irq_check == "quiet" and c.expect == "pass"
        assert c.layout == "ram" and c.app == f"build/apps/selftest/selftest-ram-{prof}.elf"
        assert c.config == f"tests/apps/selftest/ram-quiesce-{prof}.toml"
        assert (ROOT / c.config).is_file()
        assert "[stub]" in (ROOT / c.config).read_text(encoding="utf-8")
        assert 'irq = "quiesce"' in (ROOT / c.config).read_text(encoding="utf-8")
        # linked: nothing is added by flag; the policy comes from the config
        assert rt.stub_args(c, [])[0] == ["--stub-library", rt.STUB_LIBRARY]
    # the control is the plain stock-bl ram case, nothing else checks the word
    assert [n for n, c in cases.items() if c.irq_check == "live"] == ["ram-stock-bl"]
    assert [n for n, c in cases.items() if c.irq_check == "quiet"] == \
        ["quiesce-no-bl", "quiesce-stock-bl"]


def test_verdict_irq_quiesce_must_be_quiet():
    q = next(c for c in rt.all_cases() if c.name == "quiesce-no-bl")
    base = rt.IRQ_BASE
    ok, why = rt.verdict(q, diag(app=rt.APP_PASS, irq=base))
    assert ok and not why
    for bits, text in ((rt.IRQ_SYSTICK, "SysTick running"),
                       (rt.IRQ_ENABLED, "NVIC line enabled"),
                       (rt.IRQ_PENDING, "NVIC line pending"),
                       (rt.IRQ_EARLY, "exception before reset handler")):
        ok, why = rt.verdict(q, diag(app=rt.APP_PASS, irq=base | bits))
        assert not ok and text in why[0] and "0x1A000000" in why[0]
    # a word the app never wrote is not quiet either
    ok, why = rt.verdict(q, diag(app=rt.APP_PASS, irq=0))
    assert not ok and "not written" in why[0]


def test_verdict_irq_control_must_see_something_live():
    c = next(c for c in rt.all_cases() if c.name == "ram-stock-bl")
    ok, why = rt.verdict(c, diag(app=rt.APP_PASS, irq=rt.IRQ_BASE | rt.IRQ_SYSTICK))
    assert ok and not why
    ok, why = rt.verdict(c, diag(app=rt.APP_PASS,
                                 irq=rt.IRQ_BASE | rt.IRQ_SYSTICK | rt.IRQ_ENABLED))
    assert ok
    # what the board shows [measured]: the tick was taken at the hand-off and
    # the app's handler stopped SysTick before Reset_Handler looked
    ok, why = rt.verdict(c, diag(app=rt.APP_PASS,
                                 irq=rt.IRQ_BASE | rt.IRQ_ENABLED | rt.IRQ_EARLY))
    assert ok and not why
    ok, why = rt.verdict(c, diag(app=rt.APP_PASS, irq=rt.IRQ_BASE))
    assert not ok and "control" in why[0] and "could not see it" in why[0]
    ok, why = rt.verdict(c, diag(app=rt.APP_PASS, irq=0))
    assert not ok and "control" in why[0]


def test_verdict_irq_is_only_shown_elsewhere():
    cases = {c.name: c for c in rt.all_cases()}
    for name in ("ram-no-bl", "mixed-stock-bl", "regions-no-bl", "sdram-no-bl"):
        for irq in (0, rt.IRQ_BASE, rt.IRQ_BASE | 0xF):
            ok, why = rt.verdict(cases[name], diag(app=rt.APP_PASS, irq=irq))
            assert ok and not why, (name, irq)
    d = diag(app=rt.APP_PASS, irq=rt.IRQ_BASE | rt.IRQ_SYSTICK | rt.IRQ_PENDING)
    assert "irq 0x1A000005 (SysTick running, NVIC line pending)" in d.lines()
    assert "irq 0x1A000000 (nothing live)" in diag(irq=rt.IRQ_BASE).lines()
    assert not [ln for ln in diag().lines() if ln.startswith("irq")]


def test_quiesce_skipped_with_prebuilt_stubs(monkeypatch, tmp_path):
    monkeypatch.setattr(rt, "ROOT", tmp_path)
    r = rt.Runner(dry=True)
    c = next(c for c in rt.all_cases() if c.name == "quiesce-no-bl")
    res = rt.run_case(c, r, None, False, linked=False)
    assert res.status == "SKIP" and "needs a linked stub" in res.lines[0]
    assert r.log == []
    assert "irq = quiesce" in c.describe()


@pytest.mark.parametrize("mode", [[], ["--stub-table", "--stub-all-decoders",
                                       "--stub-ld-order"]])
def test_quiesce_dry_run_linked(monkeypatch, tmp_path, no_subprocess, mode):
    monkeypatch.setenv("DAISYPACK_BOOTLOADER_HEX", "stockboot.hex")
    monkeypatch.setattr(rt, "ROOT", tmp_path)
    r = rt.Runner(dry=True)
    for name in ("quiesce-no-bl", "quiesce-stock-bl"):
        c = next(c for c in rt.all_cases() if c.name == name)
        assert rt.run_case(c, r, rt.bootloader_hex(True), False, mode).status == "DRY"
    packs = [ln for ln in r.log if " pack " in ln]
    assert len(packs) == 2
    assert all("-c tests/apps/selftest/ram-quiesce-" in ln for ln in packs)
    assert all("--stub-library build/stubs/daisy-seed/daisy-seed.a" in ln
               for ln in packs)
    # the read-back reaches DIAG_APP_IRQ: -r32 0x38800FF0 0x10 covers it
    assert any("-r32 0x38800FF0 0x10" in ln for ln in r.log)


def test_read_diag_takes_the_irq_word(monkeypatch):
    r = rt.Runner(dry=False)
    out = "\n".join(f"0x{a:08X} : 0x{v:08X}" for a, v in (
        (rt.BOOT_INFO_STATUS, 0), (rt.BOOT_INFO_DATA, 0),
        (rt.BOOT_INFO_VERSION, 3), (rt.DIAG_FAIL, 0), (rt.DIAG_CYCLES, 0),
        (rt.DIAG_APP_RESULT, rt.APP_PASS), (rt.DIAG_APP_IRQ, 0x1A000001)))
    monkeypatch.setattr(r, "read_regs", lambda *a, **k: {rt.RCC_AHB4ENR: 0})
    monkeypatch.setattr(r, "cube", lambda *a, **k: out)
    monkeypatch.setattr(rt, "parse_r32", lambda text: {
        rt.BOOT_INFO_STATUS: 0, rt.BOOT_INFO_DATA: 0, rt.BOOT_INFO_VERSION: 3,
        rt.DIAG_FAIL: 0, rt.DIAG_CYCLES: 0, rt.DIAG_APP_RESULT: rt.APP_PASS,
        rt.DIAG_APP_IRQ: 0x1A000001})
    d = r.read_diag([])
    assert d.irq == 0x1A000001 and d.app == rt.APP_PASS


def test_verdict():
    cases = {c.name: c for c in rt.all_cases()}
    ok, why = rt.verdict(cases["ram-no-bl"], diag(app=rt.APP_PASS))
    assert ok and not why
    ok, why = rt.verdict(cases["ram-no-bl"], diag(app=rt.APP_FAIL_BASE | 3))
    assert not ok and "check 3 failed" in why[0]
    ok, why = rt.verdict(cases["ram-no-bl"], diag())
    assert not ok and "not written" in why[0]
    ok, why = rt.verdict(cases["ram-no-bl"], diag(app=rt.APP_PASS, fail=0xFA110008))
    assert not ok
    ok, why = rt.verdict(cases["ram-no-bl-timing"], diag(app=rt.APP_PASS))
    assert ok and "no cycle count" in why[0]
    ok, _ = rt.verdict(cases["badcrc-stock-bl"],
                       diag(fail=rt.FAIL_TABLE_CRC, status=rt.INF_TIMEOUT))
    assert ok
    ok, why = rt.verdict(cases["badcrc-stock-bl"],
                         diag(fail=rt.FAIL_TABLE_CRC, app=rt.APP_PASS))
    assert not ok and "app ran" in why[0]
    ok, _ = rt.verdict(cases["badcrc-no-bl"], diag(fail=0xFA110001))
    assert not ok


def test_verdict_boot_info_no_bl():
    """no-bl: the hand-off hook writes version 3 and status 0 over what was
    armed (status 0xFFFFFFFF, version 0), and a pass requires both."""
    cases = {c.name: c for c in rt.all_cases()}
    assert rt.PROFILES["no-bl"].arm_boot_info == (0xFFFFFFFF, 0)
    for name in ("regions-no-bl", "simlc-ram-no-bl", "nomaint-mixed-no-bl"):
        ok, why = rt.verdict(cases[name], diag(app=rt.APP_PASS, cycles=1))
        assert ok and not why, name
        ok, why = rt.verdict(cases[name], diag(app=rt.APP_PASS, status=0xFFFFFFFF,
                                               version=0))
        assert not ok and "boot_info" in why[0] and "hand-off" in why[0], name
        ok, why = rt.verdict(cases[name], diag(app=rt.APP_PASS, version=0))
        assert not ok and "version 0" in why[0]
        ok, why = rt.verdict(cases[name], diag(app=rt.APP_PASS, status=1))
        assert not ok and "status 0x00000001" in why[0]
    # stock-bl: the bootloader owns boot_info; the stub leaves it alone
    assert rt.PROFILES["stock-bl"].arm_boot_info == (0, None)
    ok, why = rt.verdict(cases["regions-stock-bl"],
                         diag(app=rt.APP_PASS, status=0x1234, version=9))
    assert ok and not why


def test_verdict_negative_control():
    """nomaint-ram-no-bl passes iff the app did NOT pass."""
    nm = next(c for c in rt.all_cases() if c.name == "nomaint-ram-no-bl")
    ok, why = rt.verdict(nm, diag())
    assert ok and "as expected" in why[0] and "not written" in why[0]
    ok, why = rt.verdict(nm, diag(app=rt.APP_FAIL_BASE | 12))
    assert ok and "check 12 failed" in why[0]
    ok, why = rt.verdict(nm, diag(app=rt.APP_PASS))
    assert not ok and "PASSED" in why[0]
    # boot_info is not looked at in the control
    ok, _ = rt.verdict(nm, diag(status=0xFFFFFFFF, version=0))
    assert ok


def test_diag_lines_cycles_in_ms():
    lines = diag(app=rt.APP_PASS, cycles=640_000).lines()
    assert "cycles 640,000 (10.000 ms at 64 MHz)" in lines


# ---------------------------------------------------------------------------
# Dry run: the full command list, with no program run

@pytest.fixture
def no_subprocess(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("a dry run must not run anything")
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(rt.time, "sleep", boom)


def test_dry_run_commands(monkeypatch, tmp_path, no_subprocess, capsys):
    monkeypatch.setenv("DAISYPACK_BOOTLOADER_HEX", "stockboot.hex")
    monkeypatch.delenv("CUBEPROG_CLI", raising=False)
    monkeypatch.setattr(rt, "ROOT", tmp_path)       # no packed images yet
    r = rt.Runner(dry=True)
    bl = rt.bootloader_hex(True)
    # prebuilt stubs: the quiesce cases need a linked stub and are skipped
    allc = rt.all_cases()
    skipped = [c for c in allc if c.irq]
    assert [c.name for c in skipped] == ["quiesce-no-bl", "quiesce-stock-bl"]
    runs = [rt.run_case(c, r, bl, False) for c in skipped]
    assert [x.status for x in runs] == ["SKIP"] * 2
    assert all("needs a linked stub" in x.lines[0] for x in runs)
    assert r.log == []
    cases = [c for c in allc if not c.irq]
    n = len(cases)
    nbl = sum(c.profile == "no-bl" for c in cases)
    nst = n - nbl
    assert (n, nbl, nst) == (26, 14, 12)
    res = [rt.run_case(c, r, bl, False) for c in cases]
    assert [x.status for x in res] == ["DRY"] * n
    cli = [ln for ln in r.log if "STM32_Programmer_CLI" in ln]
    writes = [ln for ln in cli if " -w " in ln]
    # one internal-flash write per no-bl case, then the bootloader once,
    # then one QSPI write (with the external loader) per stock-bl case
    assert len(writes) == nbl + 1 + nst
    assert sum("stockboot.hex" in ln for ln in writes) == 1
    assert sum("-el" in ln and "IS25LP064A_DaisySeed3.stldr" in ln
               for ln in writes) == nst
    assert all("mode=UR" in ln for ln in writes)
    assert all("mode=HOTPLUG" in ln for ln in cli if " -w " not in ln)
    first_qspi = next(i for i, ln in enumerate(writes) if "-el" in ln)
    assert "stockboot.hex" in writes[first_qspi - 1]
    # every case enables the clocks, poisons, clears the diag words, arms
    # boot_info and resets, in one invocation
    arm = [ln for ln in cli if "-hardRst" in ln]
    assert len(arm) == n
    for ln in arm:
        assert ln.index("0x580244DC") < ln.index("0x580244E0") < ln.index("0xDEADBEEF") \
            < ln.index("0x38800FF0")
        assert "0x58024800" in ln and "0x38800FF8 0x00000000" in ln
        assert "-w32 0x38800FFC 0x00000000" in ln     # DIAG_APP_IRQ is cleared too
        assert "<RCC_AHB2ENR|0xE0000000>" in ln      # D2 SRAM1..3 clocks
        assert "<each row's first, last and every 1 KiB word, and the guard words>" in ln
    reads = [ln for ln in cli if "<each guard word>" in ln]
    assert len(reads) == n and all("<RCC_AHB2ENR|0xE0000000>" in ln for ln in reads)
    # boot_info: no-bl armed with the opposite of what its stub writes;
    # stock-bl status 0, version left alone
    for c, ln in zip(cases, arm):
        if c.profile == "no-bl":
            assert "-w32 0x38800000 0xFFFFFFFF" in ln and "-w32 0x38800008 0x00000000" in ln
        else:
            assert "-w32 0x38800000 0x00000000" in ln and "0x38800008" not in ln
    packs = [ln for ln in r.log if " pack " in ln]
    assert len(packs) == n and all("--stub build/stubs/daisy-seed/" in ln
                                   for ln in packs)
    assert sum("corrupt table_crc" in ln for ln in r.log) == 2
    assert [ln for ln in r.log if ln.startswith("# wait")] == \
        ["# wait 1 s"] * nbl + ["# wait 4 s"] * nst


def test_dry_run_poison_commands(monkeypatch, tmp_path, no_subprocess):
    """With the packed image there, the poison words are the real ones; the
    D2 clock enable is only there when a row is in D2 SRAM."""
    monkeypatch.setattr(rt, "ROOT", tmp_path)
    rows = {"d2": [(0x30000001, 1001), (0x30046890, 6000), (0x0000A000, 24576)],
            "axi": [(0x24000100, 0x40), (0x20008000, 1500)]}
    cases = {c.name: c for c in rt.all_cases()}

    def arm_line(which, name):
        monkeypatch.setattr(rt, "ram_rows", lambda p: rows[which])
        monkeypatch.setattr(rt, "alloc_ranges", lambda p: [])
        c = cases[name]
        for f in (c.packed, c.app):
            (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / f).write_bytes(b"")
        r = rt.Runner(dry=True)
        res = rt.run_case(c, r, rt.bootloader_hex(True), False)
        assert res.status == "DRY"
        reads = [ln for ln in r.log if "-r32" in ln and "0x580244E0" in ln]
        return next(ln for ln in r.log if "-hardRst" in ln), reads[0], reads[-1]

    ln, read, dread = arm_line("d2", "regions-no-bl")
    for a in (0x30000000, 0x300003E8, 0x30046890, 0x30047FFC, 0x0000A000,
              0x0000D000, 0x0000FFFC):
        assert f"-w32 0x{a:08X} 0xDEADBEEF" in ln, hex(a)
    # per row: the words of first, last and every 1 KiB; plus the guard words;
    # plus the last word in ITCM written once more (it commits the first)
    p, g = rt.poison_plan(rows["d2"])
    assert ln.count("0xDEADBEEF") == len(p) + 1 and len(p) > 2 + 6 + 24
    assert ln.count(f"-w32 0x{max(a for a in p if a < 0x10000):08X} 0xDEADBEEF") == 2
    assert "<RCC_AHB2ENR|0xE0000000>" in ln and "0x580244DC" in read
    assert "<each row" not in ln
    # the read-back: the clocks, then every guard word
    assert "<RCC_AHB2ENR|0xE0000000>" in dread
    for a in rt.guard_words(g):
        assert f"-r32 0x{a:08X} 4" in dread
    ln, read, dread = arm_line("axi", "ram-stock-bl")
    assert "-w32 0x24000100 0xDEADBEEF" in ln and "-w32 0x200085D8 0xDEADBEEF" in ln
    assert "-w32 0x240000FC 0xDEADBEEF" in ln           # the guard before the row
    assert "-w32 0x24000140 0xDEADBEEF" in ln           # the guard after the row
    assert "0x580244DC" not in ln and "0x580244DC" not in read     # no D2 row
    assert "0x580244DC" not in dread


def _fake_run(monkeypatch, tmp_path, rows, alloc, words_for, name="ram-no-bl",
              app=rt.APP_PASS, fail=0):
    """run_case on a fake board: `words_for(guards)` is the read-back."""
    monkeypatch.setattr(rt, "ROOT", tmp_path)
    monkeypatch.setattr(rt, "pack_case", lambda *a: None)
    monkeypatch.setattr(rt, "ram_rows", lambda p: rows)
    monkeypatch.setattr(rt, "alloc_ranges", lambda p: alloc)
    monkeypatch.setattr(rt.Runner, "prepare", lambda *a: None)
    seen = {}

    def run_and_read(self, prof, poison, guards):
        seen["poison"], seen["guards"] = poison, guards
        return rt.Diag(rt.BOOT_STATUS_INVALID, 0, rt.BOOT_VERSION_V6_1, fail, 0,
                       app, words_for(guards))
    monkeypatch.setattr(rt.Runner, "run_and_read", run_and_read)
    c = next(c for c in rt.all_cases() if c.name == name)
    return rt.run_case(c, rt.Runner(), None, False), seen


def test_run_case_guard_overwritten_fails(monkeypatch, tmp_path):
    rows = [(0x24001234, 3001)]
    good = lambda g: {w: rt.POISON for w in rt.guard_words(g)}

    def bad(g):
        w = good(g)
        w[0x24001DEC] = 0xDEAD00EF
        return w
    res, seen = _fake_run(monkeypatch, tmp_path, rows, [], good)
    assert res.status == "PASS" and not any("overwritten" in x for x in res.lines)
    assert 0x24001DEC in seen["poison"] and 0x24001230 in seen["poison"]
    res, _ = _fake_run(monkeypatch, tmp_path, rows, [], bad)
    assert res.status == "FAIL"
    assert ("row 0x24001234+3001: byte 0x24001DED past its end "
            "overwritten (0x00)") in res.lines
    # a changed byte the app owns is not checked at all
    res, seen = _fake_run(monkeypatch, tmp_path, rows, [(0x24001DE0, 0x24001E00)], bad)
    assert res.status == "PASS" and 0x24001DED not in [b for b, _, _ in seen["guards"]]
    # other expectations: only a note
    res, _ = _fake_run(monkeypatch, tmp_path, rows, [], bad, "badcrc-no-bl",
                       0, rt.FAIL_TABLE_CRC)
    assert res.status == "PASS" and any(
        x.startswith("note: row 0x24001234+3001: byte 0x24001DED") for x in res.lines)


def test_clock_rmw_mask(monkeypatch):
    """RMW with a three-bit mask, from a register value that has bits set."""
    r = rt.Runner()
    assert r._rmw({rt.RCC_AHB2ENR: 0x00000020}, rt.RCC_AHB2ENR,
                  rt.RCC_AHB2ENR_D2SRAM_ALL, "RCC_AHB2ENR") == \
        ["-w32", "0x580244DC", "0xE0000020"]
    assert rt.RCC_AHB2ENR == 0x580244DC and rt.RCC_AHB2ENR_D2SRAM_ALL == 0xE0000000


def test_dry_run_cli(monkeypatch, no_subprocess, capsys):
    monkeypatch.delenv("DAISYPACK_BOOTLOADER_HEX", raising=False)
    assert rt.main(["--dry-run", "--build", "badcrc-*"]) == 0
    out = capsys.readouterr().out
    assert "ds3-arm make -C src/stubs/daisy-seed" in out
    assert "ds3-arm make -C tests/apps/selftest" in out
    assert "<DAISYPACK_BOOTLOADER_HEX>" in out
    assert "summary: 2 dry (2 cases)" in out


def test_stock_bl_skipped_without_bootloader(monkeypatch, no_subprocess, capsys):
    monkeypatch.delenv("DAISYPACK_BOOTLOADER_HEX", raising=False)
    r = rt.Runner(dry=True)
    c = next(c for c in rt.all_cases() if c.name == "ram-stock-bl")
    res = rt.run_case(c, r, rt.bootloader_hex(False), False)
    assert res.status == "SKIP" and "DAISYPACK_BOOTLOADER_HEX" in res.lines[0]
    assert r.log == []
