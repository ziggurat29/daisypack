"""Tests for `daisypack info`: a stub's self-description, and a packed image's
checks (table_crc, image_crc, every row decoded), made from the image's PT_LOAD
bytes alone. Corruption is injected into the output file at offsets found from
its own program headers.
"""

import os
import struct
from pathlib import Path

import pytest

import daisypack as dp
from conftest import PROFILE_DIR
from elfbuild import Sec, write_elf
from stubbuild import write_stub
from test_writer import (QSPI, AXI, loads, parse_image, nv_image, pack,
                         raw_elf, ram_app, xip_app, _template_profile)

ROOT = Path(__file__).resolve().parents[2]


def run_info(capsys, path):
    rc = dp.main(["info", str(path)])
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def file_off(path, addr):
    """File offset of the byte at paddr `addr`, from the PT_LOADs."""
    d, _e, phs, _s, _n = raw_elf(path)
    for p in phs:
        if p[0] == 1 and p[3] <= addr < p[3] + p[4]:
            return p[1] + addr - p[3]
    raise AssertionError(f"{addr:#x} not in any PT_LOAD")


def flip(path, addr):
    off = file_off(path, addr)
    d = bytearray(path.read_bytes())
    d[off] ^= 0x5A
    path.write_bytes(bytes(d))


def lines(out, key):
    return [ln for ln in out.splitlines() if ln.startswith(key)]


# ---------------------------------------------------------------------------
# Stubs

def test_info_synthetic_stub(tmp_path, capsys):
    p = tmp_path / "s.elf"
    write_stub(p)
    rc, out, _ = run_info(capsys, p)
    assert rc == 0
    assert "'synthetic'" in out
    assert "abi        1" in out
    assert "methods    xip, stored, lz4, zero" in out
    assert "stack      200 B" in out
    assert "none needed" in out
    assert "R_ARM_ABS32" in out and "R_ARM_THM_CALL" in out
    assert "entry      offset 0" in out


def test_info_stub_work_area(tmp_path, capsys):
    from stubbuild import info_blob
    p = tmp_path / "s.elf"
    write_stub(p, info=info_blob(methods=(0, 1, 3), work=[0, 0, 0, 2048, 0, 0, 0, 0]))
    rc, out, _ = run_info(capsys, p)
    assert rc == 0
    assert "work area  deflate 2,048 B" in out


def test_info_bad_stub(tmp_path, capsys):
    p = tmp_path / "s.elf"
    write_stub(p, entry_value=0)
    rc, _, err = run_info(capsys, p)
    assert rc == 1 and "daisypack_entry" in err


def test_info_template_stub(capsys):
    elf = ROOT / "build" / "stubs" / "template" / "template.elf"
    if not elf.exists():
        pytest.skip("template stub not built")
    rc, out, _ = run_info(capsys, elf)
    assert rc == 0
    assert "'template'" in out
    assert "methods    xip, stored, lz4, zero" in out
    assert "stack" in out


# ---------------------------------------------------------------------------
# Packed images

@pytest.mark.parametrize("app", ["ram", "xip"])
def test_info_packed_ok(tmp_path, capsys, app):
    secs, syms, toml = ram_app() if app == "ram" else xip_app()
    _inp, out_elf, lay = pack(tmp_path, secs, syms, toml)
    rc, out, err = run_info(capsys, out_elf)
    assert rc == 0, out + err
    assert "MISMATCH" not in out
    assert "table_crc  OK" in out and "image_crc  OK" in out
    assert "result     all checks OK" in out
    assert f"region     base {dp.hexa(lay.region_start)}" in out
    assert dp.hexa(lay.app_vectors) in out and dp.hexa(lay.app_reset) in out
    methods = {dp._method_name(r.method_id) for r in lay.rows}
    for m in methods:
        assert m in out
    if app == "ram":
        assert {"lz4", "stored", "zero"} <= methods
        assert "%" in out          # a compression ratio for the lz4 row
    else:
        assert "xip" in methods    # a verify-only row


def test_info_packed_row_counts(tmp_path, capsys):
    secs, syms, toml = ram_app()
    _inp, out_elf, lay = pack(tmp_path, secs, syms, toml)
    _rc, out, _ = run_info(capsys, out_elf)
    assert f"{len(lay.rows)} rows" in out
    tab = [ln for ln in out.splitlines() if ln.strip().split()[:1] and
           ln.strip().split()[0].isdigit() and "0x" in ln]
    assert len(tab) == len(lay.rows)
    assert all(ln.rstrip().endswith("OK") for ln in tab)


