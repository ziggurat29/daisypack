import os
import struct
import subprocess
import sys
import zlib

import pytest

import daisypack as dp
from conftest import PROFILE_DIR, SCRIPT
from elfbuild import Sec, write_elf
from stubbuild import write_stub

AXI = 0x24000000
QSPI = 0x90040000


STORED = '[defaults]\nmethod = "stored"'


def vec(sp=0x24080000, reset=0x24000101):
    return struct.pack("<II", sp, reset) + b"\0" * 0xF8


def ramapp_secs(text=b"\x11" * 0x300):
    return [Sec(".isr_vector", AXI, vec()), Sec(".text", AXI + 0x100, text)]


SYMS = [("g_pfnVectors", AXI, ".isr_vector")]


def xipapp_secs():
    return [Sec(".isr_vector", QSPI, vec(0x20020000, 0x90040101)),
            Sec(".text", QSPI + 0x100, b"\x22" * 0x200)]


XIP_SYMS = [("g_pfnVectors", QSPI, ".isr_vector")]


def make(tmp_path, secs, syms, toml="", profile="daisy-seed-stock-bl", dry=True):
    elf = write_elf(tmp_path / "a.elf", secs, syms)
    cfg = tmp_path / "app.toml"
    cfg.write_text(f'profile = "{profile}"\n{toml}\n', encoding="utf-8")
    config = dp.load_config(cfg, [PROFILE_DIR])
    e = dp.read_elf(elf)
    stub = dp.resolve_stub(config, e, None, dry)
    return dp.plan(e, config, stub), config


def cfg_error(tmp_path, toml, profile="daisy-seed-stock-bl"):
    cfg = tmp_path / "app.toml"
    cfg.write_text(f'profile = "{profile}"\n{toml}\n', encoding="utf-8")
    return dp.load_config(cfg, [PROFILE_DIR])


# ---- ELF reading / LMA

def test_lma_derivation_at_gt(tmp_path):
    secs = [Sec(".text", AXI, b"\x01" * 0x100, group="g"),
            Sec(".data", 0x20000000, b"\x02" * 0x40, group="g"),
            Sec(".bss", 0x20001000, nobits=0x500)]
    p = write_elf(tmp_path / "a.elf", secs, [])
    elf = dp.read_elf(p)
    loadable = {s.name: s for s in dp.loadable_sections(elf)}
    assert set(loadable) == {".text", ".data"}  # NOBITS ignored
    assert loadable[".data"].addr == 0x20000000
    assert loadable[".data"].lma == AXI + 0x100


def test_symbols_and_sections(tmp_path):
    p = write_elf(tmp_path / "a.elf", ramapp_secs(), SYMS)
    elf = dp.read_elf(p)
    assert elf.symbols["g_pfnVectors"] == AXI
    assert [s.name for s in elf.sections][1:3] == [".isr_vector", ".text"]


def test_refuse_elf64_and_bigendian(tmp_path):
    p = tmp_path / "x.elf"
    p.write_bytes(b"\x7fELF\x02\x01" + b"\0" * 60)
    with pytest.raises(dp.DaisypackError, match="ELF64"):
        dp.read_elf(p)
    p.write_bytes(b"\x7fELF\x01\x02" + b"\0" * 60)
    with pytest.raises(dp.DaisypackError, match="big-endian"):
        dp.read_elf(p)


def test_alloc_section_outside_pt_load(tmp_path):
    p = write_elf(tmp_path / "a.elf", ramapp_secs(), SYMS)
    elf = dp.read_elf(p)
    elf.segments.clear()
    with pytest.raises(dp.DaisypackError, match="no PT_LOAD"):
        dp.loadable_sections(elf)


# ---- planning

def test_all_ram_synthesised_vector(tmp_path):
    lay, _ = make(tmp_path, ramapp_secs(), SYMS, '[defaults]\nmethod = "stored"')
    assert lay.vector_kind == "synthesised"
    assert lay.vector_addr == QSPI
    assert lay.stub_start == QSPI + 8
    assert lay.stub_end == QSPI + 8 + 1024
    assert lay.header_addr == lay.stub_end
    assert len(lay.rows) == 1  # .isr_vector + .text merged
    r = lay.rows[0]
    assert (r.lma, r.size, r.names) == (AXI, 0x400, [".isr_vector", ".text"])
    assert r.src == lay.table_addr + dp.ROW_SIZE
    assert lay.image_end == r.src + r.src_size
    rep = dp.format_report(lay)
    assert "not built" in rep and "synthesised" in rep
    assert lay.vector_words[0] == 0x20020000          # scratch top = stub SP
    assert "sp 0x20020000 accepted" in rep


