"""Tests for platform bundles (design 13.8): the library in its three forms
(.a, bundle directory, bundle zip), the members CRC, the manifest checks, the
`bundle` command, finding bundles and their profiles, and the CPU check
(13.13).

Most tests use synthetic libraries (objbuild.py) and need nothing. The
byte-identity tests use the Daisy Seed library and the self-test apps and
skip without the docker builds (make -C src/stubs/daisy-seed;
make -C tests/apps/selftest).
"""

import argparse
import struct
import subprocess
import sys
import zipfile
import zlib

import pytest

import daisypack as dp
from conftest import PROFILE_DIR, ROOT, SCRIPT
from elfbuild import Sec, build_elf, write_elf
from objbuild import archive, arm_attrs, basic_library, component

ARCHIVE = ROOT / "build" / "stubs" / "daisy-seed" / "daisy-seed.a"
APPS = ROOT / "build" / "apps" / "selftest"
APP_CFG = ROOT / "tests" / "apps" / "selftest"
V7EM = {}                       # arm_attrs() defaults: v7E-M, profile M


def cli(argv):
    """Run a subcommand in process; errors raise (main() would print them)."""
    args = dp.build_parser().parse_args(argv)
    return args.func(args)


def profile_body(desc="plat a", lib="plat.a", extra=""):
    return (f'description = "{desc}"\nstub_library = "{lib}"\ncomponents = []\n'
            'vectors = "g_pfnVectors"\n'
            '[scratch]\nmemory = "dtcm"\nplace = "top"\n'
            '[memory.dtcm]\nkind = "ram"\nstart = 0x20000000\nsize = 0x20000\n'
            '[memory.ram]\nkind = "ram"\nstart = 0x24000000\nsize = 0x80000\n'
            '[memory.nv]\nkind = "nv"\nstart = 0x90000000\nsize = 0x800000\n'
            '[region]\nstart = 0x90040000\nlimit = 0x90100000\n' + extra)


def synth(tmp_path, attrs=V7EM, members=None, profiles=None, out="plat.dpb",
          sub="src", default=None):
    """A bundle (.dpb) of a synthetic library; returns its path. The default
    profile is `default`, else the first profile by name."""
    d = tmp_path / sub
    (d / "profs").mkdir(parents=True, exist_ok=True)
    (d / "plat.a").write_bytes(archive(
        members if members is not None else basic_library(attrs=attrs)))
    profiles = profiles or {"plat-a": profile_body()}
    for n, body in profiles.items():
        (d / "profs" / f"{n}.toml").write_bytes(body.encode("utf-8"))
    z = tmp_path / out
    rc = cli(["bundle", "--stub-library", str(d / "plat.a"), "--profile-dir",
                  str(d / "profs"), "--platform", "plat", "--version", "1.0",
                  "--default-profile", default or sorted(profiles)[0],
                  "-o", str(z)])
    assert rc == 0
    return z


def unzip(z, name="bdir"):
    d = z.parent / name
    with zipfile.ZipFile(z) as zf:
        zf.extractall(d)
    return d


def edit_manifest(d, old, new):
    p = d / "manifest.toml"
    t = p.read_bytes().decode()
    assert old in t
    p.write_bytes(t.replace(old, new).encode())


def synth_app(path, attrs=None, method="stored"):
    """A tiny app ELF (everything loads into RAM), with .ARM.attributes if
    `attrs` (kwargs of arm_attrs()) is given; returns its path and an app
    config naming profile `plat-a`."""
    vec = struct.pack("<II", 0x24080000, 0x24000101) + b"\0" * 0xF8
    secs = [Sec(".isr_vector", 0x24000000, vec),
            Sec(".text", 0x24000100, b"\x11" * 0x300)]
    if attrs is not None:
        secs.append(Sec(".ARM.attributes", 0, arm_attrs(**attrs), flags=0,
                        shtype=dp.SHT_ARM_ATTRIBUTES, noload=True))
    elf = write_elf(path / "app.elf", secs,
                    [("g_pfnVectors", 0x24000000, ".isr_vector")])
    cfg = path / "app.toml"
    cfg.write_bytes(f'profile = "plat-a"\n[defaults]\nmethod = "{method}"\n'
                    .encode())
    return elf, cfg