def test_info_corrupt_payload(tmp_path, capsys):
    secs, syms, toml = ram_app()
    _inp, out_elf, lay = pack(tmp_path, secs, syms, toml)
    r = next(r for r in lay.rows if r.method in ("lz4", "stored") and r.src_size > 8)
    flip(out_elf, r.src + r.src_size // 2)
    rc, out, _ = run_info(capsys, out_elf)
    assert rc == 1
    assert "MISMATCH" in out
    assert any(ln.rstrip().endswith("MISMATCH") for ln in out.splitlines())
    assert "result     FAILED" in out


def test_info_corrupt_stored_payload(tmp_path, capsys):
    secs, syms, toml = ram_app()
    _inp, out_elf, lay = pack(tmp_path, secs, syms, toml)
    r = next(r for r in lay.rows if r.method == "stored")
    flip(out_elf, r.src)
    rc, out, _ = run_info(capsys, out_elf)
    assert rc == 1
    assert "crc expected" in out
    assert "table_crc  OK" in out        # the table is untouched


def test_info_corrupt_table(tmp_path, capsys):
    secs, syms, toml = ram_app()
    _inp, out_elf, lay = pack(tmp_path, secs, syms, toml)
    # the reserved u16 of row 0: nothing reads it, so only the CRCs notice
    flip(out_elf, lay.table_addr + 18)
    rc, out, _ = run_info(capsys, out_elf)
    assert rc == 1
    assert "table_crc  MISMATCH" in out
    assert not any(ln.rstrip().endswith("MISMATCH") and ln.split()[0].isdigit()
                   for ln in out.splitlines() if ln.split())   # rows decode fine


def test_info_corrupt_xip_byte(tmp_path, capsys):
    secs, syms, toml = xip_app()
    _inp, out_elf, lay = pack(tmp_path, secs, syms, toml)
    flip(out_elf, QSPI + 0x210)          # inside .text; no row covers it
    rc, out, _ = run_info(capsys, out_elf)
    assert rc == 1
    assert "image_crc  MISMATCH" in out
    assert "table_crc  OK" in out
    assert "MISMATCH" not in "".join(ln for ln in out.splitlines()
                                     if not ln.startswith("image_crc")
                                     and not ln.startswith("result"))


def test_info_corrupt_fill_byte(tmp_path, capsys):
    secs, syms, toml = xip_app()
    _inp, out_elf, lay = pack(tmp_path, secs, syms, toml)
    assert nv_image(out_elf, lay.region_start)[0x180] == 0xFF   # in the hole
    flip(out_elf, QSPI + 0x180)
    rc, out, _ = run_info(capsys, out_elf)
    assert rc == 1
    assert "image_crc  MISMATCH" in out and "table_crc  OK" in out
    assert "MISMATCH" not in "".join(ln for ln in out.splitlines()
                                     if not ln.startswith("image_crc")
                                     and not ln.startswith("result"))


def test_info_verify_xip_row_corrupt(tmp_path, capsys):
    secs, syms, toml = xip_app()
    _inp, out_elf, lay = pack(tmp_path, secs, syms, toml)
    flip(out_elf, QSPI + 0x40)           # .isr_vector has a verify row
    rc, out, _ = run_info(capsys, out_elf)
    assert rc == 1
    assert any(ln.split() and ln.split()[0].isdigit() and ln.endswith("MISMATCH")
               for ln in out.splitlines())


def test_info_image_not_fully_loaded(tmp_path, capsys):
    """A span byte no PT_LOAD covers is reported, not guessed at."""
    secs, syms, toml = xip_app()
    _inp, out_elf, lay = pack(tmp_path, secs, syms, toml)
    d, _e, phs, _s, _n = raw_elf(out_elf)
    ehdr = struct.unpack_from("<I", d, 28)[0]
    # shorten the last PT_LOAD by one byte
    last = max((i for i, p in enumerate(phs) if p[0] == 1),
               key=lambda i: phs[i][3])
    b = bytearray(d)
    o = ehdr + 32 * last
    fsz, msz = phs[last][4] - 1, phs[last][5] - 1
    struct.pack_into("<II", b, o + 16, fsz, msz)
    out_elf.write_bytes(bytes(b))
    rc, out, _ = run_info(capsys, out_elf)
    assert rc == 1
    assert "incomplete" in out and "image_crc  MISMATCH" in out


# ---------------------------------------------------------------------------
# Neither

def test_info_unpacked_elf(tmp_path, capsys):
    secs, syms, _toml = ram_app()
    elf = write_elf(tmp_path / "plain.elf", secs, syms)
    rc, _, err = run_info(capsys, elf)
    assert rc == 1
    assert "neither a stub" in err and "packed image" in err


def test_info_not_elf(tmp_path, capsys):
    p = tmp_path / "x.bin"
    p.write_bytes(b"hello world, this is not an elf" * 3)
    rc, _, err = run_info(capsys, p)
    assert rc == 1 and "neither a stub" in err


def test_info_missing_file(tmp_path, capsys):
    rc, _, err = run_info(capsys, tmp_path / "nope.elf")
    assert rc == 1 and "cannot read" in err


# ---------------------------------------------------------------------------
# Real ELF (env-gated)

@pytest.mark.skipif(not os.environ.get("DAISYPACK_TEST_ELF"),
                    reason="DAISYPACK_TEST_ELF unset")
def test_info_external_elf(tmp_path, capsys):
    prof = _template_profile(tmp_path)
    cfg = tmp_path / "app.toml"
    cfg.write_text(f'profile = "{prof}"\n', encoding="utf-8")
    config = dp.load_config(cfg, [PROFILE_DIR])
    inp = Path(os.environ["DAISYPACK_TEST_ELF"])
    ie = dp.read_elf(inp)
    lay = dp.plan(ie, config, dp.load_stub(config.profile, False))
    out = tmp_path / "ext-out.elf"
    dp.write_output(out, dp.build_output(ie, lay))
    rc, text, err = run_info(capsys, out)
    assert rc == 0, text + err
    assert "result     all checks OK" in text
