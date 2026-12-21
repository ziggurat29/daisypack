"""Tests for the simple-use path: the .dpb bundle, the sidecar bundle, `pack`
as the default command, the default output name, no app config (--profile and
the bundle's default_profile), --method and --verify, a profile's [defaults],
and the check that the stub can decode the chosen method.

All hermetic: synthetic bundles (objbuild.py), a tool directory in tmp_path
(dp.__file__ is patched, so nothing is written beside the real daisypack.py),
and the environment variables the tool reads are cleared.
"""

import pytest

import daisypack as dp
from objbuild import archive, basic_library, component
from test_bundle import V7EM, profile_body, synth as _synth, synth_app, unzip


@pytest.fixture(autouse=True)
def tool(tmp_path, monkeypatch):
    """An empty tool directory, and none of the search variables."""
    t = tmp_path / "tool"
    t.mkdir()
    monkeypatch.setattr(dp, "__file__", str(t / "daisypack.py"))
    monkeypatch.delenv("DAISYPACK_PROFILES", raising=False)
    monkeypatch.delenv("DAISYPACK_BUNDLES", raising=False)
    return t


def dec(method):
    return (f"dec_m{method}.o", component(f"dec_m{method}",
            funcs=[(f"dec{method}", [], False)], decoders=[(method, f"dec{method}")],
            attrs=V7EM))


def members(*methods):
    """A synthetic library decoding stored (1) and the given method ids."""
    return basic_library(*[dec(m) for m in methods], attrs=V7EM)


def synth(tmp_path, **kw):
    """A bundle that decodes stored, lz4 and deflate unless `members` says."""
    kw.setdefault("members", members(2, 3))
    return _synth(tmp_path, **kw)


def run(capsys, *argv):
    """main() as the command line runs it: (exit code, stdout, stderr)."""
    rc = dp.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return rc, out, err


def sidecar(tool, tmp_path, name="plat.dpb", **kw):
    kw.setdefault("sub", f"src-{name}")
    return synth(tmp_path, out=f"tool/{name}", **kw)


# ---------------------------------------------------------------------------
# The .dpb bundle

def test_bundle_is_found_by_content_whatever_its_name(tmp_path, capsys):
    z = synth(tmp_path, members=members(2))
    odd = tmp_path / "plat.bin"
    odd.write_bytes(z.read_bytes())
    elf, _cfg = synth_app(tmp_path)
    rc, out, err = run(capsys, "pack", elf, "--bundle", odd, "--dry-run")
    assert rc == 0, err
    rc, out, err = run(capsys, "info", odd)
    assert rc == 0 and "default    profile plat-a" in out
    rc, out, err = run(capsys, "check-library", odd)
    assert rc == 0 and "decodes stored, lz4" in out
    d = unzip(z)                    # a directory needs no suffix either
    rc, _o, err = run(capsys, "pack", elf, "--bundle", d, "--dry-run")
    assert rc == 0, err


def test_directories_of_bundles_hold_dpb_files(tmp_path):
    d = tmp_path / "many"
    d.mkdir()
    synth(tmp_path, out="many/a.dpb", sub="sa")
    (d / "c.zip").write_bytes((d / "a.dpb").read_bytes())
    assert [b.source.name for b in dp._bundles_in(d)] == ["a.dpb"]


# ---------------------------------------------------------------------------
# The sidecar bundle

def test_a_sidecar_is_used_without_naming_it(tmp_path, tool, capsys):
    sidecar(tool, tmp_path)
    elf, _cfg = synth_app(tmp_path)
    rc, out, err = run(capsys, "pack", elf, "--dry-run")
    assert rc == 0, err
    assert "profile    plat-a from" in out and "plat.dpb" in out


def test_no_sidecar_and_nothing_else_names_a_profile(tmp_path, tool, capsys):
    elf, _cfg = synth_app(tmp_path)
    rc, out, err = run(capsys, "pack", elf, "--dry-run")
    assert rc == 1 and "no bundle (*.dpb) beside" in err and "--bundle" in err