def pack(*args):
    return subprocess.run([sys.executable, str(SCRIPT), "pack", *map(str, args)],
                          capture_output=True, text=True)


def need_daisy():
    if not ARCHIVE.exists():
        pytest.skip("daisy-seed.a not built (make -C src/stubs/daisy-seed)")


# ---------------------------------------------------------------------------
# One loader, three forms

def test_three_forms_give_the_same_members_and_crc(tmp_path):
    members = basic_library(attrs=V7EM)
    z = synth(tmp_path, members=members)
    d = unzip(z)
    a = dp.load_library(tmp_path / "src" / "plat.a")
    for lib in (dp.load_library(z), dp.load_library(d)):
        assert lib.members == a.members == members
        assert lib.crc == a.crc
        assert list(lib.comps) == list(a.comps)
        assert dp.check_library(lib) == []
    assert (a.form, dp.load_library(z).form, dp.load_library(d).form) == \
        ("ar", "zip", "dir")


def test_members_crc_definition():
    members = [("b.o", b"\x01\x02"), ("a.o", b"xyz"), ("\u00e9.o", b"")]
    want = b"".join(n.encode("utf-8") + b"\0" + struct.pack("<I", len(d)) + d
                    for n, d in sorted(members, key=lambda m: m[0].encode("utf-8")))
    assert dp.members_crc(members) == zlib.crc32(want)
    assert dp.members_crc(members) == dp.members_crc(list(reversed(members)))


def test_the_library_is_named_as_the_manifest_says(tmp_path):
    z = synth(tmp_path)
    lib = dp.load_library(z)
    assert lib.name == "plat.a" and lib.path.name == "plat.a"
    assert lib.source == z


def test_daisy_library_in_three_forms(tmp_path):
    need_daisy()
    prof = ROOT / "src" / "stubs" / "daisy-seed" / "profiles"
    z = tmp_path / "ds.dpb"
    assert cli(["bundle", "--stub-library", str(ARCHIVE), "--profile-dir",
                    str(prof), "--platform", "daisy-seed", "--version", "t",
                    "--default-profile", "daisy-seed-stock-bl",
                    "-o", str(z)]) == 0
    a = dp.load_library(ARCHIVE)
    for lib in (dp.load_library(z), dp.load_library(unzip(z))):
        assert lib.members == a.members and lib.crc == a.crc
    assert a.cpu is not None and a.cpu.text == "v7E-M"


@pytest.mark.parametrize("cfg", sorted(APP_CFG.glob("*.toml")),
                         ids=lambda p: p.stem)
def test_selftest_packs_identically_from_every_form(tmp_path_factory, cfg):
    need_daisy()
    app = APPS / f"selftest-{cfg.stem.replace('-quiesce', '')}.elf"
    if not app.exists():
        pytest.skip(f"{app.name} not built (make -C tests/apps/selftest)")
    ds = ROOT / "src" / "stubs" / "daisy-seed" / "profiles"
    base = tmp_path_factory.getbasetemp() / "daisy-bundle"
    z = base / "ds.dpb"
    if not z.exists():
        base.mkdir(exist_ok=True)
        assert cli(["bundle", "--stub-library", str(ARCHIVE), "--profile-dir",
                        str(ds), "--platform", "daisy-seed", "--version", "t",
                        "--default-profile", "daisy-seed-stock-bl",
                        "-o", str(z)]) == 0
        unzip(z, "dir")
        (base / "dir").rename(base / "ds-dir")
    outs = {}
    for tag, extra in (("ar", ["--profile-dir", ds, "--stub-library", ARCHIVE]),
                       ("zip", ["--bundle", z]),
                       ("dir", ["--bundle", base / "ds-dir"]),
                       ("lib-zip", ["--profile-dir", ds, "--stub-library", z])):
        o = base / f"{cfg.stem}-{tag}.elf"
        r = pack(app, "-c", cfg, "-o", o, *extra)
        assert r.returncode == 0, (tag, r.stderr)
        outs[tag] = o.read_bytes()
        if tag in ("zip", "dir"):
            assert "cpu      library v7E-M, app v7E-M: ok" in r.stdout
            assert "profile    " in r.stdout and "(profiles/" in r.stdout
    assert outs["zip"] == outs["ar"] and outs["dir"] == outs["ar"]
    assert outs["lib-zip"] == outs["ar"]
    # the provenance record: the renamed key, the cpu, and no host paths
    rec = dp.stub_record(dp.parse_elf(outs["zip"], "x"))
    assert "library=daisy-seed.a\n" in rec
    assert f"library_members_crc32=0x{dp.load_library(ARCHIVE).crc:08X}\n" in rec
    assert "cpu=v7E-M\n" in rec and "library_crc32" not in rec