# ---- stub scratch (top of the profile's [scratch] memory; estimated sizes)

def test_scratch_reported_lz4(tmp_path):
    lay, _ = make(tmp_path, ramapp_secs(), SYMS)      # default lz4
    sc = lay.scratch
    assert (sc.start, sc.end, sc.memory) == (0x20020000 - 256, 0x20020000, "dtcm")
    assert sc.work == 0 and sc.estimated
    rep = dp.format_report(lay)
    assert "scratch    0x2001FF00 .. 0x20020000   top of dtcm, 256 B" in rep
    assert "no decoder work area" in rep and "estimate" in rep


def test_scratch_grows_for_deflate(tmp_path):
    lay, _ = make(tmp_path, ramapp_secs(), SYMS, '[defaults]\nmethod = "deflate"')
    sc = lay.scratch
    assert sc.size == 256 + 2048 and sc.work_method == "deflate"
    assert "deflate work 2,048 B" in dp.format_report(lay)


def test_scratch_shares_bss_and_copy_dest(tmp_path):
    secs = ramapp_secs() + [
        Sec(".data", 0x2001FF80, b"\x33" * 0x20, lma=AXI + 0x400),
        Sec(".bss", 0x2001FFA0, nobits=0x60)]
    lay, _ = make(tmp_path, secs, SYMS)
    assert [n for n, _ in lay.scratch.shares] == [".bss", ".data"]
    assert "shares .bss (app startup re-creates it" in dp.format_report(lay)


def test_scratch_overlapping_row_rejected(tmp_path):
    secs = ramapp_secs() + [Sec(".dtcm_data", 0x2001FFC0, b"\x44" * 0x40)]
    with pytest.raises(dp.DaisypackError, match="overwrite what it loads"):
        make(tmp_path, secs, SYMS)


def test_scratch_overlapping_noinit_rejected(tmp_path):
    secs = ramapp_secs() + [Sec(".noinit", 0x2001FFC0, nobits=0x40)]
    with pytest.raises(dp.DaisypackError, match="survive into the app"):
        make(tmp_path, secs, SYMS)


def test_scratch_zeroed_nobits_is_a_row_so_rejected(tmp_path):
    secs = ramapp_secs() + [Sec(".noinit", 0x2001FFC0, nobits=0x40)]
    with pytest.raises(dp.DaisypackError, match="overwrite what it loads"):
        make(tmp_path, secs, SYMS, '[sections.".noinit"]\nzero = true')


def test_xip_patched(tmp_path):
    secs = xipapp_secs() + [Sec(".data", AXI, b"\x33" * 0x80)]
    lay, _ = make(tmp_path, secs, XIP_SYMS, '[defaults]\nmethod = "stored"')
    assert lay.vector_kind == "patched"
    assert lay.xip_runs == [(QSPI, QSPI + 0x300, [".isr_vector", ".text"])]
    assert lay.stub_start == QSPI + 0x300
    assert lay.app_reset == 0x90040101
    assert lay.vector_words[0] == 0x20020000
    assert [r.names for r in lay.rows] == [[".data"]]
    assert "sp 0x20020000 accepted" in dp.format_report(lay)


def test_region_base_other_content(tmp_path):
    secs = [Sec(".rodata", QSPI, b"\0" * 0x40), Sec(".isr_vector", QSPI + 0x40, vec())]
    syms = [("g_pfnVectors", QSPI + 0x40, ".isr_vector")]
    with pytest.raises(dp.DaisypackError, match="not the app vector table"):
        make(tmp_path, secs, syms)


def test_xip_outside_region(tmp_path):
    secs = xipapp_secs() + [Sec(".rodata", 0x90000000, b"\0" * 16)]
    with pytest.raises(dp.DaisypackError, match="outside the output region"):
        make(tmp_path, secs, XIP_SYMS)


def test_row_into_unavailable_ram(tmp_path):
    secs = ramapp_secs() + [Sec(".dma", 0x38000000, b"\0" * 16)]
    with pytest.raises(dp.DaisypackError, match="debugger's flash-loader scratch"):
        make(tmp_path, secs, SYMS)


def test_unmapped_lma(tmp_path):
    secs = ramapp_secs() + [Sec(".weird", 0x50000000, b"\0" * 16)]
    with pytest.raises(dp.DaisypackError, match=r"\.weird.*0x50000000"):
        make(tmp_path, secs, SYMS)