def test_several_sidecars_need_an_explicit_choice(tmp_path, tool, capsys):
    a = sidecar(tool, tmp_path, "a.dpb", sub="sa")
    b = sidecar(tool, tmp_path, "b.dpb", sub="sb",
                profiles={"plat-a": profile_body("b's"),
                          "only-b": profile_body("only b")})
    elf, cfg = synth_app(tmp_path)
    # nothing names a profile: no default to take
    rc, out, err = run(capsys, "pack", elf, "--dry-run")
    assert rc == 1 and "--bundle" in err and str(a) in err and str(b) in err
    # a name both bundles have: ambiguous
    rc, out, err = run(capsys, "pack", elf, "--profile", "plat-a", "--dry-run")
    assert rc == 1 and "several sidecar bundles" in err and "--bundle" in err
    assert str(a) in err and str(b) in err
    rc, out, err = run(capsys, "pack", elf, "-c", cfg, "--dry-run")
    assert rc == 1 and "several sidecar bundles" in err
    # a name only one of them has: fine, and it is that one's
    rc, out, err = run(capsys, "pack", elf, "--profile", "only-b", "--dry-run")
    assert rc == 0, err
    assert "profile    only-b from" in out and "b.dpb" in out
    # --bundle settles it
    rc, out, err = run(capsys, "pack", elf, "--bundle", a, "--dry-run")
    assert rc == 0, err and "a.dpb" in out


def test_the_old_bundles_folder_is_not_searched(tmp_path, tool, capsys):
    (tool / "bundles").mkdir()
    synth(tmp_path, out="tool/bundles/plat.dpb")
    elf, _cfg = synth_app(tmp_path)
    rc, out, err = run(capsys, "pack", elf, "--dry-run")
    assert rc == 1 and "no bundle (*.dpb) beside" in err


def test_a_bundle_option_or_the_environment_replaces_the_sidecar(
        tmp_path, tool, capsys, monkeypatch):
    sidecar(tool, tmp_path, sub="sa")
    other = synth(tmp_path, out="other.dpb", sub="so",
                  profiles={"plat-b": profile_body("b")})
    elf, _cfg = synth_app(tmp_path)
    rc, out, err = run(capsys, "pack", elf, "--bundle", other, "--dry-run")
    assert rc == 0, err and "profile    plat-b from" in out
    monkeypatch.setenv("DAISYPACK_BUNDLES", str(other))
    rc, out, err = run(capsys, "pack", elf, "--dry-run")
    assert rc == 0, err and "profile    plat-b from" in out


def test_several_bundles_in_effect_leave_no_default(tmp_path, tool, capsys):
    a = synth(tmp_path, out="a.dpb", sub="sa")
    b = synth(tmp_path, out="b.dpb", sub="sb")
    elf, _cfg = synth_app(tmp_path)
    rc, out, err = run(capsys, "pack", elf, "--bundle", a, "--bundle", b,
                       "--dry-run")
    assert rc == 1 and "no one default" in err


# ---------------------------------------------------------------------------
# pack as the default command, and the output name

def test_pack_is_the_default_command(tmp_path, tool, capsys):
    sidecar(tool, tmp_path)
    elf, _cfg = synth_app(tmp_path)
    rc, out, err = run(capsys, elf)
    assert rc == 0, err
    assert (tmp_path / "app.packed.elf").is_file()
    rc, out, err = run(capsys, "--dry-run", elf)       # an option first
    assert rc == 0 and "region     0x90040000" in out


def test_the_other_commands_and_help_are_not_taken_for_a_file(tmp_path, tool,
                                                              capsys):
    z = sidecar(tool, tmp_path)
    assert run(capsys, "info", z)[0] == 0
    with pytest.raises(SystemExit) as e:
        dp.main(["--help"])
    assert e.value.code == 0
    with pytest.raises(SystemExit) as e:
        dp.main([])                                     # still a usage error
    assert e.value.code == 2


def test_default_output_name_is_beside_the_input(tmp_path):
    assert dp.default_output("a/b/app.elf") == dp.Path("a/b/app.packed.elf")
    assert dp.default_output("app") == dp.Path("app.packed.elf")