# ---------------------------------------------------------------------------
# The bundle command

def test_bundle_is_reproducible_and_laid_out(tmp_path):
    z1 = synth(tmp_path, out="one.dpb")
    z2 = synth(tmp_path, out="two.dpb")
    assert z1.read_bytes() == z2.read_bytes()
    with zipfile.ZipFile(z1) as zf:
        names = [i.filename for i in zf.infolist()]
        assert names[0] == "manifest.toml" and names[-1] == "profiles/plat-a.toml"
        assert names[1:-1] == [f"objects/{n}" for n, _d in
                               basic_library(attrs=V7EM)]
        for i in zf.infolist():
            assert i.date_time == (1980, 1, 1, 0, 0, 0)
            assert i.compress_type == zipfile.ZIP_DEFLATED
            assert i.external_attr == 0o100644 << 16 and i.create_system == 3
        assert zf.read("profiles/plat-a.toml") == \
            (tmp_path / "src" / "profs" / "plat-a.toml").read_bytes()
        m = zf.read("manifest.toml").decode()
    assert 'cpu = "v7E-M"' in m and "tool_interface = 1" in m
    assert m.index('"objects/head.o"') < m.index('"objects/dec_one.o"')


def test_bundle_profiles_are_sorted_and_all_copied(tmp_path):
    z = synth(tmp_path, profiles={"b": profile_body("b"), "a": profile_body("a")})
    with zipfile.ZipFile(z) as zf:
        assert [i.filename for i in zf.infolist()][-2:] == \
            ["profiles/a.toml", "profiles/b.toml"]


def run_bundle(tmp_path, lib, profs):
    (tmp_path / "pd").mkdir(exist_ok=True)
    for n, body in profs.items():
        (tmp_path / "pd" / f"{n}.toml").write_bytes(body.encode())
    (tmp_path / "x.a").write_bytes(lib)
    return cli(["bundle", "--stub-library", str(tmp_path / "x.a"),
                    "--profile-dir", str(tmp_path / "pd"), "--platform", "p",
                    "--version", "1", "-o", str(tmp_path / "x.dpb")])


def test_bundle_refuses_a_library_that_fails_check_library(tmp_path):
    bad = archive(basic_library(("a.o", component("a", funcs=[("dp_decode", [], True)])),
                                attrs=V7EM))
    with pytest.raises(dp.DaisypackError, match="fails check-library"):
        run_bundle(tmp_path, bad, {"p": profile_body(lib="x.a")})
    assert not (tmp_path / "x.dpb").exists()


def test_bundle_refuses_objects_that_disagree_on_cpu_profile(tmp_path):
    lib = archive(basic_library(
        ("a.o", component("a", attrs=dict(profile=0x41))), attrs=V7EM))
    with pytest.raises(dp.DaisypackError, match="fails check-library"):
        run_bundle(tmp_path, lib, {"p": profile_body(lib="x.a")})
    errs = dp.check_library(dp.load_library(tmp_path / "x.a"))
    assert any("a.o" in e and "not Cortex-M" in e for e in errs), errs


