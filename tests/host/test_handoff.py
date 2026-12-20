"""Tests for the hand-off state declarations (design 13.6a, 13.10 step 3):
the component key `state=`, the profile's [handoff] table, the app's
[stub] needs, the check, the report lines and the stub record."""

import subprocess
import sys

import pytest

import daisypack as dp
import stubvariants as sv
from conftest import PROFILE_DIR, ROOT, SCRIPT
from objbuild import archive, basic_library, component

APPS = ROOT / "build" / "apps" / "selftest"
APP_CFG = ROOT / "tests" / "apps" / "selftest"


def lib_of(tmp_path, *extra):
    p = tmp_path / "lib.a"
    p.write_bytes(archive(basic_library(*extra)))
    return dp.load_library(p)


def tagged(name, state, **kw):
    """A component with `state=` tags and one bring-up hook."""
    return (f"{name}.o", component(
        name, extra=f"state={state}\n" if state is not None else "",
        funcs=[(f"{name}_fn", [], False)],
        hooks=[("bringup", "00500", f"{name}_fn")], **kw))


def link(lib, comps, leaves=(), needs=()):
    req = dp.StubRequest(list(comps), launcher_leaves=list(leaves),
                         handoff_needs=list(needs))
    return dp.link_stub(lib, req).linked


# ---------------------------------------------------------------------------
# check-library: tag syntax

def test_check_library_accepts_good_tags(tmp_path):
    lib = lib_of(tmp_path, tagged("a", "fpu, d2sram-clocks,x1"))
    assert dp.check_library(lib) == []


@pytest.mark.parametrize("bad", ["FPU", "-fpu", "fp u", "fpu_x", "a.b"])
def test_check_library_rejects_bad_tags(tmp_path, bad):
    lib = lib_of(tmp_path, tagged("a", f"fpu, {bad}"))
    errs = dp.check_library(lib)
    assert any("state tag" in e and repr(bad.strip()) in e for e in errs), errs


# ---------------------------------------------------------------------------
# Profile and app config parsing

def profile_of(tmp_path, body):
    p = tmp_path / "p.toml"
    p.write_text('extends = "daisy-seed-stock-bl"\n' + body, encoding="utf-8")
    cfg = tmp_path / "app.toml"
    cfg.write_text('profile = "p.toml"\n', encoding="utf-8")
    return dp.load_config(cfg, [PROFILE_DIR]).profile


def test_profile_handoff_tables_are_optional_and_inherited(tmp_path):
    prof = dp.load_config(APP_CFG / "mixed-stock-bl.toml", [PROFILE_DIR]).profile
    assert prof.launcher_leaves == ["fpu", "d2sram-clocks", "bkpsram-access"]
    assert prof.needs == ["fpu"]
    nobl = dp.load_config(APP_CFG / "mixed-no-bl.toml", [PROFILE_DIR]).profile
    assert nobl.launcher_leaves == [] and nobl.needs == ["fpu"]
    # lists replace the parent's
    bare = profile_of(tmp_path, '[handoff]\nneeds = []\nlauncher_leaves = []\n')
    assert bare.needs == [] and bare.launcher_leaves == []
    # a profile with no [handoff] table anywhere has empty lists
    p = tmp_path / "none.toml"
    text = (PROFILE_DIR / "daisy-seed-stock-bl.toml").read_text(encoding="utf-8")
    p.write_text(text[:text.index("# Hand-off state")]
                 + text[text.index("[memory.itcm]"):], encoding="utf-8")
    cfg = tmp_path / "app2.toml"
    cfg.write_text('profile = "none.toml"\n', encoding="utf-8")
    prof = dp.load_config(cfg, [PROFILE_DIR]).profile
    assert prof.needs == [] and prof.launcher_leaves == []


def test_profile_handoff_rejects_bad_keys_and_tags(tmp_path):
    with pytest.raises(dp.DaisypackError, match=r"\[handoff\].*colour"):
        profile_of(tmp_path, '[handoff]\ncolour = []\n')
    with pytest.raises(dp.DaisypackError, match=r"bad state tag 'FPU'"):
        profile_of(tmp_path, '[handoff]\nneeds = ["FPU"]\n')
    with pytest.raises(dp.DaisypackError, match="list of state tags"):
        profile_of(tmp_path, '[handoff]\nlauncher_leaves = "fpu"\n')


