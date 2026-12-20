"""Tests for the interrupt hand-off policy (design 13.6, 13.10 step 3): the
key `irq` (profile [handoff], app [stub]), the component irq_quiesce the
policy `quiesce` adds, and the report line and stub record."""

import subprocess
import sys

import pytest

import daisypack as dp
import stubvariants as sv
from conftest import PROFILE_DIR, ROOT, SCRIPT
from objbuild import archive, basic_library, component
from test_handoff import APP_CFG, pack

NAME = "irq_quiesce"


def quiesce_member():
    """A stand-in with the real component's metadata: a hand-off hook at 800
    and the state tag irq-quiet."""
    return (f"{NAME}.o", component(
        NAME, extra="state=irq-quiet\n", funcs=[("iq_fn", [], False)],
        hooks=[("handoff", "00800", "iq_fn")]))


def lib_of(tmp_path, with_component=True):
    p = tmp_path / "lib.a"
    p.write_bytes(archive(basic_library(*([quiesce_member()]
                                          if with_component else []))))
    return dp.load_library(p)


def link(lib, irq="restore", add=(), remove=()):
    req = dp.StubRequest([], list(add), list(remove), irq=irq)
    return dp.link_stub(lib, req).linked


# ---------------------------------------------------------------------------
# Parsing

def config_of(tmp_path, profile_body="", app_body=""):
    p = tmp_path / "p.toml"
    p.write_text('extends = "daisy-seed-stock-bl"\n' + profile_body,
                 encoding="utf-8")
    cfg = tmp_path / "app.toml"
    cfg.write_text('profile = "p.toml"\n' + app_body, encoding="utf-8")
    return dp.load_config(cfg, [PROFILE_DIR])


def test_irq_is_restore_by_default():
    for host in ("stock-bl", "no-bl"):
        cfg = dp.load_config(APP_CFG / f"mixed-{host}.toml", [PROFILE_DIR])
        assert cfg.profile.irq == "restore"
    # the Daisy profiles say so explicitly
    for f in ("daisy-seed-stock-bl.toml", "daisy-seed-no-bl.toml"):
        text = (ROOT / "src/stubs/daisy-seed/profiles" / f).read_text(encoding="utf-8")
        assert 'irq = "restore"' in text, f


def test_a_profile_without_the_key_is_restore(tmp_path):
    p = tmp_path / "bare.toml"
    text = (ROOT / "src/stubs/daisy-seed/profiles/daisy-seed-stock-bl.toml"
            ).read_text(encoding="utf-8")
    p.write_text("\n".join(ln for ln in text.splitlines()
                           if not ln.startswith("irq =")) + "\n",
                 encoding="utf-8")
    cfg = tmp_path / "app.toml"
    cfg.write_text('profile = "bare.toml"\n', encoding="utf-8")
    c = dp.load_config(cfg, [PROFILE_DIR, str(p.parent)])
    assert c.profile.irq == "restore"


def test_profile_sets_the_policy(tmp_path):
    assert config_of(tmp_path, '[handoff]\nirq = "quiesce"\n').profile.irq == "quiesce"
    # a [handoff] with the lists only leaves the inherited policy alone
    assert config_of(tmp_path, '[handoff]\nneeds = []\n').profile.irq == "restore"


def test_app_replaces_the_policy(tmp_path):
    c = config_of(tmp_path, "", '[stub]\nirq = "quiesce"\n')
    assert c.profile.irq == "quiesce"
    c = config_of(tmp_path, '[handoff]\nirq = "quiesce"\n', '[stub]\nirq = "restore"\n')
    assert c.profile.irq == "restore"


@pytest.mark.parametrize("bad", ['"masked"', '"Quiesce"', '""', "1", "true",
                                 '["quiesce"]'])