def test_bundle_refuses_bad_profiles(tmp_path):
    lib = archive(basic_library(attrs=V7EM))
    with pytest.raises(dp.DaisypackError, match="not the library being bundled"):
        run_bundle(tmp_path, lib, {"p": profile_body(lib="other.a")})
    with pytest.raises(dp.DaisypackError, match="prebuilt stub"):
        run_bundle(tmp_path, lib, {"p": 'stub = "s.elf"\n' + profile_body(
            lib="x.a").split("\n", 2)[2]})
    with pytest.raises(dp.DaisypackError, match="TOML syntax"):
        run_bundle(tmp_path, lib, {"p": "this is not toml ="})
    with pytest.raises(dp.DaisypackError, match="unknown key"):
        run_bundle(tmp_path, lib, {"p": profile_body(lib="x.a") + "[bogus]\n"})
    assert not (tmp_path / "x.dpb").exists()


@pytest.mark.parametrize("name", ["o", "o.zip", "o.dpb.zip"])
def test_bundle_output_must_be_a_dpb(tmp_path, name):
    with pytest.raises(dp.DaisypackError, match=r"must be a \.dpb file"):
        cli(["bundle", "--stub-library", "x.a", "--profile-dir", ".",
                 "--platform", "p", "--version", "1", "-o", str(tmp_path / name)])


def test_bundle_of_a_library_without_attributes_records_none(tmp_path, capsys):
    z = synth(tmp_path, attrs=None)
    assert "no object carries ARM build attributes" in capsys.readouterr().err
    assert dp.load_library(z).cpu is None
    assert 'cpu = "none"' in zipfile.ZipFile(z).read("manifest.toml").decode()


def test_info_and_check_library_take_every_form(tmp_path, capsys):
    z = synth(tmp_path)
    d = unzip(z)
    for p in (z, d):
        assert dp.main(["info", str(p)]) == 0
        out = capsys.readouterr().out
        for want in ("platform   plat", "version    1.0", "library    plat.a",
                     "cpu        v7E-M", f"objects    {len(basic_library())}",
                     f"members    crc32 0x{dp.load_library(z).crc:08X}",
                     "profiles   1: plat-a", "library OK",
                     "bundle_format 1, tool_interface 1"):
            assert want in out, (want, out)
    for p in (z, d, tmp_path / "src" / "plat.a"):
        assert dp.main(["check-library", str(p)]) == 0
        out = capsys.readouterr().out
        assert "cpu v7E-M" in out and out.rstrip().endswith(": OK")


def test_stub_library_option_overrides_the_profiles_bundle(tmp_path):
    z = synth(tmp_path)
    other = synth(tmp_path, attrs=dict(arch=10), out="v7m.dpb", sub="s2")
    app, cfg = synth_app(tmp_path, dict(arch=13))
    r = pack(app, "-c", cfg, "--dry-run", "--bundle", z, "--stub-library", other)
    assert r.returncode == 0, r.stderr
    assert "cpu      library v7-M, app v7E-M: ok" in r.stdout


def test_env_bundles_find_the_profile_on_the_command_line(tmp_path):
    import os
    z = synth(tmp_path)
    app, cfg = synth_app(tmp_path, dict(arch=13))
    env = dict(os.environ, DAISYPACK_BUNDLES=str(z))
    r = subprocess.run([sys.executable, str(SCRIPT), "pack", str(app), "-c",
                        str(cfg), "--dry-run"], capture_output=True, text=True,
                       env=env)
    assert r.returncode == 0, r.stderr
    assert f"from {z} (profiles/plat-a.toml)" in r.stdout


# ---------------------------------------------------------------------------
# Loader refusals

def load_err(path, match):
    with pytest.raises(dp.DaisypackError, match=match):
        dp.load_library(path)


def test_newer_tool_interface_is_refused(tmp_path):
    d = unzip(synth(tmp_path))
    edit_manifest(d, "tool_interface = 1", "tool_interface = 7")
    load_err(d, r"needs tool interface 7.*provides interface 1")
    # also when the newer manifest uses keys this tool does not know
    edit_manifest(d, "tool_interface = 7", "tool_interface = 7\nfuture = 1")
    load_err(d, "tool interface 7")