def test_qspi_tail_unmapped(tmp_path):
    secs = xipapp_secs() + [Sec(".tail", 0x907FF000, b"\0" * 16)]
    with pytest.raises(dp.DaisypackError, match="beyond the usable limit"):
        make(tmp_path, secs, XIP_SYMS)


def test_method_on_xip_section(tmp_path):
    with pytest.raises(dp.DaisypackError, match="never compressed"):
        make(tmp_path, xipapp_secs(), XIP_SYMS,
             '[sections.".text"]\nmethod = "stored"')


def test_xip_verify_row(tmp_path):
    lay, _ = make(tmp_path, xipapp_secs(), XIP_SYMS,
                  '[sections.".text"]\nverify = true')
    (r,) = lay.rows
    assert (r.method_id, r.lma, r.src, r.size) == (0, QSPI + 0x100, QSPI + 0x100, 0x200)


def test_unknown_section_in_config(tmp_path):
    with pytest.raises(dp.DaisypackError, match="no such section"):
        make(tmp_path, ramapp_secs(), SYMS, '[sections.".nope"]\nmethod = "stored"')


def test_vector_vma_ne_lma(tmp_path):
    secs = [Sec(".text", AXI, b"\0" * 0x100, group="g"),
            Sec(".isr_vector", 0x20000000, vec(), group="g")]
    syms = [("g_pfnVectors", 0x20000000, ".isr_vector")]
    with pytest.raises(dp.DaisypackError, match="VMA == LMA"):
        make(tmp_path, secs, syms, STORED)


def test_missing_vectors_symbol(tmp_path):
    with pytest.raises(dp.DaisypackError, match="g_pfnVectors"):
        make(tmp_path, ramapp_secs(), [], STORED)


def test_host_rule_rejects_entry(tmp_path):
    secs = xipapp_secs()
    secs[0] = Sec(".isr_vector", QSPI, vec(0x90000100, 0x90040101))  # SP in QSPI
    with pytest.raises(dp.DaisypackError, match="initial SP"):
        make(tmp_path, secs, XIP_SYMS)


# ---- config

def test_config_unknown_keys(tmp_path):
    with pytest.raises(dp.DaisypackError, match="unknown key 'bogus'"):
        cfg_error(tmp_path, "bogus = 1")
    with pytest.raises(dp.DaisypackError, match="unknown key 'x'"):
        cfg_error(tmp_path, "[defaults]\nx = 1")


def test_unknown_method(tmp_path):
    with pytest.raises(dp.DaisypackError, match="unknown method"):
        cfg_error(tmp_path, '[defaults]\nmethod = "zip"')


def test_widening_rejected_narrowing_accepted(tmp_path):
    with pytest.raises(dp.DaisypackError, match="widens"):
        cfg_error(tmp_path, "[region]\nlimit = 0x90800000")
    with pytest.raises(dp.DaisypackError, match="widens"):
        cfg_error(tmp_path, "[memory.qspi]\nlimit = 0x90800000")
    with pytest.raises(dp.DaisypackError, match="no memory range"):
        cfg_error(tmp_path, "[memory.nope]\nlimit = 0x1000")
    c = cfg_error(tmp_path, "[region]\nlimit = 0x90100000\n[memory.qspi]\nlimit = 0x90200000")
    assert c.profile.region_limit == 0x90100000
    assert c.profile.memory["qspi"].limit == 0x90200000


def test_extends_merge(tmp_path):
    c = cfg_error(tmp_path, "", profile="daisy-seed-no-bl")
    p = c.profile
    assert p.memory["axi_sram"].start == AXI          # inherited
    assert p.memory["flash"].available                 # overridden
    assert not p.memory["qspi"].available
    assert p.sp_reject == [] and p.entry_accept == []
    assert p.region_start == 0x08000000
    assert p.stub is None and p.stub_library.name == "daisy-seed.a"   # inherited
    assert "ds_fail_blink" in p.components                             # replaced


def test_extends_cycle(tmp_path):
    (tmp_path / "a.toml").write_text('extends = "b"\n', encoding="utf-8")
    (tmp_path / "b.toml").write_text('extends = "a"\n', encoding="utf-8")
    cfg = tmp_path / "app.toml"
    cfg.write_text('profile = "a"\n', encoding="utf-8")
    with pytest.raises(dp.DaisypackError, match="cycle"):
        dp.load_config(cfg, [tmp_path])