def test_app_needs_replaces_the_profiles(tmp_path):
    cfg = tmp_path / "app.toml"
    cfg.write_text('profile = "daisy-seed-stock-bl"\n[stub]\nneeds = []\n',
                   encoding="utf-8")
    assert dp.load_config(cfg, [PROFILE_DIR]).profile.needs == []
    cfg.write_text('profile = "daisy-seed-stock-bl"\n[stub]\nneeds = ["sdram"]\n',
                   encoding="utf-8")
    assert dp.load_config(cfg, [PROFILE_DIR]).profile.needs == ["sdram"]
    cfg.write_text('profile = "daisy-seed-stock-bl"\n[stub]\nneeds = ["A"]\n',
                   encoding="utf-8")
    with pytest.raises(dp.DaisypackError, match="bad state tag"):
        dp.load_config(cfg, [PROFILE_DIR])


# ---------------------------------------------------------------------------
# The check and the report lines (synthetic library)

def test_report_lines_and_launcher_overlap(tmp_path):
    # a library whose core declares state, as the real one does
    members = [m for m in basic_library() if m[0] != "core.o"] + [
        ("core.o", component("core", stack=16, extra="state=vtor, msp\n",
                             funcs=[("daisypack_core",
                                     ["daisypack_fail", "dp_run_entry",
                                      "dp_decode"], True)])),
        tagged("clk", "d2sram-clocks"), tagged("fpu_c", "fpu"),
        tagged("plain", None)]
    p = tmp_path / "lib2.a"
    p.write_bytes(archive(members))
    lib = dp.load_library(p)
    lk = link(lib, ["clk", "fpu_c", "plain"], leaves=["fpu"], needs=["fpu"])
    rep = "\n".join(dp.format_handoff(lk))
    assert "state    set for the app: vtor (core), msp (core)" in rep
    assert "state    differs from launcher: d2sram-clocks (clk)" in rep
    assert "fpu (" not in rep.split("from launcher")[0]
    assert "state    from launcher: fpu (also fpu_c)" in rep
    assert "needs    fpu: launcher" in rep
    rec = "\n".join(f"state.{n}={', '.join(t)}" for n, t in lk.state)
    assert "state.core=vtor, msp" in rec and "state.plain" not in rec


def test_need_met_by_a_component(tmp_path):
    lib = lib_of(tmp_path, tagged("fpu_c", "fpu"))
    lk = link(lib, ["fpu_c"], leaves=[], needs=["fpu"])
    rep = dp.format_handoff(lk)
    assert "  needs    fpu: fpu_c" in rep
    assert "  state    from launcher: none" in rep
    assert "  state    differs from launcher: fpu (fpu_c)" in rep


def test_no_needs_and_no_tags(tmp_path):
    lib = lib_of(tmp_path)
    lk = link(lib, [])
    rep = dp.format_handoff(lk)
    assert rep == ["  state    set for the app: none",
                   "  state    differs from launcher: none",
                   "  state    from launcher: none",
                   "  needs    none"]


def test_missing_need_names_the_providing_component(tmp_path):
    lib = lib_of(tmp_path, tagged("fpu_c", "fpu"))
    with pytest.raises(dp.DaisypackError) as e:
        link(lib, [], needs=["fpu"])
    msg = str(e.value)
    assert "'fpu'" in msg and "fpu_c provides it" in msg
    assert "--stub-add fpu_c" in msg and "[stub]" in msg


def test_missing_need_with_no_provider(tmp_path):
    lib = lib_of(tmp_path)
    with pytest.raises(dp.DaisypackError) as e:
        link(lib, [], needs=["sdram"])
    msg = str(e.value)
    assert "'sdram'" in msg and "no component in lib.a provides it" in msg


def test_launcher_leaves_meets_the_need(tmp_path):
    lib = lib_of(tmp_path)
    lk = link(lib, [], leaves=["fpu"], needs=["fpu"])
    assert lk.needs == ["fpu"] and lk.launcher_leaves == ["fpu"]