def test_module_key_is_refused(tmp_path):
    d = unzip(synth(tmp_path))
    edit_manifest(d, "tool_interface = 1", 'tool_interface = 1\nmodule = "m.py"')
    load_err(d, r"platform modules are not supported by this tool "
                r"\(manifest names module 'm.py'\)")


def test_unknown_manifest_key_is_refused(tmp_path):
    d = unzip(synth(tmp_path))
    edit_manifest(d, "tool_interface = 1", "tool_interface = 1\ncolour = 1")
    load_err(d, "unknown key 'colour'")


def test_missing_manifest_key_is_refused(tmp_path):
    d = unzip(synth(tmp_path))
    edit_manifest(d, 'platform = "plat"\n', "")
    load_err(d, "missing 'platform'")


def test_missing_manifest_is_refused(tmp_path):
    d = unzip(synth(tmp_path))
    (d / "manifest.toml").unlink()
    load_err(d, "not a bundle: no manifest.toml")
    z = tmp_path / "nomanifest.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("objects/a.o", b"x")
    load_err(z, "not a bundle: no manifest.toml")


def test_unlisted_object_is_refused(tmp_path):
    d = unzip(synth(tmp_path))
    (d / "objects" / "extra.o").write_bytes(b"\x7fELF")
    load_err(d, "objects/extra.o is in the bundle but manifest.toml does not "
                "list it")


def test_missing_object_is_refused(tmp_path):
    d = unzip(synth(tmp_path))
    (d / "objects" / "core.o").unlink()
    load_err(d, "lists objects/core.o, which is not in the bundle")


def test_stray_entry_is_refused(tmp_path):
    d = unzip(synth(tmp_path))
    (d / "notes.txt").write_bytes(b"hi")
    load_err(d, "unexpected entry 'notes.txt'")


def test_manifest_cpu_must_match_the_objects(tmp_path):
    d = unzip(synth(tmp_path))
    edit_manifest(d, 'cpu = "v7E-M"', 'cpu = "v7-M"')
    load_err(d, "manifest cpu is 'v7-M', but its objects are built for 'v7E-M'")


def test_unsafe_zip_entry_names_are_refused(tmp_path):
    good = zipfile.ZipFile(synth(tmp_path)).read("manifest.toml")
    for bad in ("../evil.o", "/abs.o", "objects/../../x.o", "c:/x.o"):
        z = tmp_path / "bad.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("manifest.toml", good)
            zf.writestr(bad, b"x")
        load_err(z, "unsafe entry name")


def test_not_a_library_is_refused(tmp_path):
    p = tmp_path / "x.bin"
    p.write_bytes(b"hello")
    load_err(p, "not a component library")
    load_err(tmp_path / "nothing.a", "cannot read stub library")


def test_a_bundle_profile_must_name_the_bundles_library(tmp_path):
    z = synth(tmp_path)
    d = unzip(z)
    (d / "profiles" / "other.toml").write_bytes(
        profile_body(lib="other.a").encode())
    cfg = tmp_path / "app.toml"
    cfg.write_bytes(b'profile = "other"\n')
    with pytest.raises(dp.DaisypackError,
                       match="not the library this bundle replaces"):
        dp.load_config(cfg, [], [d])


def test_a_bundle_profile_may_not_use_a_prebuilt_stub(tmp_path):
    d = unzip(synth(tmp_path))
    (d / "profiles" / "pre.toml").write_bytes(
        b'stub = "x.elf"\n' + profile_body().split("\n", 2)[2].encode())
    cfg = tmp_path / "app.toml"
    cfg.write_bytes(b'profile = "pre"\n')
    with pytest.raises(dp.DaisypackError, match="may not name a prebuilt stub"):
        dp.load_config(cfg, [], [d])


# ---------------------------------------------------------------------------
# CPU check

def lib_with(tmp_path, **attrs):
    return dp.load_library(_write(tmp_path, basic_library(attrs=attrs)))


def _write(tmp_path, members):
    p = tmp_path / "l.a"
    p.write_bytes(archive(members))
    return p


