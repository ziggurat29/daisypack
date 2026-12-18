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
    assert len(names) == len(set(names)) == 10
    for prof in ("stock-bl", "no-bl"):
        for layout in ("ram", "mixed"):
            for t in ("", "-timing"):
                assert f"{layout}-{prof}{t}" in names
        assert f"badcrc-{prof}" in names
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


def diag(app=0, fail=0, cycles=0, status=0):
    return rt.Diag(status, 0, 3, fail, cycles, app)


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


def test_dry_run_commands(monkeypatch, no_subprocess, capsys):
    monkeypatch.setenv("DAISYPACK_BOOTLOADER_HEX", "stockboot.hex")
    monkeypatch.delenv("CUBEPROG_CLI", raising=False)
    r = rt.Runner(dry=True)
    bl = rt.bootloader_hex(True)
    res = [rt.run_case(c, r, bl, False) for c in rt.all_cases()]
    assert [x.status for x in res] == ["DRY"] * 10
    cli = [ln for ln in r.log if "STM32_Programmer_CLI" in ln]
    writes = [ln for ln in cli if " -w " in ln]
    # one internal-flash write per no-bl case, then the bootloader once,
    # then one QSPI write (with the external loader) per stock-bl case
    assert len(writes) == 5 + 1 + 5
    assert sum("stockboot.hex" in ln for ln in writes) == 1
    assert sum("-el" in ln and "IS25LP064A_DaisySeed3.stldr" in ln
               for ln in writes) == 5
    assert all("mode=UR" in ln for ln in writes)
    assert all("mode=HOTPLUG" in ln for ln in cli if " -w " not in ln)
    first_qspi = next(i for i, ln in enumerate(writes) if "-el" in ln)
    assert "stockboot.hex" in writes[first_qspi - 1]
    # every case clears the diag words (clocks enabled first) and resets
    arm = [ln for ln in cli if "-hardRst" in ln]
    assert len(arm) == 10
    for ln in arm:
        assert ln.index("0x580244E0") < ln.index("0x38800FF0")
        assert "0x58024800" in ln and "0x38800FF8 0x00000000" in ln
    packs = [ln for ln in r.log if " pack " in ln]
    assert len(packs) == 10 and all("--stub build/stubs/daisy-seed/" in ln
                                    for ln in packs)
    assert sum("corrupt table_crc" in ln for ln in r.log) == 2
    assert [ln for ln in r.log if ln.startswith("# wait")] == \
        ["# wait 1 s"] * 5 + ["# wait 4 s"] * 5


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