def test_dry_run_writes_nothing_and_a_packed_image_is_refused(
        tmp_path, tool, capsys):
    sidecar(tool, tmp_path)
    elf, _cfg = synth_app(tmp_path)
    assert run(capsys, elf, "--dry-run")[0] == 0
    assert not (tmp_path / "app.packed.elf").exists()
    assert run(capsys, elf)[0] == 0
    rc, out, err = run(capsys, tmp_path / "app.packed.elf")
    assert rc == 1 and "already" in err
    assert not (tmp_path / "app.packed.packed.elf").exists()
    out2 = tmp_path / "x.elf"                           # -o still wins
    assert run(capsys, elf, "-o", out2)[0] == 0 and out2.is_file()


# ---------------------------------------------------------------------------
# No app config: --profile and default_profile

def test_the_default_profile_and_an_override(tmp_path, tool, capsys):
    two = {"plat-a": profile_body("first"), "plat-b": profile_body("second")}
    z = synth(tmp_path, profiles=two, default="plat-b")
    elf, _cfg = synth_app(tmp_path)
    rc, out, err = run(capsys, elf, "--bundle", z, "--dry-run")
    assert rc == 0, err and "profile    plat-b from" in out
    rc, out, err = run(capsys, elf, "--bundle", z, "--profile", "plat-a",
                       "--dry-run")
    assert rc == 0, err and "profile    plat-a from" in out


def test_no_config_means_empty_app_settings(tmp_path, tool):
    z = synth(tmp_path)
    cfg = dp.load_config(None, [], [z])
    assert cfg.path is None and cfg.profile.name == "plat-a"
    assert cfg.sections == {} and cfg.reserves == [] and cfg.vectors == \
        cfg.profile.vectors
    assert (cfg.stub_add, cfg.stub_remove, cfg.stub_params) == ([], [], {})


def test_config_and_profile_are_exclusive(tmp_path, tool, capsys):
    sidecar(tool, tmp_path)
    elf, cfg = synth_app(tmp_path)
    rc, out, err = run(capsys, elf, "-c", cfg, "--profile", "plat-a",
                       "--dry-run")
    assert rc == 1 and "-c and --profile are exclusive" in err


def test_an_older_bundle_has_no_default_profile_until_one_is_needed(
        tmp_path, tool, capsys):
    z = synth(tmp_path)
    d = unzip(z)
    t = (d / "manifest.toml").read_text()
    (d / "manifest.toml").write_text(
        "".join(ln for ln in t.splitlines(True) if "default_profile" not in ln))
    assert "default_profile" not in (d / "manifest.toml").read_text()
    elf, _cfg = synth_app(tmp_path)
    # one profile that fits: used, though the bundle names no default
    rc, out, err = run(capsys, elf, "--bundle", d, "--dry-run")
    assert rc == 0, err
    assert "the only profile in the bundle" in out
    with pytest.raises(dp.DaisypackError, match="names no default_profile"):
        dp.load_config(None, [], [d])
    rc, out, err = run(capsys, elf, "--bundle", d, "--profile", "plat-a",
                       "--dry-run")
    assert rc == 0, err
    rc, out, err = run(capsys, "info", d)
    assert rc == 0 and "none (pack uses the only profile that fits" in out


# ---------------------------------------------------------------------------
# With nothing naming a profile, the profile is chosen by what fits the ELF

def xip_body():
    """A profile whose NV range is at 0x08000000 (internal flash)."""
    b = (profile_body("flash").replace("0x90000000", "0x08000000")
         .replace("size = 0x800000\n", "size = 0x100000\n")
         .replace("0x90040000", "0x08020000").replace("0x90100000", "0x08100000"))
    assert "0x08020000" in b and "0x100000\n" in b
    return b


def fit_bundle(tmp_path, default="plat-a", **kw):
    """plat-a: NV (QSPI) at 0x90000000; plat-b: NV (flash) at 0x08000000;
    both have the same RAM."""
    profs = {"plat-a": profile_body("qspi"), "plat-b": xip_body()}
    return synth(tmp_path, profiles=profs, default=default, **kw)