def app_elf(attrs):
    secs = [Sec(".text", 0x24000000, b"\0" * 8)]
    if attrs is not None:
        secs.append(Sec(".ARM.attributes", 0, arm_attrs(**attrs), flags=0,
                        shtype=dp.SHT_ARM_ATTRIBUTES, noload=True))
    return dp.parse_elf(build_elf(secs), "app.elf")


def test_attributes_are_parsed(tmp_path):
    e = app_elf(dict(arch=13, fp=6))
    a = dp.arm_attributes(e)
    assert (a[6], a[7], a[10], a[5], a[67]) == (13, 0x4D, 6, "7E-M", "2.09")
    assert dp.arm_attributes(app_elf(None)) is None


def test_cpu_ok_lines(tmp_path):
    lib = lib_with(tmp_path)
    assert dp.cpu_check(lib, app_elf(dict(arch=13))) == \
        "cpu      library v7E-M, app v7E-M: ok"
    lib = lib_with(tmp_path, arch=10)               # v7-M library, v7E-M app
    assert dp.cpu_check(lib, app_elf(dict(arch=13))) == \
        "cpu      library v7-M, app v7E-M: ok"
    lib = lib_with(tmp_path, arch=13, fp=6)         # FP library, FP app
    assert dp.cpu_check(lib, app_elf(dict(arch=13, fp=6))) == \
        "cpu      library v7E-M FP, app v7E-M FP: ok"
    # an FP app with a soft library is fine
    assert dp.cpu_check(lib_with(tmp_path), app_elf(dict(arch=13, fp=6))).endswith("ok")


def test_cpu_newer_library_is_refused(tmp_path):
    lib = lib_with(tmp_path, arch=13)
    with pytest.raises(dp.DaisypackError, match="v7E-M, newer than the app's v7-M"):
        dp.cpu_check(lib, app_elf(dict(arch=10)))


def test_cpu_fp_library_needs_an_fp_app(tmp_path):
    lib = lib_with(tmp_path, arch=13, fp=6)
    with pytest.raises(dp.DaisypackError, match="uses the FPU"):
        dp.cpu_check(lib, app_elf(dict(arch=13)))


@pytest.mark.parametrize("arch,name", [(11, "v6-M"), (12, "v6S-M")])
def test_cpu_v6m_apps_are_out_of_scope(tmp_path, arch, name):
    with pytest.raises(dp.DaisypackError, match=f"{name}.*out of scope"):
        dp.cpu_check(lib_with(tmp_path), app_elf(dict(arch=arch)))


def test_cpu_non_m_app_is_refused(tmp_path):
    with pytest.raises(dp.DaisypackError, match="not Cortex-M"):
        dp.cpu_check(lib_with(tmp_path), app_elf(dict(arch=13, profile=0x41)))


def test_cpu_app_without_attributes_is_not_checked(tmp_path):
    assert dp.cpu_check(lib_with(tmp_path), app_elf(None)) == \
        "cpu      not checked: app has no ARM build attributes"


def test_cpu_library_without_attributes_is_not_checked(tmp_path):
    lib = dp.load_library(_write(tmp_path, basic_library()))
    assert lib.cpu is None
    assert dp.cpu_check(lib, app_elf(dict(arch=13))) == \
        "cpu      not checked: library has no ARM build attributes"


def test_library_cpu_is_the_newest_object(tmp_path):
    lib = dp.load_library(_write(tmp_path, basic_library(
        ("x.o", component("x", attrs=dict(arch=13, fp=6))), attrs=dict(arch=10))))
    assert lib.cpu == dp.Cpu(13, True) and lib.cpu.text == "v7E-M+fp"


def test_cpu_in_the_report_and_record_through_a_bundle(tmp_path):
    z = synth(tmp_path)
    app, cfg = synth_app(tmp_path, dict(arch=13))
    out = tmp_path / "out.elf"
    r = pack(app, "-c", cfg, "-o", out, "--bundle", z)
    assert r.returncode == 0, r.stderr
    assert "  cpu      library v7E-M, app v7E-M: ok" in r.stdout
    assert f"profile    plat-a from {z} (profiles/plat-a.toml)" in r.stdout
    rec = dp.stub_record(dp.read_elf(out))
    assert "cpu=v7E-M\n" in rec and "library=plat.a\n" in rec
    assert f"library_members_crc32=0x{dp.load_library(z).crc:08X}\n" in rec