def test_profile_not_found_lists_dirs(tmp_path):
    cfg = tmp_path / "app.toml"
    cfg.write_text('profile = "nope"\n', encoding="utf-8")
    with pytest.raises(dp.DaisypackError, match="nope.*searched.*" + str(tmp_path).replace("\\", ".")):
        dp.load_config(cfg, [tmp_path])


def test_no_bl_plan_in_flash(tmp_path):
    lay, _ = make(tmp_path, ramapp_secs(), SYMS, '[defaults]\nmethod = "stored"',
                  profile="daisy-seed-no-bl")
    assert lay.vector_addr == 0x08000000
    assert lay.host_lines == ["no acceptance rules in this profile"]


# ---- reserves, overflow

def test_reserve_intersects(tmp_path):
    toml = '[defaults]\nmethod = "stored"\n[reserve.settings]\nstart = 0x90040100\nsize = 0x100'
    with pytest.raises(dp.DaisypackError, match="reserve 'settings'"):
        make(tmp_path, ramapp_secs(), SYMS, toml)


def test_reserve_clear_reported(tmp_path):
    toml = '[defaults]\nmethod = "stored"\n[reserve]\nsettings = { start = 0x907F0000, size = 0x10000 }'
    lay, _ = make(tmp_path, ramapp_secs(), SYMS, toml)
    assert "reserved   settings 0x907F0000 .. 0x90800000   clear" in dp.format_report(lay)


def test_region_overflow(tmp_path):
    toml = '[defaults]\nmethod = "stored"\n[region]\nlimit = 0x90040800'
    with pytest.raises(dp.DaisypackError, match=r"exceeds region limit .* by [\d,]+ B"):
        make(tmp_path, ramapp_secs(), SYMS, toml)


# ---- rows and methods

def test_merge_and_non_merge(tmp_path):
    secs = [Sec(".isr_vector", AXI, vec()),
            Sec(".a", AXI + 0x100, b"\1" * 0x40),
            Sec(".b", AXI + 0x140, b"\2" * 0x40),       # adjacent, same method: merges
            Sec(".c", AXI + 0x200, b"\3" * 0x40),       # gap: separate row
            Sec(".d", AXI + 0x240, b"\4" * 0x40)]       # adjacent but different method
    toml = '[defaults]\nmethod = "stored"\n[sections.".d"]\nmethod = "deflate"'
    lay, _ = make(tmp_path, secs, SYMS, toml)
    assert [r.names for r in lay.rows] == [[".isr_vector", ".a", ".b"], [".c"], [".d"]]
    assert [r.method for r in lay.rows] == ["stored", "stored", "deflate"]


def test_stored_and_deflate_sizes(tmp_path):
    text = bytes(range(256)) * 8 + b"\0" * 2000
    secs = ramapp_secs(text)
    lay, _ = make(tmp_path, secs, SYMS, '[defaults]\nmethod = "stored"')
    raw_total = 0x100 + len(text)
    assert lay.rows[0].src_size == raw_total
    lay, _ = make(tmp_path, secs, SYMS, '[defaults]\nmethod = "deflate"')
    r = lay.rows[0]
    assert r.src_size < raw_total
    d = zlib.decompressobj(-15)
    assert d.decompress(r.payload) + d.flush() == vec() + text
    assert "deflate" in dp.format_report(lay)


def test_lz4_method(tmp_path):
    lay, _ = make(tmp_path, ramapp_secs(), SYMS, '[defaults]\nmethod = "lz4"')
    r = lay.rows[0]
    assert r.method == "lz4"
    assert dp.unpack_row(2, r.payload, 0x100 + 0x300) == vec() + b"\x11" * 0x300


def test_default_method_is_lz4(tmp_path):
    lay, _ = make(tmp_path, ramapp_secs(), SYMS)
    assert lay.rows[0].method == "lz4"


# ---- CLI

def run_cli(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args],
                          capture_output=True, text=True)