# ---------------------------------------------------------------------------
# Through the CLI with the Daisy Seed archive

def pack(tmp_path, layout, host, cfg=None, *extra, stub=None):
    app = APPS / f"selftest-{layout}-{host}.elf"
    if not (sv.ARCHIVE.is_file() and app.is_file()):
        pytest.skip("Daisy Seed archive or selftest apps not built")
    out = tmp_path / "out.elf"
    stub_args = ["--stub", str(stub)] if stub else ["--stub-library", str(sv.ARCHIVE)]
    return subprocess.run(
        [sys.executable, str(SCRIPT), "pack", str(app), "-c",
         str(cfg or APP_CFG / f"{layout}-{host}.toml"), "--profile-dir",
         str(PROFILE_DIR), *stub_args, *extra, "-o", str(out)],
        capture_output=True, text=True, cwd=ROOT), out


def test_selftest_reports_both_profiles(tmp_path):
    r, out = pack(tmp_path, "sdram", "no-bl")
    assert r.returncode == 0, r.stderr
    rep = r.stdout
    assert "  state    set for the app: vtor (core), msp (core)" in rep
    assert ("  state    differs from launcher: d2sram-clocks (ds_d2sram_clock), "
            "bkpsram-access (ds_boot_info, ds_bkp), boot-info (ds_boot_info), "
            "fpu (ds_fpu_enable), sdram (ds_sdram_16mx32)") in rep
    assert "  state    from launcher: none" in rep
    assert "  needs    fpu: ds_fpu_enable" in rep
    r, out2 = pack(tmp_path, "mixed", "stock-bl")
    assert r.returncode == 0, r.stderr
    rep = r.stdout
    # the stock bootloader leaves these set (measured); the stub's components
    # that also set them are shown with "also"
    assert "  state    differs from launcher: none\n" in rep
    assert ("  state    from launcher: fpu, d2sram-clocks (also "
            "ds_d2sram_clock), bkpsram-access (also ds_bkp)\n") in rep
    assert "  needs    fpu: launcher" in rep
    info = subprocess.run([sys.executable, str(SCRIPT), "info", str(out2)],
                          capture_output=True, text=True)
    assert info.returncode == 0 and "all checks OK" in info.stdout
    assert "state.ds_d2sram_clock=d2sram-clocks" in info.stdout
    assert "launcher_leaves=fpu" in info.stdout and "needs=fpu" in info.stdout
    rec = dp.stub_record(dp.read_elf(out2))
    assert rec.startswith("daisypack-stub-record=1\n")


def test_app_needs_empty_on_a_profile_that_would_fail(tmp_path):
    # no-bl with its FPU component removed: the profile's need is unmet ...
    r, _ = pack(tmp_path, "mixed", "no-bl", None, "--stub-remove", "ds_fpu_enable")
    assert r.returncode == 1
    assert "needs hand-off state 'fpu'" in r.stderr
    # ... a library component provides it, so the message says how to add it
    assert "ds_fpu_enable provides it" in r.stderr
    assert "--stub-add ds_fpu_enable" in r.stderr
    # an app that does not use the FPU says so, and packs
    cfg = tmp_path / "app.toml"
    cfg.write_text((APP_CFG / "mixed-no-bl.toml").read_text(encoding="utf-8")
                   + '\n[stub]\nneeds = []\n', encoding="utf-8")
    r, _ = pack(tmp_path, "mixed", "no-bl", cfg, "--stub-remove", "ds_fpu_enable")
    assert r.returncode == 0, r.stderr
    assert "  needs    none" in r.stdout


def test_prebuilt_stub_is_not_checked(tmp_path):
    ref = sv.stub_elf("daisy-seed-stock-bl")
    if not ref.is_file():
        pytest.skip("prebuilt stub not built")
    r, _ = pack(tmp_path, "mixed", "stock-bl", None, stub=ref)
    assert r.returncode == 0, r.stderr
    assert ("  needs    not checked: stub not linked from a component library"
            in r.stdout)
    assert "state    set for the app" not in r.stdout