def nv_app(tmp_path, base, name="nv.elf"):
    """An app with its code at `base` (XIP) and data in RAM."""
    from elfbuild import Sec, write_elf
    vec = b"\0" * 8 + b"\x11" * 0xF8
    return write_elf(tmp_path / name,
                     [Sec(".isr_vector", base, vec),
                      Sec(".text", base + 0x100, b"\x22" * 0x100),
                      Sec(".ramcode", 0x24000000, b"\x33" * 0x40)],
                     [("g_pfnVectors", base, ".isr_vector")])


def test_the_only_profile_that_fits_is_chosen(tmp_path, capsys):
    z = fit_bundle(tmp_path)                       # default is plat-a
    rc, out, err = run(capsys, nv_app(tmp_path, 0x08020000), "--bundle", z,
                       "--dry-run")
    assert rc == 0, err
    assert "profile    plat-b from" in out
    assert "(the only profile that fits this ELF)" in out
    rc, out, err = run(capsys, nv_app(tmp_path, 0x90040000, "q.elf"),
                       "--bundle", z, "--dry-run")
    assert rc == 0, err
    assert "profile    plat-a from" in out and "only profile that fits" in out


def test_an_all_ram_app_fits_both_and_the_default_decides(tmp_path, capsys):
    elf, _cfg = synth_app(tmp_path)
    for default, other in (("plat-a", "plat-b"), ("plat-b", "plat-a")):
        z = fit_bundle(tmp_path, default=default, out=f"{default}.dpb")
        rc, out, err = run(capsys, elf, "--bundle", z, "--dry-run")
        assert rc == 0, err
        assert f"profile    {default} from" in out
        assert f"(bundle default; also fits: {other})" in out


def test_default_not_among_several_fits_is_an_error(tmp_path, capsys):
    profs = {"plat-a": xip_body(), "plat-b": profile_body("x"),
             "plat-c": profile_body("y")}
    z = synth(tmp_path, profiles=profs, default="plat-a")
    elf = nv_app(tmp_path, 0x90040000)            # needs QSPI: b and c, not a
    rc, out, err = run(capsys, elf, "--bundle", z, "--dry-run")
    assert rc == 1
    assert "plat-b, plat-c" in err and "--profile" in err
    assert "does not fit" in err


def test_no_profile_fits_lists_each_reason(tmp_path, capsys):
    z = fit_bundle(tmp_path)
    rc, out, err = run(capsys, nv_app(tmp_path, 0x60000000), "--bundle", z,
                       "--dry-run")
    assert rc == 1
    assert "plat-a:" in err and "plat-b:" in err
    assert err.count("not inside any usable range") == 2
    assert "--profile" in err and "-c" in err


def test_no_default_and_several_fits_asks_for_a_profile(tmp_path, capsys):
    z = fit_bundle(tmp_path)
    d = unzip(z)
    t = (d / "manifest.toml").read_text()
    (d / "manifest.toml").write_text(
        "".join(ln for ln in t.splitlines(True) if "default_profile" not in ln))
    elf, _cfg = synth_app(tmp_path)
    rc, out, err = run(capsys, elf, "--bundle", d, "--dry-run")
    assert rc == 1 and "plat-a, plat-b" in err and "--profile" in err
    rc, out, err = run(capsys, nv_app(tmp_path, 0x08020000), "--bundle", d,
                       "--dry-run")
    assert rc == 0, err and "profile    plat-b from" in out


def test_an_explicit_profile_skips_the_search(tmp_path, capsys):
    z = fit_bundle(tmp_path)
    elf = nv_app(tmp_path, 0x08020000)             # only plat-b fits
    rc, out, err = run(capsys, elf, "--bundle", z, "--profile", "plat-a",
                       "--dry-run")
    assert rc == 1 and "plat-a" in err             # its own planning error
    rc, out, err = run(capsys, elf, "--bundle", z, "--profile", "plat-b",
                       "--dry-run")
    assert rc == 0, err
    line = next(ln for ln in out.splitlines() if ln.startswith("profile "))
    assert line.endswith(")") and "fits" not in line and "default" not in line
    cfg = tmp_path / "c.toml"
    cfg.write_bytes(b'profile = "plat-b"\n')
    rc, out, err = run(capsys, elf, "-c", cfg, "--bundle", z, "--dry-run")
    assert rc == 0, err and "fits" not in out