def test_cli_exit_codes(tmp_path):
    elf = write_elf(tmp_path / "a.elf", ramapp_secs(), SYMS)
    cfg = tmp_path / "app.toml"
    cfg.write_text('profile = "daisy-seed-stock-bl"\n[defaults]\nmethod = "deflate"\n',
                   encoding="utf-8")
    mp = tmp_path / "map.txt"
    base = ["pack", str(elf), "-c", str(cfg), "--profile-dir", str(PROFILE_DIR)]
    r = run_cli(*base, "--dry-run", "--map", str(mp))
    assert r.returncode == 0, r.stderr
    assert "region     0x90040000" in r.stdout
    assert mp.read_text(encoding="utf-8") == r.stdout

    r = run_cli(*base)  # real run without -o: the output is a.packed.elf
    assert r.returncode == 1
    assert "-o OUT.elf is required" not in r.stderr
    assert not (tmp_path / "a.packed.elf").exists()

    r = run_cli(*base, "-o", str(tmp_path / "out.elf"))
    assert r.returncode == 1
    assert "not found" in r.stderr  # stub missing is an error in a real run
    assert not (tmp_path / "out.elf").exists()

    cfg.write_text('profile = "nope"\n', encoding="utf-8")
    r = run_cli(*base, "--dry-run")
    assert r.returncode == 1 and r.stderr.startswith("daisypack: error:")

    assert run_cli("pack").returncode == 2
    assert run_cli("info", str(elf)).returncode == 1


def test_cli_real_run_with_stub(tmp_path):
    _, slay = write_stub(tmp_path / "stub.elf")
    (tmp_path / "p.toml").write_text(
        'stub = "stub.elf"\nvectors = "g_pfnVectors"\n[scratch]\nmemory = "ram"\nplace = "top"\n'
        '[memory.ram]\nkind = "ram"\nstart = 0x24000000\nsize = 0x80000\n'
        '[memory.nv]\nkind = "nv"\nstart = 0x90000000\nsize = 0x800000\n'
        '[region]\nstart = 0x90040000\nlimit = 0x90100000\n', encoding="utf-8")
    elf = write_elf(tmp_path / "a.elf", ramapp_secs(), SYMS)
    cfg = tmp_path / "app.toml"
    cfg.write_text('profile = "p.toml"\n[defaults]\nmethod = "stored"\n',
                   encoding="utf-8")
    out = tmp_path / "out.elf"
    dry = run_cli("pack", str(elf), "-c", str(cfg), "--dry-run")
    r = run_cli("pack", str(elf), "-c", str(cfg), "-o", str(out))
    assert r.returncode == 0, r.stderr
    end = 0x90040008 + slay["size"]
    assert f"stub       0x90040008 .. 0x{end:08X}   stub.elf" in r.stdout
    assert "decodes lz4, stored, xip, zero" in r.stdout
    assert "stack 200 B" in r.stdout and "estimate" not in r.stdout
    assert "image_crc 0x" in r.stdout and "fill 0xFF" in r.stdout
    assert dry.stdout == r.stdout     # a dry run reports exactly what a real run does
    assert dp.read_elf(out).entry == 0x90040009


TEMPLATE_STUB = SCRIPT.parents[2] / "build" / "stubs" / "template" / "template.elf"


def test_cli_stub_override(tmp_path):
    if not TEMPLATE_STUB.exists():
        pytest.skip("template stub not built")
    elf = write_elf(tmp_path / "a.elf", ramapp_secs(), SYMS)
    cfg = tmp_path / "app.toml"
    cfg.write_text('profile = "daisy-seed-stock-bl"\n[defaults]\nmethod = "stored"\n',
                   encoding="utf-8")
    out = tmp_path / "out.elf"
    base = ["pack", str(elf), "-c", str(cfg), "--profile-dir", str(PROFILE_DIR)]
    # without --stub the profile's (unbuilt) stub is missing: a real run fails
    assert run_cli(*base, "-o", str(out)).returncode == 1
    # relative to the cwd (the repo root here; tmp may be on another drive)
    r = subprocess.run([sys.executable, str(SCRIPT), *base, "--stub",
                        "build/stubs/template/template.elf", "-o", str(out)],
                       capture_output=True, text=True, cwd=SCRIPT.parents[2])
    assert r.returncode == 0, r.stderr
    assert "template.elf (" in r.stdout and "'template'" in r.stdout
    assert "not built" not in r.stdout
    info = run_cli("info", str(out))
    assert info.returncode == 0 and "all checks OK" in info.stdout
    # a dry run reads the override too (real sizes, no estimate)
    dry = run_cli(*base, "--stub", str(TEMPLATE_STUB), "--dry-run")
    assert dry.returncode == 0 and dry.stdout == r.stdout


def test_cli_stub_override_missing(tmp_path):
    elf = write_elf(tmp_path / "a.elf", ramapp_secs(), SYMS)
    cfg = tmp_path / "app.toml"
    cfg.write_text('profile = "daisy-seed-stock-bl"\n', encoding="utf-8")
    r = run_cli("pack", str(elf), "-c", str(cfg), "--profile-dir", str(PROFILE_DIR),
                "--stub", str(tmp_path / "nope.elf"), "--dry-run")
    assert r.returncode == 1
    assert "--stub" in r.stderr and "not found" in r.stderr