def test_cli_refuses_a_newer_library(tmp_path):
    z = synth(tmp_path)
    app, cfg = synth_app(tmp_path, dict(arch=10))
    r = pack(app, "-c", cfg, "-o", tmp_path / "o.elf", "--bundle", z)
    assert r.returncode == 1 and "newer than the app's v7-M" in r.stderr
    assert not (tmp_path / "o.elf").exists()


def test_cli_app_without_attributes_packs_with_a_note(tmp_path):
    z = synth(tmp_path)
    app, cfg = synth_app(tmp_path, None)
    r = pack(app, "-c", cfg, "-o", tmp_path / "o.elf", "--bundle", z)
    assert r.returncode == 0, r.stderr
    assert "cpu      not checked: app has no ARM build attributes" in r.stdout


def test_cli_prebuilt_stub_skips_the_check():
    stub = ROOT / "build" / "stubs" / "daisy-seed" / "daisy-seed-no-bl" / \
        "daisy-seed-no-bl.elf"
    app = APPS / "selftest-ram-no-bl.elf"
    if not stub.exists() or not app.exists():
        pytest.skip("Daisy Seed stub or self-test app not built")
    r = pack(app, "-c", APP_CFG / "ram-no-bl.toml", "--profile-dir", PROFILE_DIR,
             "--stub", stub, "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "cpu      not checked: prebuilt stub" in r.stdout


def test_real_selftest_apps_and_library_carry_v7em_no_fp():
    need_daisy()
    lib = dp.load_library(ARCHIVE)
    assert lib.cpu == dp.Cpu(13, False)
    apps = sorted(APPS.glob("*.elf"))
    if not apps:
        pytest.skip("self-test apps not built")
    for p in apps:
        a = dp.arm_attributes(dp.read_elf(p))
        assert (a[6], a[7], a.get(10, 0)) == (13, 0x4D, 0), p.name
        assert dp.cpu_check(lib, dp.read_elf(p)) == \
            "cpu      library v7E-M, app v7E-M: ok"


# ---------------------------------------------------------------------------
# Finding bundles and profiles

def layer_bundle(tmp_path, tag, name):
    return synth(tmp_path, profiles={"p": profile_body(tag)}, out=f"{name}.dpb",
                 sub=f"s-{name}")


def desc(tmp_path, dirs=(), bundles=()):
    cfg = tmp_path / "ord.toml"
    cfg.write_bytes(b'profile = "p"\n')
    return dp.load_config(cfg, list(dirs), list(bundles)).profile.description


def test_profile_search_order(tmp_path, monkeypatch):
    """--profile-dir, --bundle, $DAISYPACK_PROFILES, $DAISYPACK_BUNDLES,
    <tool>/profiles, the sidecar *.dpb beside the tool: the first match wins."""
    tool = tmp_path / "tool"
    (tool / "profiles").mkdir(parents=True)
    monkeypatch.setattr(dp, "__file__", str(tool / "daisypack.py"))
    dirs = {}
    for tag in "DET":
        (tmp_path / f"d{tag}").mkdir()
        (tmp_path / f"d{tag}" / "p.toml").write_bytes(profile_body(tag).encode())
    (tool / "profiles" / "p.toml").write_bytes(profile_body("T").encode())
    bB = layer_bundle(tmp_path, "B", "bB")
    bF = layer_bundle(tmp_path, "F", "bF")
    bG = layer_bundle(tmp_path, "G", "bG")
    (tool / "g.dpb").write_bytes(bG.read_bytes())
    monkeypatch.setenv("DAISYPACK_PROFILES", str(tmp_path / "dE"))
    monkeypatch.setenv("DAISYPACK_BUNDLES", str(bF))
    (tool / "profiles" / "p.toml").write_bytes(profile_body("T").encode())
    args = dict(dirs=[tmp_path / "dD"], bundles=[bB])
    assert desc(tmp_path, **args) == "D"
    assert desc(tmp_path, bundles=[bB]) == "B"
    assert desc(tmp_path) == "E"
    monkeypatch.delenv("DAISYPACK_PROFILES")
    assert desc(tmp_path) == "F"
    monkeypatch.delenv("DAISYPACK_BUNDLES")
    assert desc(tmp_path) == "T"
    (tool / "profiles" / "p.toml").unlink()
    assert desc(tmp_path) == "G"
    # a --bundle or $DAISYPACK_BUNDLES turns the sidecar off
    assert desc(tmp_path, bundles=[bB]) == "B"
    monkeypatch.setenv("DAISYPACK_BUNDLES", str(bF))
    (tool / "g.dpb").unlink()
    assert desc(tmp_path) == "F"
    # only *.dpb files beside the tool count, not other names or directories
    (tool / "g.zip").write_bytes(bG.read_bytes())
    monkeypatch.delenv("DAISYPACK_BUNDLES")
    with pytest.raises(dp.DaisypackError, match="not found; searched"):
        desc(tmp_path)


def test_env_bundles_may_name_a_directory_of_bundles(tmp_path, monkeypatch):
    d = tmp_path / "many"
    d.mkdir()
    (d / "x.dpb").write_bytes(layer_bundle(tmp_path, "X", "bX").read_bytes())
    (d / "y.zip").write_bytes(layer_bundle(tmp_path, "Y", "bY").read_bytes())
    monkeypatch.setattr(dp, "__file__", str(tmp_path / "t" / "daisypack.py"))
    monkeypatch.setenv("DAISYPACK_BUNDLES", str(d))
    assert desc(tmp_path) == "X"


def test_missing_bundle_option_is_an_error(tmp_path):
    cfg = tmp_path / "ord.toml"
    cfg.write_bytes(b'profile = "p"\n')
    with pytest.raises(dp.DaisypackError, match="--bundle .*: not found"):
        dp.load_config(cfg, [], [tmp_path / "nope.dpb"])


def test_not_found_names_the_bundles_searched(tmp_path):
    z = layer_bundle(tmp_path, "B", "bB")
    cfg = tmp_path / "ord.toml"
    cfg.write_bytes(b'profile = "zzz"\n')
    with pytest.raises(dp.DaisypackError, match="not found; searched: .*bB.dpb"):
        dp.load_config(cfg, [], [z])


def test_extends_inside_a_bundle_searches_the_bundle_first(tmp_path):
    parent = profile_body("bundle parent")
    child = 'extends = "parent"\n[handoff]\nirq = "quiesce"\n'
    z = synth(tmp_path, profiles={"parent": parent, "child": child})
    other = tmp_path / "other"
    other.mkdir()
    (other / "parent.toml").write_bytes(profile_body("dir parent").encode())
    cfg = tmp_path / "ord.toml"
    cfg.write_bytes(b'profile = "child"\n')
    p = dp.load_config(cfg, [other], [z]).profile
    assert p.description == "bundle parent" and p.irq == "quiesce"
    assert p.bundle is not None and p.stub_library.name == "plat.a"
    assert "child.toml" in p.origin and str(z) in p.origin


def test_a_bundle_profile_may_extend_one_found_elsewhere(tmp_path):
    d = unzip(synth(tmp_path))
    (d / "profiles" / "child.toml").write_bytes(
        b'extends = "base"\ndescription = "c"\nstub_library = "plat.a"\n'
        b'components = []\n')
    other = tmp_path / "other"
    other.mkdir()
    body = profile_body("base").replace('stub_library = "plat.a"\n', "")
    (other / "base.toml").write_bytes(body.encode())
    cfg = tmp_path / "ord.toml"
    cfg.write_bytes(b'profile = "child"\n')
    p = dp.load_config(cfg, [other], [d]).profile
    assert p.description == "c" and p.region_start == 0x90040000
    assert p.bundle is not None
