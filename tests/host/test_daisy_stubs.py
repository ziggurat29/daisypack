"""Tests for the Daisy Seed stubs: each variant loads a packed self-test app in
the unicorn emulator, runs the app's own checks, and shows its diagnostics.

They need the stubs (make -C src/stubs/daisy-seed) and the self-test apps
(make -C tests/apps/selftest) built, in the docker image; they skip cleanly
without them, or without unicorn. The MMIO registers are plain memory here, so
what is asserted is what the hooks write, not what the hardware does with it.
"""

import struct
import subprocess
import sys

import pytest

pytest.importorskip("unicorn")

import daisypack  # noqa: E402
import stubemu  # noqa: E402
from conftest import PROFILE_DIR, ROOT, SCRIPT  # noqa: E402
from stubemu import FILL  # noqa: E402

STUBS = ROOT / "build" / "stubs" / "daisy-seed"
APPS = ROOT / "build" / "apps" / "selftest"
APP_CFG = ROOT / "tests" / "apps" / "selftest"

# the diagnostic contract (src/stubs/daisy-seed/daisy_seed_diag.h)
DIAG_FAIL, DIAG_CYCLES, DIAG_APP = 0x38800FF0, 0x38800FF4, 0x38800FF8
BOOT_STATUS, BOOT_VERSION = 0x38800000, 0x38800008
INF_TIMEOUT = 0xB0074EFA
APP_PASS = 0x600DF00D
FILL_WORD = FILL * 0x01010101
AIRCR, AIRCR_RESET = 0xE000ED0C, 0x05FA0004
RCC_AHB4ENR, PWR_CR1 = 0x580244E0, 0x58024800
GPIOC_MODER, GPIOC_BSRR = 0x58020800, 0x58020818
DWT_CYCCNT = 0xE0001004

REGION = {"stock-bl": 0x90040000, "no-bl": 0x08000000}
LAYOUTS = ("ram", "mixed", "regions", "sdram", "sdram-reinit", "deflate")
VARIANTS = [(host, timing) for host in ("stock-bl", "no-bl")
            for timing in (False, True)]
SDRAM = (0xC0000000, 0xC4000000)


def sdram_layout(layout):
    return layout.startswith("sdram")


def vname(host, timing, layout=""):
    """The prebuilt variant: the sdram layouts need ds_sdram_16mx32, which is in the
    -sdram variants (a linked stub gets it from the profile's `requires`); the
    deflate layout needs dec_deflate_tab, which is in the -deflate variants."""
    if layout == "deflate":
        if timing:
            pytest.skip("no timing variant with dec_deflate_tab")
        return f"daisy-seed-{host}-deflate"
    if sdram_layout(layout):
        if timing:
            pytest.skip("no timing variant with ds_sdram_16mx32")
        return f"daisy-seed-{host}-sdram"
    return f"daisy-seed-{host}" + ("-timing" if timing else "")


def stub_elf(host, timing, layout=""):
    n = vname(host, timing, layout)
    return STUBS / n / f"{n}.elf"