# ---- zero-fill and startup duties

def _zero_secs():
    return ramapp_secs() + [
        Sec(".data", 0x20000000, b"\x33" * 0x20, lma=AXI + 0x400),
        Sec(".bss", 0x20000100, nobits=0x200),
        Sec(".dtcm_bss", 0x20010000, nobits=0x80),
        Sec(".noinit", 0x30000000, nobits=0x40)]


def test_zero_is_opt_in_and_startup_duties_listed(tmp_path):
    lay, _ = make(tmp_path, _zero_secs(), SYMS, STORED)
    assert not any(r.method == "zero" for r in lay.rows)
    names = [n for n, _ in lay.startup]
    assert names == [".data", ".bss", ".dtcm_bss", ".noinit"]
    report = dp.format_report(lay)
    assert "left to app .data" in report
    assert "copy 0x24000400 -> 0x20000000" in report


def test_zero_row(tmp_path):
    toml = STORED + '\n[sections.".dtcm_bss"]\nzero = true\n'
    lay, _ = make(tmp_path, _zero_secs(), SYMS, toml)
    z = [r for r in lay.rows if r.method == "zero"]
    assert len(z) == 1
    r = z[0]
    assert (r.lma, r.size, r.src_size, r.method_id) == (0x20010000, 0x80, 0, 4)
    assert r.payload == b""
    assert ".dtcm_bss" not in [n for n, _ in lay.startup]
    assert "zero       0x20010000 .. 0x20010080" in dp.format_report(lay)
    # payload placement is unaffected by the zero row
    payload_end = max(x.src + x.src_size for x in lay.rows if x.method == "stored")
    assert lay.image_end == payload_end


def test_zero_adjacent_rows_merge(tmp_path):
    secs = ramapp_secs() + [Sec(".a_bss", 0x20000000, nobits=0x10),
                            Sec(".b_bss", 0x20000010, nobits=0x20)]
    toml = (STORED + '\n[sections.".a_bss"]\nzero = true\n'
            '[sections.".b_bss"]\nzero = true\n')
    lay, _ = make(tmp_path, secs, SYMS, toml)
    z = [r for r in lay.rows if r.method == "zero"]
    assert len(z) == 1 and z[0].size == 0x30 and z[0].names == [".a_bss", ".b_bss"]


def test_zero_on_progbits_rejected(tmp_path):
    toml = STORED + '\n[sections.".text"]\nzero = true\n'
    with pytest.raises(dp.DaisypackError, match="NOBITS"):
        make(tmp_path, _zero_secs(), SYMS, toml)


def test_zero_with_method_rejected(tmp_path):
    with pytest.raises(dp.DaisypackError, match="exclusive"):
        cfg_error(tmp_path, '[sections.".bss"]\nzero = true\nmethod = "stored"\n')


def test_zero_in_unavailable_ram_rejected(tmp_path):
    secs = ramapp_secs() + [Sec(".bk", 0x38800000, nobits=0x10)]
    toml = STORED + '\n[sections.".bk"]\nzero = true\n'
    with pytest.raises(dp.DaisypackError, match="boot_info"):
        make(tmp_path, secs, SYMS, toml)


def test_zero_overlapping_payload_rejected(tmp_path):
    secs = ramapp_secs() + [Sec(".clash", AXI + 0x200, nobits=0x10)]
    toml = STORED + '\n[sections.".clash"]\nzero = true\n'
    with pytest.raises(dp.DaisypackError, match="overlap"):
        make(tmp_path, secs, SYMS, toml)


# ---- optional external ELF

@pytest.mark.skipif(not os.environ.get("DAISYPACK_TEST_ELF"), reason="DAISYPACK_TEST_ELF unset")
def test_external_elf(tmp_path):
    cfg = tmp_path / "app.toml"
    cfg.write_text('profile = "daisy-seed-stock-bl"\n[defaults]\nmethod = "deflate"\n',
                   encoding="utf-8")
    config = dp.load_config(cfg, [PROFILE_DIR])
    elf = dp.read_elf(os.environ["DAISYPACK_TEST_ELF"])
    lay = dp.plan(elf, config, dp.resolve_stub(config, elf, None, True))
    report = dp.format_report(lay)
    print(report)
    assert lay.rows, report
