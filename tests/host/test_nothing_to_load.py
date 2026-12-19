"""An image with no rows (everything in place, nothing to copy, decompress or
zero-fill) gets no stub: pack writes the app unchanged, runs every check that
applies to the app, and says so. `info` on the result says it is not a
daisypacked image."""

import struct
import subprocess
import sys

import pytest

import daisypack as dp
from conftest import PROFILE_DIR, SCRIPT
from elfbuild import Sec, write_elf
from test_writer import QSPI, blob, loads, vec

FLASH = 0x08000000
LINE = "nothing to load: no stub attached; the app is written unchanged"

HOSTS = [
    ("daisy-seed-stock-bl", QSPI),
    ("daisy-seed-no-bl", FLASH),
]


def xip_only_app(tmp_path, base, reset=None, sp=0x20010000):
    secs = [Sec(".isr_vector", base, vec(sp, base + 0x101 if reset is None else reset)),
            Sec(".text", base + 0x100, blob(0x300, 11))]
    return write_elf(tmp_path / "app.elf", secs, [("g_pfnVectors", base, ".isr_vector")])


def config(tmp_path, profile, extra=""):
    cfg = tmp_path / "app.toml"
    cfg.write_text(f'profile = "{profile}"\n{extra}\n', encoding="utf-8")
    return cfg


def run_pack(capsys, app, cfg, *extra):
    rc = dp.main(["pack", str(app), "-c", str(cfg), "--profile-dir", str(PROFILE_DIR),
                  *extra])
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


@pytest.mark.parametrize("profile,base", HOSTS)
def test_nothing_to_load_writes_the_app_unchanged(tmp_path, capsys, profile, base):
    app = xip_only_app(tmp_path, base)
    out = tmp_path / "out.elf"
    rc, rep, err = run_pack(capsys, app, config(tmp_path, profile), "-o", str(out))
    assert rc == 0, err
    assert LINE in rep
    assert "hand-off side effects" in rep and "must not expect them" in rep
    assert "header     0x" not in rep and "payload" not in rep and "stub       0x" not in rep
    # loadable bytes identical to the input; no daisypack sections at all
    assert loads(out) == loads(app)
    assert out.read_bytes() == app.read_bytes()
    assert b".daisypack" not in out.read_bytes()
    # and the vector is the app's own, unpatched
    img = dict(loads(out))[base]
    assert struct.unpack_from("<II", img)[1] == base + 0x101


@pytest.mark.parametrize("profile,base", HOSTS)
def test_nothing_to_load_dry_run(tmp_path, capsys, profile, base):
    app = xip_only_app(tmp_path, base)
    out = tmp_path / "out.elf"
    rc, rep, err = run_pack(capsys, app, config(tmp_path, profile), "--dry-run")
    assert rc == 0, err
    assert LINE in rep
    assert not out.exists()


def test_nothing_to_load_needs_no_stub_library(tmp_path, capsys):
    # a missing library is not an error when there is nothing to link
    app = xip_only_app(tmp_path, FLASH)
    out = tmp_path / "out.elf"
    rc, rep, err = run_pack(capsys, app, config(tmp_path, "daisy-seed-no-bl"),
                            "--stub-library", str(tmp_path / "nope.a"), "-o", str(out))
    assert rc == 0, err
    assert out.read_bytes() == app.read_bytes()


@pytest.mark.parametrize("profile,base", HOSTS)
def test_info_on_an_unchanged_image(tmp_path, capsys, profile, base):
    app = xip_only_app(tmp_path, base)
    out = tmp_path / "out.elf"
    assert run_pack(capsys, app, config(tmp_path, profile), "-o", str(out))[0] == 0
    r = subprocess.run([sys.executable, str(SCRIPT), "info", str(out)],
                       capture_output=True, text=True)
    assert r.returncode == 1
    assert "not a daisypacked image" in r.stderr
    assert "Traceback" not in r.stderr and "Traceback" not in r.stdout


def test_nothing_to_load_still_checks_the_app(tmp_path, capsys):
    # host acceptance rules, on the unpatched vector
    app = xip_only_app(tmp_path, QSPI, reset=0x08000101)
    rc, _, err = run_pack(capsys, app, config(tmp_path, "daisy-seed-stock-bl"),
                          "--dry-run")
    assert rc == 1 and "host rules" in err and "not in any accepted range" in err
    app = xip_only_app(tmp_path, QSPI, sp=QSPI + 0x1000)
    rc, _, err = run_pack(capsys, app, config(tmp_path, "daisy-seed-stock-bl"),
                          "--dry-run")
    assert rc == 1 and "initial SP" in err
    # reserve
    app = xip_only_app(tmp_path, FLASH)
    cfg = config(tmp_path, "daisy-seed-no-bl",
                 f"[reserve.cfg]\nstart = {FLASH + 0x200}\nsize = 0x100\n")
    rc, _, err = run_pack(capsys, app, cfg, "--dry-run")
    assert rc == 1 and "reserve 'cfg'" in err
    # region fit
    secs = [Sec(".isr_vector", FLASH, vec(0x20010000, FLASH + 0x101)),
            Sec(".text", FLASH + 0x1FF00, blob(0x200, 5))]
    app = write_elf(tmp_path / "big.elf", secs, [("g_pfnVectors", FLASH, ".isr_vector")])
    rc, _, err = run_pack(capsys, app, config(tmp_path, "daisy-seed-no-bl"), "--dry-run")
    assert rc == 1 and "not inside any usable range" in err


def test_nothing_to_load_vector_must_be_at_region_base(tmp_path, capsys):
    secs = [Sec(".isr_vector", FLASH + 0x100, vec(0x20010000, FLASH + 0x201))]
    app = write_elf(tmp_path / "late.elf", secs, [("g_pfnVectors", FLASH + 0x100,
                                                   ".isr_vector")])
    rc, _, err = run_pack(capsys, app, config(tmp_path, "daisy-seed-no-bl"), "--dry-run")
    assert rc == 1 and "vector table must sit at the output region base" in err


def test_a_verify_only_row_keeps_the_stub(tmp_path, capsys):
    # a row of any kind, even verify-only, means there is work for a stub
    from stubvariants import ARCHIVE
    if not ARCHIVE.exists():
        pytest.skip("daisy-seed.a not built")
    app = xip_only_app(tmp_path, FLASH)
    cfg = config(tmp_path, "daisy-seed-no-bl",
                 '[sections.".text"]\nverify = true\n')
    rc, rep, err = run_pack(capsys, app, cfg, "--stub-library", str(ARCHIVE),
                            "--dry-run")
    assert rc == 0, err
    assert LINE not in rep and "stub       0x" in rep and "1 row" in rep


def test_emit_stub_has_nothing_to_emit(tmp_path, capsys):
    app = xip_only_app(tmp_path, FLASH)
    rc, _, err = run_pack(capsys, app, config(tmp_path, "daisy-seed-no-bl"),
                          "--emit-stub", str(tmp_path / "s.elf"), "--dry-run")
    assert rc == 1 and "nothing to load" in err