def test_the_chosen_profile_packs_as_if_named(tmp_path, capsys):
    z = fit_bundle(tmp_path)
    elf, _cfg = synth_app(tmp_path)
    a, b = tmp_path / "a.elf", tmp_path / "b.elf"
    assert run(capsys, elf, "--bundle", z, "-o", a)[0] == 0
    assert run(capsys, elf, "--bundle", z, "--profile", "plat-a", "-o", b)[0] == 0
    assert a.read_bytes() == b.read_bytes()


# ---------------------------------------------------------------------------
# default_profile in the manifest and the bundle command

def bundle_args(tmp_path, profiles, *extra, out="o.dpb"):
    (tmp_path / "pd").mkdir(exist_ok=True)
    for n, body in profiles.items():
        (tmp_path / "pd" / f"{n}.toml").write_bytes(body.encode())
    (tmp_path / "x.a").write_bytes(archive(members()))
    return ["bundle", "--stub-library", tmp_path / "x.a", "--profile-dir",
            tmp_path / "pd", "--platform", "p", "--version", "1", *extra,
            "-o", tmp_path / out]


def test_default_profile_is_required_when_there_are_several(tmp_path, capsys):
    two = {"a": profile_body("a", lib="x.a"), "b": profile_body("b", lib="x.a")}
    rc, out, err = run(capsys, *bundle_args(tmp_path, two))
    assert rc == 1 and "--default-profile" in err
    assert not (tmp_path / "o.dpb").exists()
    rc, out, err = run(capsys, *bundle_args(tmp_path, two,
                                            "--default-profile", "c"))
    assert rc == 1 and "not a profile" in err
    rc, out, err = run(capsys, *bundle_args(tmp_path, two,
                                            "--default-profile", "b"))
    assert rc == 0, err and "(default b)" in out
    assert dp.Bundle(tmp_path / "o.dpb").default_profile == "b"


def test_default_profile_of_a_single_profile_is_implied(tmp_path, capsys):
    one = {"only": profile_body("o", lib="x.a")}
    rc, out, err = run(capsys, *bundle_args(tmp_path, one))
    assert rc == 0, err
    assert dp.Bundle(tmp_path / "o.dpb").default_profile == "only"


def test_the_manifest_default_profile_is_validated(tmp_path):
    z = synth(tmp_path)
    d = unzip(z)
    p = d / "manifest.toml"
    t = p.read_text()
    p.write_text(t.replace('default_profile = "plat-a"',
                           'default_profile = "nope"'))
    with pytest.raises(dp.DaisypackError, match="default_profile 'nope' is not"):
        dp.load_library(d)
        dp.Bundle(d).manifest
    p.write_text(t.replace('default_profile = "plat-a"', "default_profile = 3"))
    with pytest.raises(dp.DaisypackError, match="default_profile must be"):
        dp.Bundle(d).manifest


def test_info_shows_the_default_and_the_methods(tmp_path, capsys):
    z = synth(tmp_path, members=members(2, 3))
    rc, out, err = run(capsys, "info", z)
    assert rc == 0, err
    assert "default    profile plat-a" in out
    assert "methods    decodes stored, lz4, deflate" in out


def test_a_decoder_this_tool_cannot_encode_is_only_noted(tmp_path, capsys):
    z = synth(tmp_path, members=members(2, 7))
    rc, out, err = run(capsys, "info", z)
    assert rc == 0 and "method 7 (this tool cannot encode it)" in out
    rc, out, err = run(capsys, "check-library", z)
    assert rc == 0 and "method 7 (this tool cannot encode it)" in out


# ---------------------------------------------------------------------------
# --method, --verify and [defaults]

def prof_file(d, name, body):
    (d / f"{name}.toml").write_bytes(body.encode())


def load(tmp_path, app_text=None, profile="p", **kw):
    """load_config for profile files in tmp_path/pf (and an app config)."""
    cfg = None
    if app_text is not None:
        cfg = tmp_path / "app.toml"
        cfg.write_bytes(f'profile = "{profile}"\n{app_text}'.encode())
        profile = None
    return dp.load_config(cfg, [tmp_path / "pf"], [], profile=profile, **kw)


