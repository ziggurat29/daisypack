"""Tests for `daisypack check-library`: the static checks over a whole stub
component library, with no configuration linked (synthetic libraries built
by objbuild.py, then the real Daisy Seed archive)."""

import subprocess
import sys

import pytest

import daisypack as dp
from conftest import ROOT, SCRIPT
from objbuild import archive, basic_library, component

ARCHIVE = ROOT / "build" / "stubs" / "daisy-seed" / "daisy-seed.a"


def check(tmp_path, *extra, base=True):
    members = basic_library(*extra) if base else list(extra)
    p = tmp_path / "lib.a"
    p.write_bytes(archive(members))
    return dp.check_library(dp.load_library(p))


def test_basic_library_is_clean(tmp_path):
    assert check(tmp_path) == []


def test_unparseable_record(tmp_path):
    bad = component("bad", records=["name=bad\nversion=1\nstack=0\nwork=0\n"
                                    "leaves=x\ndesc=x\nnot a key value line\n"])
    errs = check(tmp_path, ("bad.o", bad))
    assert any("bad" in e and "not key=value" in e for e in errs)


def test_unknown_key_and_missing_main_keys(tmp_path):
    bad = component("bad", records=["name=bad\nversion=1\ncolour=red\n"])
    errs = check(tmp_path, ("bad.o", bad))
    assert any("unknown metadata key 'colour'" in e for e in errs)
    assert any("main record has no 'stack'" in e for e in errs)


def test_no_record(tmp_path):
    errs = check(tmp_path, ("bare.o", component("bare", records=[])))
    assert any("no .daisypack.comp" in e for e in errs)


def test_undeclared_multiple_definition(tmp_path):
    a = component("a", funcs=[("helper", [], True)])
    b = component("b", funcs=[("helper", [], True)])
    errs = check(tmp_path, ("a.o", a), ("b.o", b))
    assert any("helper is defined by a, b" in e and "undeclared" in e
               for e in errs), errs


def test_partly_declared_multiple_definition(tmp_path):
    a = component("a", extra="provides=helper\n", funcs=[("helper", [], True)])
    b = component("b", funcs=[("helper", [], True)])
    errs = check(tmp_path, ("a.o", a), ("b.o", b))
    assert any("helper is defined by a, b" in e and "b does not declare" in e
               for e in errs), errs


def test_declared_alternatives_are_fine(tmp_path):
    a = component("a", extra="provides=helper\ndefault=helper\n",
                  funcs=[("helper", [], True)])
    b = component("b", extra="provides=helper\n", funcs=[("helper", [], True)])
    assert check(tmp_path, ("a.o", a), ("b.o", b)) == []


def test_two_defaults(tmp_path):
    a = component("a", extra="provides=helper\ndefault=helper\n",
                  funcs=[("helper", [], True)])
    b = component("b", extra="provides=helper\ndefault=helper\n",
                  funcs=[("helper", [], True)])
    errs = check(tmp_path, ("a.o", a), ("b.o", b))
    assert any("group helper has 2 defaults: a, b" in e for e in errs), errs


def test_provides_what_it_does_not_define(tmp_path):
    a = component("a", extra="provides=ghost\n", funcs=[("helper", [], True)])
    errs = check(tmp_path, ("a.o", a))
    assert any("provides ghost but defines no such" in e for e in errs)


def test_default_not_in_provides(tmp_path):
    a = component("a", extra="default=helper\n", funcs=[("helper", [], True)])
    errs = check(tmp_path, ("a.o", a))
    assert any("default helper is not in its provides" in e for e in errs)


def test_requires_missing_component(tmp_path):
    a = component("a", extra="requires=nowhere\n")
    errs = check(tmp_path, ("a.o", a))
    assert any("requires nowhere" in e for e in errs)


def test_duplicate_phase_order_between_components(tmp_path):
    a = component("a", funcs=[("fa", [], False)], hooks=[("handoff", "00500", "fa")])
    b = component("b", funcs=[("fb", [], False)], hooks=[("handoff", "00500", "fb")])
    errs = check(tmp_path, ("a.o", a), ("b.o", b))
    assert any("handoff order 00500 is used by a, b" in e for e in errs), errs