def test_bad_policy_names_the_allowed_ones(tmp_path, bad):
    for kw in ({"profile_body": f"[handoff]\nirq = {bad}\n"},
               {"app_body": f"[stub]\nirq = {bad}\n"}):
        with pytest.raises(dp.DaisypackError) as e:
            config_of(tmp_path, **kw)
        msg = str(e.value)
        assert "irq" in msg and "'restore'" in msg and "'quiesce'" in msg, msg


# ---------------------------------------------------------------------------
# The linker (synthetic library)

def test_quiesce_adds_the_component(tmp_path):
    lk = link(lib_of(tmp_path), "quiesce")
    assert NAME in lk.order
    assert lk.why[NAME] == "irq policy quiesce"
    assert lk.irq == "quiesce"
    assert dp.format_irq(lk) == [
        "  irq      quiesce (irq_quiesce): SysTick stopped, NVIC lines "
        "disabled and cleared; PRIMASK as the launcher left it"]
    assert "irq=quiesce\n" in lk.record
    assert (NAME, ["irq-quiet"]) in lk.state
    assert lk.hooks["handoff"] == [("iq_fn", NAME, "00800")]


def test_restore_adds_nothing(tmp_path):
    lk = link(lib_of(tmp_path), "restore")
    assert NAME not in lk.order
    assert dp.format_irq(lk) == [
        "  irq      restore: PRIMASK as the launcher left it; "
        "interrupt sources untouched"]
    assert "irq=restore\n" in lk.record


def test_restore_with_the_component_added_by_hand(tmp_path):
    lk = link(lib_of(tmp_path), "restore", add=[NAME])
    assert NAME in lk.order and lk.why[NAME] == "added"
    [line] = dp.format_irq(lk)
    assert line.startswith("  irq      restore, but irq_quiesce added: SysTick stopped")
    assert "irq=restore\n" in lk.record


def test_quiesce_and_add_by_hand_is_fine(tmp_path):
    lk = link(lib_of(tmp_path), "quiesce", add=[NAME])
    assert lk.order.count(NAME) == 1
    assert dp.format_irq(lk)[0].startswith("  irq      quiesce (irq_quiesce):")


def test_quiesce_needs_the_component_in_the_library(tmp_path):
    with pytest.raises(dp.DaisypackError) as e:
        link(lib_of(tmp_path, with_component=False), "quiesce")
    msg = str(e.value)
    assert "irq = quiesce" in msg and NAME in msg and "lib.a" in msg


def test_quiesce_with_the_component_removed_is_a_contradiction(tmp_path):
    with pytest.raises(dp.DaisypackError) as e:
        link(lib_of(tmp_path), "quiesce", remove=[NAME])
    assert "contradicts" in str(e.value) and NAME in str(e.value)
    # removing it under restore is fine (it was never in)
    lk = link(lib_of(tmp_path), "restore", remove=[NAME])
    assert NAME not in lk.order


def test_unknown_policy_in_a_request_is_refused(tmp_path):
    with pytest.raises(dp.DaisypackError, match="irq policy 'masked'"):
        link(lib_of(tmp_path), "masked")


# ---------------------------------------------------------------------------
# Through the CLI with the Daisy Seed archive

def quiesce_cfg(tmp_path, layout="mixed", host="stock-bl"):
    cfg = tmp_path / "app.toml"
    cfg.write_text((APP_CFG / f"{layout}-{host}.toml").read_text(encoding="utf-8")
                   + '\n[stub]\nirq = "quiesce"\n', encoding="utf-8")
    return cfg