@pytest.fixture
def pf(tmp_path):
    (tmp_path / "pf").mkdir()
    return tmp_path / "pf"


def test_method_precedence_one_level_at_a_time(tmp_path, pf):
    prof_file(pf, "bare", profile_body("bare"))              # no [defaults]
    prof_file(pf, "p", profile_body("p", extra='[defaults]\nmethod = "deflate"\n'))
    c = load(tmp_path, profile="bare")
    assert (c.default_method, c.method_source) == ("lz4", "tool default")
    assert dp.DEFAULT_METHOD == "lz4"
    c = load(tmp_path, profile="p")
    assert (c.default_method, c.method_source) == ("deflate", "profile p")
    c = load(tmp_path, "[defaults]\nmethod = \"stored\"\n")
    assert (c.default_method, c.method_source) == ("stored", "app config")
    c = load(tmp_path, "[defaults]\nmethod = \"stored\"\n", method="lz4")
    assert (c.default_method, c.method_source) == ("lz4", "--method")
    c = load(tmp_path, profile="p", method="stored")
    assert (c.default_method, c.method_source) == ("stored", "--method")
    # a section's own method is above all of them
    c = load(tmp_path, '[defaults]\nmethod = "stored"\n'
                       '[sections.".text"]\nmethod = "deflate"\n', method="lz4")
    assert c.sections[".text"]["method"] == "deflate"


def test_verify_precedence(tmp_path, pf):
    prof_file(pf, "p", profile_body("p", extra="[defaults]\nverify = true\n"))
    prof_file(pf, "q", profile_body("q"))
    assert load(tmp_path, profile="q").default_verify is False
    assert load(tmp_path, profile="p").default_verify is True
    assert load(tmp_path, "[defaults]\nverify = false\n", profile="p"
                ).default_verify is False
    assert load(tmp_path, profile="q", verify=True).default_verify is True
    assert load(tmp_path, "[defaults]\nverify = false\n", profile="q",
                verify=True).default_verify is True


def test_profile_defaults_are_validated(tmp_path, pf):
    prof_file(pf, "p", profile_body("p", extra='[defaults]\nmethod = "lzma"\n'))
    with pytest.raises(dp.DaisypackError, match="unknown method 'lzma'"):
        load(tmp_path, profile="p")
    prof_file(pf, "p", profile_body("p", extra="[defaults]\nverify = 1\n"))
    with pytest.raises(dp.DaisypackError, match="expected true or false"):
        load(tmp_path, profile="p")
    prof_file(pf, "p", profile_body("p", extra="[defaults]\nbogus = 1\n"))
    with pytest.raises(dp.DaisypackError, match="unknown key 'bogus'"):
        load(tmp_path, profile="p")


def test_a_childs_defaults_override_per_key(tmp_path, pf):
    prof_file(pf, "parent", profile_body(
        "parent", extra='[defaults]\nmethod = "lz4"\nverify = true\n'))
    prof_file(pf, "child", 'extends = "parent"\n[defaults]\nmethod = "deflate"\n')
    prof_file(pf, "same", 'extends = "parent"\n')
    c = load(tmp_path, profile="child")
    assert (c.default_method, c.default_verify) == ("deflate", True)
    assert c.method_source == "profile child"
    c = load(tmp_path, profile="same")
    assert (c.default_method, c.default_verify) == ("lz4", True)


def test_the_method_option_only_offers_encodable_methods(capsys):
    assert list(dp.COMPRESSORS) == ["stored", "lz4", "deflate"]
    for bad in ("xip", "zero", "lzma"):
        with pytest.raises(SystemExit) as e:
            dp.main(["pack", "a.elf", "--method", bad])
        assert e.value.code == 2
    capsys.readouterr()