def test_same_order_within_a_component_is_fine(tmp_path):
    a = component("a", funcs=[("f1", [], False), ("f2", [], False)],
                  hooks=[("entry", "00500", "f1"), ("handoff", "00500", "f2")])
    assert check(tmp_path, ("a.o", a)) == []


def test_same_order_between_alternatives_is_fine(tmp_path):
    a = component("a", extra="provides=x\ndefault=x\n",
                  funcs=[("x", [], True), ("fa", [], False)],
                  hooks=[("handoff", "00500", "fa")])
    b = component("b", extra="provides=x\n", funcs=[("x", [], True), ("fb", [], False)],
                  hooks=[("handoff", "00500", "fb")])
    assert check(tmp_path, ("a.o", a), ("b.o", b)) == []


def test_handoff_99999_reserved_for_cache_maintenance(tmp_path):
    a = component("a", funcs=[("fa", [], False)], hooks=[("handoff", "99999", "fa")])
    errs = check(tmp_path, ("a.o", a))
    assert any("99999 is reserved" in e and "role=cache-maintenance" in e
               for e in errs), errs
    ok = component("m", extra="role=cache-maintenance\n", funcs=[("fm", [], False)],
                   hooks=[("handoff", "99999", "fm")])
    assert check(tmp_path, ("m.o", ok)) == []


def test_cache_role_without_its_hook(tmp_path):
    m = component("m", extra="role=cache-maintenance\n", funcs=[("fm", [], False)],
                  hooks=[("handoff", "00500", "fm")])
    errs = check(tmp_path, ("m.o", m))
    assert any("role=cache-maintenance but no hand-off hook at 99999" in e
               for e in errs)


def test_unknown_role(tmp_path):
    errs = check(tmp_path, ("r.o", component("r", extra="role=wizard\n")))
    assert any("unknown role 'wizard'" in e for e in errs)


def test_param_not_defined(tmp_path):
    a = component("a", extra="params=ghost\n")
    errs = check(tmp_path, ("a.o", a))
    assert any("parameter ghost is not a global symbol" in e for e in errs)


def test_param_defined(tmp_path):
    a = component("a", extra="params=a_level\n", params=[("a_level", 3)])
    assert check(tmp_path, ("a.o", a)) == []


def test_duplicate_decoder_method(tmp_path):
    d = component("dec_one_too", funcs=[("dec1b", [], False)], decoders=[(1, "dec1b")])
    errs = check(tmp_path, ("dec_one_too.o", d))
    assert any("method 1 is decoded by dec_one, dec_one_too" in e for e in errs)


def test_writable_data_refused(tmp_path):
    errs = check(tmp_path, ("w.o", component("w", writable=8)))
    assert any("writable section .data" in e for e in errs)


def test_missing_core(tmp_path):
    members = [m for m in basic_library() if m[0] != "core.o"]
    p = tmp_path / "lib.a"
    p.write_bytes(archive(members))
    errs = dp.check_library(dp.load_library(p))
    assert any("no component 'core'" in e for e in errs)


def test_cli_exit_status(tmp_path):
    good = tmp_path / "good.a"
    good.write_bytes(archive(basic_library()))
    r = subprocess.run([sys.executable, str(SCRIPT), "check-library", str(good)],
                       capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.rstrip().endswith(": OK"), r.stdout
    bad = tmp_path / "bad.a"
    bad.write_bytes(archive(basic_library(
        ("a.o", component("a", funcs=[("dp_decode", [], True)])))))
    r = subprocess.run([sys.executable, str(SCRIPT), "check-library", str(bad)],
                       capture_output=True, text=True)
    assert r.returncode == 1
    assert "dp_decode is defined by dispatch, a" in r.stdout
    assert "1 error" in r.stdout


# ---------------------------------------------------------------------------
# The real library

def test_daisy_seed_library_is_clean():
    if not ARCHIVE.exists():
        pytest.skip("daisy-seed.a not built (make -C src/stubs/daisy-seed)")
    assert dp.check_library(dp.load_library(ARCHIVE)) == []