@pytest.mark.parametrize("host", ["stock-bl", "no-bl"])
def test_quiesce_through_the_cli(tmp_path, host):
    r, out = pack(tmp_path, "mixed", host, quiesce_cfg(tmp_path, "mixed", host))
    assert r.returncode == 0, r.stderr
    rep = r.stdout
    assert "irq_quiesce" in rep and "irq policy quiesce" in rep
    assert ("  irq      quiesce (irq_quiesce): SysTick stopped, NVIC lines "
            "disabled and cleared; PRIMASK as the launcher left it\n") in rep
    assert "  state    differs from launcher: " in rep and "irq-quiet (irq_quiesce)" in rep
    assert "irq_quiesce 00800" in rep
    # the cache maintenance stays the last hand-off hook
    hand = next(ln for ln in rep.splitlines() if ln.startswith("  handoff"))
    assert hand.index("irq_quiesce") < hand.index("ds_cache_handoff 99999")
    info = subprocess.run([sys.executable, str(SCRIPT), "info", str(out)],
                          capture_output=True, text=True)
    assert info.returncode == 0 and "all checks OK" in info.stdout
    assert "irq=quiesce" in info.stdout
    assert "state.irq_quiesce=irq-quiet" in info.stdout


@pytest.mark.parametrize("host", ["stock-bl", "no-bl"])
def test_default_report_says_restore(tmp_path, host):
    r, out = pack(tmp_path, "mixed", host)
    assert r.returncode == 0, r.stderr
    assert ("  irq      restore: PRIMASK as the launcher left it; "
            "interrupt sources untouched\n") in r.stdout
    assert "irq_quiesce" not in r.stdout
    info = subprocess.run([sys.executable, str(SCRIPT), "info", str(out)],
                          capture_output=True, text=True)
    assert "irq=restore" in info.stdout and "irq_quiesce" not in info.stdout


def test_cli_remove_contradicts_quiesce(tmp_path):
    r, _ = pack(tmp_path, "mixed", "stock-bl", quiesce_cfg(tmp_path),
                "--stub-remove", NAME)
    assert r.returncode == 1 and "contradicts" in r.stderr


def test_cli_restore_with_stub_add_is_reported(tmp_path):
    r, _ = pack(tmp_path, "mixed", "stock-bl", None, "--stub-add", NAME)
    assert r.returncode == 0, r.stderr
    assert "irq      restore, but irq_quiesce added:" in r.stdout


def test_prebuilt_stub_with_quiesce_is_an_error(tmp_path):
    ref = sv.stub_elf("daisy-seed-stock-bl")
    if not ref.is_file():
        pytest.skip("prebuilt stub not built")
    r, _ = pack(tmp_path, "mixed", "stock-bl", quiesce_cfg(tmp_path), stub=ref)
    assert r.returncode == 1
    assert "irq = quiesce needs a stub linked from a component library" in r.stderr
    # with restore, a prebuilt stub is fine
    r, _ = pack(tmp_path, "mixed", "stock-bl", None, stub=ref)
    assert r.returncode == 0, r.stderr
    assert "  irq      " not in r.stdout


# ---------------------------------------------------------------------------
# The real component

def real_lib():
    if not sv.ARCHIVE.is_file():
        pytest.skip("daisy-seed.a not built (make -C src/stubs/daisy-seed)")
    return dp.load_library(sv.ARCHIVE)


def test_real_component_metadata():
    lib = real_lib()
    assert dp.check_library(lib) == []
    c = lib.comps[NAME]
    assert c.keys("state") == ["irq-quiet"]
    assert [(h.phase, h.order) for h in c.hooks] == [("handoff", "00800")]
    assert c.keys("stack") == ["0"] and c.keys("work") == ["0"]
    # in the archive, but in no prebuilt variant
    for name, comps, _ in sv.variants():
        assert NAME not in comps, name


def test_real_component_size_and_order():
    lib = real_lib()
    req = dp.StubRequest(["ds_d2sram_clock", "ds_fail_dfu", "ds_cache_handoff"],
                         irq="quiesce")
    st = dp.link_stub(lib, req)
    size = st.linked.sizes[NAME]
    # measured 64 B (62 B of code and its literal, 2 B padding); a guard
    # against growth, since size matters in a stub
    assert 0 < size <= 64, size
    handoff = [c for _f, c, _o in st.linked.hooks["handoff"]]
    assert handoff.index(NAME) < handoff.index("ds_cache_handoff")
    assert handoff[-1] == "ds_cache_handoff"