def with_poison(addr, data):
    """The row's bytes as the sdram self-test leaves them after a pass: its
    first, last and (4 KiB or more) middle four bytes overwritten with
    0xDEADBEEF (selftest.c poison_sdram)."""
    out = bytearray(data)
    n = len(out)
    spans = [0, n - 4] + ([n // 2] if n >= 4096 else [])
    for s in spans:
        for i in range(s, s + 4):
            out[i] = (0xEF, 0xBE, 0xAD, 0xDE)[(addr + i) & 3]
    return bytes(out)


def app_elf(layout, host):
    return APPS / f"selftest-{layout}-{host}.elf"


def need(*paths):
    for p in paths:
        if not p.exists():
            pytest.skip(f"{p.name} not built: run the docker builds "
                        f"(make -C src/stubs/daisy-seed, make -C tests/apps/selftest)")


_packed = {}


def pack(tmp_factory, layout, host, timing):
    """Pack the self-test app with the stub variant; returns the output path."""
    key = (layout, host, timing)
    if key not in _packed:
        need(stub_elf(host, timing, layout), app_elf(layout, host))
        out = tmp_factory.mktemp("daisy") / f"{layout}-{vname(host, timing, layout)}.elf"
        r = subprocess.run(
            [sys.executable, str(SCRIPT), "pack", str(app_elf(layout, host)),
             "-c", str(APP_CFG / f"{layout}-{host}.toml"),
             "--profile-dir", str(PROFILE_DIR),
             "--stub", str(stub_elf(host, timing, layout)), "-o", str(out)],
            capture_output=True, text=True, cwd=ROOT)
        assert r.returncode == 0, r.stderr
        _packed[key] = out
    return _packed[key]


def load_image(emu, out):
    """Put the packed ELF's PT_LOAD bytes in the emulated memory; returns the
    image bytes of the region start (for finding the header)."""
    d = out.read_bytes()
    phoff, = struct.unpack_from("<I", d, 0x1C)
    phentsize, phnum = struct.unpack_from("<HH", d, 0x2A)
    segs = []
    for i in range(phnum):
        t, off, _va, pa, fsz, _msz, _fl, _al = struct.unpack_from(
            "<8I", d, phoff + i * phentsize)
        if t == 1 and fsz:
            emu.uc.mem_write(pa, d[off:off + fsz])
            segs.append((pa, d[off:off + fsz]))
    return segs


def boot(emu, host, wstops, **kw):
    """Reset-start at the region's vector table; returns the stop name."""
    sp, entry = struct.unpack("<II", bytes(emu.uc.mem_read(REGION[host], 8)))
    return emu.run(entry, {}, sp=sp, wstops=wstops, cycle_reg=DWT_CYCCNT, **kw)


# ---------------------------------------------------------------------------
# Static checks on the four stub ELFs

@pytest.mark.parametrize("host,timing", VARIANTS)
def test_stub_info(host, timing, capsys):
    elf = stub_elf(host, timing)
    need(elf)
    stub = daisypack.read_stub(elf)
    info = stub.info
    assert info.id == vname(host, timing) and len(info.id) <= 32
    methods = info.methods
    if isinstance(methods, int):
        methods = {n for n in range(32) if methods >> n & 1}
    assert set(methods) == {0, 1, 2, 4}
    assert list(info.work) == [0] * 8
    assert info.stack % 8 == 0 and info.stack >= 48
    # 1008 to 1184 B as one hooks.c; 1164 to 1424 B as separately compiled
    # components (each has its own literal pool and table entries, and the
    # decoders, hooks and failure path are called through tables or by symbol)
    assert stub.size < 1472
    with capsys.disabled():
        print(f"\n[{info.id}] loadable size {stub.size} B, stack {info.stack} B")


@pytest.mark.parametrize("host", ["stock-bl", "no-bl"])
def test_deflate_stub_info(host, capsys):
    """The -deflate variants say they decode method 3, and what it needs."""
    elf = stub_elf(host, False, "deflate")
    need(elf)
    info = daisypack.read_stub(elf).info
    methods = info.methods
    if isinstance(methods, int):
        methods = {n for n in range(32) if methods >> n & 1}
    assert set(methods) == {0, 1, 2, 3, 4}
    assert list(info.work) == [0, 0, 0, 2176, 0, 0, 0, 0]
    assert info.stack % 8 == 0 and info.stack >= 344
    with capsys.disabled():
        print(f"\n[{info.id}] loadable size {daisypack.read_stub(elf).size} B, "
              f"stack {info.stack} B, work {info.work[3]} B")


@pytest.mark.parametrize("host", ["stock-bl", "no-bl"])
def test_deflate_bit_stub_info(host, capsys):
    """The -deflate-bit variants decode method 3 with the bit-at-a-time
    decoder: a smaller work area and stack than dec_deflate_tab's."""
    elf = STUBS / f"daisy-seed-{host}-deflate-bit" / f"daisy-seed-{host}-deflate-bit.elf"
    need(elf)
    st = daisypack.read_stub(elf)
    methods = st.info.methods
    if isinstance(methods, int):
        methods = {n for n in range(32) if methods >> n & 1}
    assert set(methods) == {0, 1, 2, 3, 4}
    assert list(st.info.work) == [0, 0, 0, 1024, 0, 0, 0, 0]
    assert st.info.stack % 8 == 0 and st.info.stack >= 224
    default = daisypack.read_stub(stub_elf(host, False, "deflate"))
    with capsys.disabled():
        print(f"\n[{st.info.id}] loadable size {st.size} B (dec_deflate_tab variant "
              f"{default.size} B), stack {st.info.stack} B, work {st.info.work[3]} B")


# ---------------------------------------------------------------------------
# The self-test app, loaded by each stub variant

@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("host,timing", VARIANTS)
def test_selftest_passes(tmp_path_factory, layout, host, timing):
    out = pack(tmp_path_factory, layout, host, timing)
    emu = stubemu.Emu.get()
    load_image(emu, out)
    got = boot(emu, host, {"app": DIAG_APP})
    assert got == "app", "the app never reported"
    assert emu.last_write == (DIAG_APP, APP_PASS), hex(emu.last_write[1])

    # failure word untouched
    assert emu.word(DIAG_FAIL) == FILL_WORD
    if host == "no-bl":
        # the hand-off hook wrote libDaisy's boot_info: version v6_1, INVALID
        assert emu.word(BOOT_VERSION) == 3
        assert emu.word(BOOT_STATUS) == 0
    else:
        # the bootloader owns boot_info: the stub left it alone
        assert emu.word(BOOT_VERSION) == FILL_WORD
        assert emu.word(BOOT_STATUS) == FILL_WORD
    if timing:
        assert emu.word(DIAG_CYCLES) not in (0, FILL_WORD)
    else:
        assert emu.word(DIAG_CYCLES) == FILL_WORD


@pytest.mark.parametrize("layout", LAYOUTS)
def test_rows_loaded(tmp_path_factory, layout):
    """Independently of the app: every RAM-bound section's bytes are at its
    load address after the stub ran (stopped at the app's first instruction
    of work: its result write), and zero-filled sections are zero."""
    host, timing = "no-bl", False
    out = pack(tmp_path_factory, layout, host, timing)
    emu = stubemu.Emu.get()
    load_image(emu, out)
    assert boot(emu, host, {"app": DIAG_APP}) == "app"
    ie = daisypack.read_elf(app_elf(layout, host))
    checked = 0
    for s in daisypack.loadable_sections(ie):
        if s.lma >= 0x08000000 and s.lma < 0x08020000:
            continue    # in place
        want = bytes(ie.section_bytes(s))
        if SDRAM[0] <= s.lma < SDRAM[1]:
            want = with_poison(s.lma, want)    # the app poisons it after a pass
        assert bytes(emu.uc.mem_read(s.lma, s.size)) == want, s.name
        checked += 1
    assert checked >= 3
    zeroed = [s for s in daisypack.nobits_sections(ie)
              if s.name == ".zero_buf" or s.name.startswith(".z_")]
    assert len(zeroed) == {"ram": 0, "mixed": 1, "regions": 4, "sdram": 1,
                           "sdram-reinit": 1, "deflate": 0}[layout]
    for zb in zeroed:
        want = bytes(zb.size)
        if SDRAM[0] <= zb.addr < SDRAM[1]:
            want = with_poison(zb.addr, want)
        assert bytes(emu.uc.mem_read(zb.addr, zb.size)) == want, zb.name


# The FMC pins of the board (port letter -> pins), all AF12
FMC_PINS = {"C": [0], "D": [0, 1, 8, 9, 10, 14, 15], "E": [0, 1] + list(range(7, 16)),
            "F": list(range(0, 6)) + list(range(11, 16)),
            "G": [0, 1, 2, 4, 5, 8, 15], "H": [2, 3, 5] + list(range(8, 16)),
            "I": list(range(0, 8)) + [9, 10]}


@pytest.mark.parametrize("host", ["stock-bl", "no-bl"])
def test_sdram_bringup_registers(tmp_path_factory, host):
    """What ds_sdram_16mx32 wrote (the MMIO is plain memory in the emulator, so this
    is the values, not the hardware's response): clocks, pins, FMC enable,
    the SDRAM control and timing words, the last command (load mode
    register), and the refresh rate."""
    out = pack(tmp_path_factory, "sdram", host, False)
    emu = stubemu.Emu.get()
    load_image(emu, out)
    assert boot(emu, host, {"app": DIAG_APP}) == "app"
    assert emu.word(0x580244D4) >> 12 & 1                       # FMC clock
    assert emu.word(RCC_AHB4ENR) >> 2 & 0x7F == 0x7F           # GPIOC..I clocks
    for i, (port, pins) in enumerate(FMC_PINS.items()):
        base = 0x58020800 + 0x400 * i
        assert chr(ord("C") + i) == port
        moder = sum(2 << 2 * p for p in pins)
        ospeed = sum(3 << 2 * p for p in pins)
        afr = sum(0xC << 4 * (p & 7) for p in pins if p < 8), \
            sum(0xC << 4 * (p & 7) for p in pins if p >= 8)
        assert emu.word(base + 0x00) == moder, port
        assert emu.word(base + 0x08) == ospeed, port
        assert (emu.word(base + 0x20), emu.word(base + 0x24)) == afr, port
    assert emu.word(0x52004000) >> 31 & 1                       # FMC enable
    assert emu.word(0x52004140) == 0x19E9                       # SDCR1
    assert emu.word(0x52004148) == 0x02227591                   # SDTR1
    assert emu.word(0x52004150) == 0x46414                      # load mode register
    assert emu.word(0x52004154) == 230 << 1                     # refresh rate


@pytest.mark.parametrize("layout", ["sdram", "sdram-reinit"])
@pytest.mark.parametrize("host", ["stock-bl", "no-bl"])
def test_sdram_access_is_device_safe(tmp_path_factory, layout, host):
    """The SDRAM is Device memory with the MPU off: an unaligned halfword or
    word access to it faults on the chip. Neither the stub nor the app may
    make one (the emulator would let it pass, so watch for it)."""
    from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
    out = pack(tmp_path_factory, layout, host, False)
    emu = stubemu.Emu.get()
    load_image(emu, out)
    bad, seen = [], [0]

    def cb(_uc, _access, addr, size, _value, _user):
        seen[0] += 1
        if size > 1 and addr % size:
            bad.append((addr, size))

    hooks = [emu.uc.hook_add(t, cb, begin=SDRAM[0], end=SDRAM[1] - 1)
             for t in (UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE)]
    try:
        assert boot(emu, host, {"app": DIAG_APP}) == "app"
    finally:
        for h in hooks:
            emu.uc.hook_del(h)
    assert emu.last_write == (DIAG_APP, APP_PASS)
    assert seen[0] > 1000, "the SDRAM was hardly touched"
    assert not bad, [(hex(a), n) for a, n in bad[:8]]


# ---------------------------------------------------------------------------
# Failure hooks

def find_header(emu, out):
    """Address of the SLI header: from the stub's head, word at +8."""
    for pa, data in load_image(emu, out):
        i = data.find(b"DPAK")
        if i >= 0 and i >= 4:
            return struct.unpack_from("<I", data, i + 4)[0]
    raise AssertionError("no stub head in the image")


@pytest.mark.parametrize("field,reason", [(0, 1), (32, 5)],
                         ids=["bad-magic", "bad-table-crc"])
@pytest.mark.parametrize("host", ["stock-bl", "no-bl"])
def test_failure_hook(tmp_path_factory, host, field, reason):
    out = pack(tmp_path_factory, "mixed", host, False)
    emu = stubemu.Emu.get()
    hdr = find_header(emu, out)
    word = emu.word(hdr + field)
    emu.uc.mem_write(hdr + field, struct.pack("<I", word ^ 0x1))
    if host == "stock-bl":
        got = boot(emu, host, {"reset": AIRCR})
        assert got == "reset"
        assert emu.last_write == (AIRCR, AIRCR_RESET)
        assert emu.word(BOOT_STATUS) == INF_TIMEOUT
    else:
        got = boot(emu, host, {"led": GPIOC_BSRR})
        assert got == "led"
        assert emu.last_write == (GPIOC_BSRR, 1 << 7)          # LED on
        assert emu.word(GPIOC_MODER) >> 14 & 3 == 1            # PC7 output
        assert emu.word(RCC_AHB4ENR) >> 2 & 1                  # GPIOC clock
        assert emu.word(BOOT_STATUS) == FILL_WORD              # not touched
    assert emu.word(DIAG_FAIL) == 0xFA110000 | reason
    assert emu.word(RCC_AHB4ENR) >> 28 & 1                     # backup SRAM clock
    assert emu.word(PWR_CR1) >> 8 & 1                          # DBP