def test_the_report_says_where_the_method_came_from(tmp_path, tool, capsys):
    z = synth(tmp_path, members=members(2, 3),
              profiles={"plat-a": profile_body(
                  "a", extra='[defaults]\nmethod = "deflate"\n')})
    elf, cfg = synth_app(tmp_path, method="lz4")
    base = [elf, "--bundle", z, "--dry-run"]
    rc, out, err = run(capsys, *base)
    assert rc == 0, err and "method     deflate (profile plat-a)\n" in out
    rc, out, err = run(capsys, *base, "--method", "stored")
    assert rc == 0, err and "method     stored (--method)\n" in out
    rc, out, err = run(capsys, elf, "-c", cfg, "--bundle", z, "--dry-run")
    assert rc == 0, err and "method     lz4 (app config)\n" in out
    rc, out, err = run(capsys, elf, "-c", cfg, "--bundle", z, "--dry-run",
                       "--method", "deflate")
    assert rc == 0, err and "method     deflate (--method)\n" in out
    z2 = synth(tmp_path, members=members(2), out="plain.dpb", sub="s2")
    rc, out, err = run(capsys, elf, "--bundle", z2, "--dry-run")
    assert rc == 0, err and "method     lz4 (tool default)\n" in out


def test_the_chosen_method_shows_in_the_payload_rows(tmp_path, tool, capsys):
    z = synth(tmp_path, members=members(2, 3))
    elf, _cfg = synth_app(tmp_path)
    for m in ("stored", "lz4", "deflate"):
        rc, out, err = run(capsys, elf, "--bundle", z, "--method", m,
                           "--dry-run")
        assert rc == 0, err
        assert any(ln.startswith("payload") and f" {m} " in ln
                   for ln in out.splitlines()), (m, out)


def test_verify_option_marks_the_rows(tmp_path, tool, capsys):
    z = synth(tmp_path)
    elf, _cfg = synth_app(tmp_path)
    a = tmp_path / "plain.elf"
    b = tmp_path / "ver.elf"
    assert run(capsys, elf, "--bundle", z, "-o", a)[0] == 0
    assert run(capsys, elf, "--bundle", z, "--verify", "-o", b)[0] == 0
    assert a.read_bytes() != b.read_bytes()
    _rc, out, _err = run(capsys, "info", b)
    assert "verify" in out


# ---------------------------------------------------------------------------
# The stub must decode the method

def test_a_method_the_bundle_cannot_decode_is_refused_up_front(
        tmp_path, tool, capsys):
    z = synth(tmp_path, members=basic_library(attrs=V7EM))   # stored only
    elf, _cfg = synth_app(tmp_path)
    rc, out, err = run(capsys, elf, "--bundle", z, "--method", "lz4",
                       "--dry-run")
    assert rc == 1
    assert f"{z}: decodes stored; lz4 is not one of them" in err
    rc, out, err = run(capsys, elf, "--bundle", z, "--method", "deflate", "-o",
                       tmp_path / "o.elf")
    assert rc == 1 and "decodes stored; deflate is not one of them" in err
    assert not (tmp_path / "o.elf").exists()


def test_the_same_check_for_a_plain_library(tmp_path, tool, capsys):
    lib = tmp_path / "plat.a"
    lib.write_bytes(archive(members(2)))
    pd = tmp_path / "pd"
    pd.mkdir()
    prof_file(pd, "plat-a", profile_body("a"))
    elf, _cfg = synth_app(tmp_path)
    rc, out, err = run(capsys, elf, "--profile-dir", pd, "--profile", "plat-a",
                       "--stub-library", lib, "--method", "deflate", "--dry-run")
    assert rc == 1
    assert "decodes stored, lz4; deflate is not one of them" in err
    rc, out, err = run(capsys, elf, "--profile-dir", pd, "--profile", "plat-a",
                       "--stub-library", lib, "--method", "lz4", "--dry-run")
    assert rc == 0, err


def test_check_methods_decodable_unit(tmp_path):
    z = synth(tmp_path)
    elf, cfg = synth_app(tmp_path, method="deflate")
    config = dp.load_config(cfg, [], [z])
    e = dp.read_elf(elf)
    with pytest.raises(dp.DaisypackError, match="decodes stored; deflate"):
        dp.check_methods_decodable(config, e, {1}, "lib")
    dp.check_methods_decodable(config, e, {1, 3}, "lib")
