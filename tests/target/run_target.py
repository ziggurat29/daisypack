#!/usr/bin/env python3
"""Hardware test runner for the Daisy Seed stubs (daisypack step 5).

Packs the self-test app with each Daisy Seed stub variant, flashes the board
through an ST-LINK with STM32_Programmer_CLI, poisons the RAM the stub must
load, resets, and reads the diagnostic words the stub and the app leave in
backup SRAM.

    run_target.py [CASE|GLOB ...] [--list] [--build] [--dry-run] [--no-board]
                  [--via-unpack]
    run_target.py flash-packed PACKED.elf --profile stock-bl|no-bl [--read-diag]

Stdlib only. See tests/target/README.md.
"""

import argparse
import fnmatch
import os
import re
import shutil
import struct
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src" / "tool"))
import daisypack as dp  # noqa: E402

DAISYPACK = ROOT / "src" / "tool" / "daisypack.py"
PROFILE_DIR = "src/stubs/daisy-seed/profiles"
OUT_DIR = "build/target"

# ---------------------------------------------------------------------------
# Board facts (src/stubs/daisy-seed/daisy_seed_diag.h, NOTES.md section 7)

BKPSRAM = 0x38800000
BOOT_INFO_STATUS = BKPSRAM + 0x0
BOOT_INFO_DATA = BKPSRAM + 0x4
BOOT_INFO_VERSION = BKPSRAM + 0x8
DIAG_FAIL = 0x38800FF0
DIAG_CYCLES = 0x38800FF4
DIAG_APP_RESULT = 0x38800FF8
DIAG_APP_IRQ = 0x38800FFC
# DIAG_APP_IRQ: the interrupt state the app was handed (selftest.c)
IRQ_BASE = 0x1A000000
IRQ_SYSTICK = 0x1     # SysTick running
IRQ_ENABLED = 0x2     # an NVIC line enabled
IRQ_PENDING = 0x4     # an NVIC line pending
IRQ_EARLY = 0x8       # an exception ran before the app's reset handler
IRQ_BITS = ((IRQ_SYSTICK, "SysTick running"), (IRQ_ENABLED, "NVIC line enabled"),
            (IRQ_PENDING, "NVIC line pending"),
            (IRQ_EARLY, "exception before reset handler"))
RCC_AHB2ENR = 0x580244DC          # RM0433: RCC base 0x58024400 + 0xDC
RCC_AHB2ENR_D2SRAM_ALL = 7 << 29  # D2SRAM1EN, D2SRAM2EN, D2SRAM3EN
RCC_AHB4ENR = 0x580244E0
RCC_AHB4ENR_BKPRAMEN = 1 << 28
PWR_CR1 = 0x58024800
PWR_CR1_DBP = 1 << 8
D2_SRAM = (0x30000000, 0x30048000)    # [start, end) of D2 SRAM1..3
# The SDRAM: the FMC is off at reset, so the debugger cannot reach it before
# the stub has brought it up. Rows there are never poisoned from here; the
# app poisons them itself after a pass (selftest.c).
SDRAM = (0xC0000000, 0xC4000000)
# The other RAM the debugger can reach: [start, end). Guard bytes are only
# checked inside these.
ITCM = (0x00000000, 0x00010000)
DTCM = (0x20000000, 0x20020000)
AXI_SRAM = (0x24000000, 0x24080000)
RAM_RANGES = (ITCM, DTCM, AXI_SRAM, D2_SRAM)
# The top half of DTCM is the stack and the stub's scratch: always "owned".
DTCM_TOP = (0x20010000, 0x20020000)

BOOT_VERSION_V6_1 = 3             # what ds_boot_info writes (libDaisy's boot_info)
BOOT_STATUS_INVALID = 0
POISON = 0xDEADBEEF
POISON_STRIDE = 1024              # a poisoned word in a row every this many bytes
GUARD_LEN = 4                     # guard bytes on each side of a row

APP_PASS = 0x600DF00D
APP_FAIL_BASE = 0xBAD00000
FAIL_BASE = 0xFA110000
FAIL_TABLE_CRC = FAIL_BASE | 5
INF_TIMEOUT = 0xB0074EFA
CORE_HZ = 64_000_000
# seconds beyond a profile's wait to keep polling for a verdict (no --settle)
EXTRA_WAIT = 4.0

CUBE_DEFAULT = ("C:/Program Files/STMicroelectronics/STM32Cube/"
                "STM32CubeProgrammer/bin/STM32_Programmer_CLI.exe")
QSPI_LOADER = "IS25LP064A_DaisySeed3.stldr"
CONN_UR = ["-c", "port=SWD", "mode=UR", "reset=HWrst"]
CONN_HOT = ["-c", "port=SWD", "mode=HOTPLUG"]


@dataclass(frozen=True)
class Prof:
    name: str
    region: tuple    # [start, limit) of the packed image
    target: str      # "flash" (internal) or "qspi"
    wait: float      # seconds from reset to reading the diag words
    # boot_info as armed before the reset: (status, version or None to leave)
    arm_boot_info: tuple = (0, None)
    # a passing run must leave boot_info as (status, version) (the stub wrote
    # it at the hand-off); None when the stub does not write it
    expect_boot_info: tuple = None
    # [(start, end)] of RAM something before the stub writes (a bootloader):
    # guard bytes there are owned, not checked
    owned: tuple = ()


# What the stock bootloader (v6.4) writes before it jumps [measured
# 2026-12-20: one word in 64 poisoned over D2, AXI and the low half of DTCM,
# a stock-bl image with no rows there; the spans rounded out to 1 KiB]
STOCK_BL_RAM = ((0x20002000, 0x20004C00), (0x24078000, 0x2407D000),
                (0x30000000, 0x30000400), (0x30002000, 0x30002400),
                (0x30004000, 0x30004400))

PROFILES = {
    # ds_boot_info writes version 3, status INVALID: armed with the opposite,
    # so that a hand-off that never reached backup SRAM shows
    "no-bl": Prof("no-bl", (0x08000000, 0x08020000), "flash", 1.0,
                  (0xFFFFFFFF, 0), (BOOT_STATUS_INVALID, BOOT_VERSION_V6_1)),
    # the stock bootloader's DFU window is about 2 s before it jumps; it
    # reads boot_info.status, so that stays 0 and the stub leaves it alone
    "stock-bl": Prof("stock-bl", (0x90040000, 0x907FF000), "qspi", 4.0,
                     owned=STOCK_BL_RAM),
}
# no-bl first: the stock bootloader is written once, and stays on the board.
PROFILE_ORDER = ("no-bl", "stock-bl")


class RunnerError(Exception):
    pass


# ---------------------------------------------------------------------------
# Cases

@dataclass(frozen=True)
class Case:
    name: str
    profile: str     # key of PROFILES
    layout: str      # "ram", "mixed", "regions", "sdram", "sdram-reinit" or "deflate"
    suffix: str = ""  # the stub variant is daisy-seed-<profile><suffix> (a
    #                   prebuilt ld variant, see variants.mk)
    # The same stub, linked by the packer (--linked glue|table): the
    # profile's components, plus these, less those. Must name the same
    # component set as the variant.
    add: tuple = ()
    remove: tuple = ()
    flags: tuple = ()  # further pack options for a linked stub
    # "pass": the app must pass
    # "table_crc": corrupted image, the stub must fail
    # "no_pass": negative control, the app must NOT pass
    expect: str = "pass"
    what: str = ""    # what the case is for, for --list
    # Components a linked stub gets without being asked, because rows load
    # into a RAM range that requires them ([memory.X] requires): not passed
    # as --stub-add, but part of the variant's component set. (A prebuilt
    # variant has to name them itself: the packer can only warn.) Also the
    # decoder the rows' method needs (dec_deflate_tab), likewise linked unasked.
    needs: tuple = ()
    # The app config is tests/apps/selftest/<cfg>-<profile>.toml instead of
    # <layout>-<profile>.toml, when cfg is set
    cfg: str = ""
    # The interrupt policy the config asks for ("quiesce"): the prebuilt
    # variants do not have irq_quiesce, so the case needs a linked stub
    irq: str = ""
    # What DIAG_APP_IRQ must show (it is only shown for the other cases):
    # "quiet": exactly IRQ_BASE, nothing live and no early handler
    # "live": something the stock bootloader left live was seen: a running
    # SysTick, an enabled or pending line, or an exception taken before the
    # app's Reset_Handler (the control that proves the word can see it). Not
    # SysTick alone: its tick is usually taken at the hand-off, and the app's
    # handler then stops it before Reset_Handler looks [measured 2026-12-20]
    irq_check: str = ""

    @property
    def timing(self):
        return "ds_timing" in self.add

    @property
    def variant(self):
        return f"daisy-seed-{self.profile}{self.suffix}"

    @property
    def stub(self):
        return f"build/stubs/daisy-seed/{self.variant}/{self.variant}.elf"

    @property
    def app(self):
        return f"build/apps/selftest/selftest-{self.layout}-{self.profile}.elf"

    @property
    def config(self):
        return f"tests/apps/selftest/{self.cfg or self.layout}-{self.profile}.toml"

    @property
    def packed(self):
        return f"{OUT_DIR}/{self.name}.elf"

    @property
    def hexfile(self):
        return f"{OUT_DIR}/{self.name}.hex"

    def describe(self):
        outcome = {"pass": "app must pass",
                   "table_crc": "stub must fail: table_crc corrupted",
                   "no_pass": "negative control: app must NOT pass"}[self.expect]
        extra = f"; {self.what}" if self.what else ""
        if self.irq:
            extra += f"; irq = {self.irq} (needs a linked stub)"
        return f"{self.layout} layout, stub {self.variant}; {outcome}{extra}"


# The default deflate decoder (table-driven): in the library, but in no shipped
# variant
DEFLATE = "dec_deflate_tab"
# Its bit-at-a-time alternative (an alt_decoder: the packer never picks it by
# itself, so a linked stub gets it by --stub-add)
DEFLATE_BIT = "dec_deflate"

# Stub components of the launcher-left-caches-on cases (variants.mk)
SIMLC = ("ds_timing", "ds_sim_launcher_caches")
# No cache maintenance at all: ds_nomaint stands in for ds_cache_handoff (and
# so ds_ccr_now, which only the handoff pulls in)
NOMAINT = ("ds_nomaint",) + SIMLC
NOMAINT_REMOVE = ("ds_cache_handoff", "ds_ccr_now")


def all_cases():
    out = []
    for prof in PROFILE_ORDER:
        for layout in ("ram", "mixed"):
            for timing in (False, True):
                name = f"{layout}-{prof}" + ("-timing" if timing else "")
                control = prof == "stock-bl" and layout == "ram" and not timing
                out.append(Case(name, prof, layout,
                                "-timing" if timing else "",
                                ("ds_timing",) if timing else (),
                                irq_check="live" if control else "",
                                what="control for the irq cases: what the "
                                     "bootloader left live must reach the app"
                                     if control else ""))
        out.append(Case(f"regions-{prof}", prof, "regions",
                        what="rows in every RAM, at RAM edges, odd, zero-filled"))
        # rows in the SDRAM: the stub brings up the FMC (ds_sdram_16mx32, which the
        # profile's [memory.sdram] requires)
        # the interrupt policies (design 13.6): the app records the interrupt
        # state it was handed in DIAG_APP_IRQ. Under quiesce nothing may be
        # live; the plain stock-bl case is the control that shows the
        # bootloader's SysTick, so the check is known to be able to see it.
        out.append(Case(f"quiesce-{prof}", prof, "ram", cfg="ram-quiesce",
                        irq="quiesce", irq_check="quiet",
                        what="the app must see nothing live and no early handler"))
        out.append(Case(f"sdram-{prof}", prof, "sdram", "-sdram", needs=("ds_sdram_16mx32",),
                        what="rows in SDRAM: lz4, stored, odd, 1 MiB zero, last byte"))
        out.append(Case(f"sdram-reinit-{prof}", prof, "sdram-reinit", "-sdram",
                        needs=("ds_sdram_16mx32",),
                        what="as sdram, then the app initialises the SDRAM again "
                             "and checks again"))
        # rows packed as raw deflate: the stub needs dec_deflate_tab, which a
        # linked stub gets because the rows use method 3 (not a --stub-add)
        out.append(Case(f"deflate-{prof}", prof, "deflate", "-deflate",
                        needs=(DEFLATE,),
                        what="rows as raw deflate: mixed, odd, stored blocks, "
                             "over 32 KiB, D2"))
        out.append(Case(f"deflate-bit-{prof}", prof, "deflate", "-deflate-bit",
                        needs=(DEFLATE_BIT,),
                        what="as deflate, with the bit-at-a-time decoder "
                             "(--stub-add dec_deflate)"))
        # a launcher that left the caches on (ds_sim_launcher_caches)
        for layout in ("ram", "mixed"):
            out.append(Case(f"simlc-{layout}-{prof}", prof, layout, "-simlc", SIMLC,
                            what="the launcher left the caches on"))
        if prof == "no-bl":
            # negative control: no cache maintenance. ram loads code the app
            # runs, so the stale D-cache breaks it; mixed runs in place or from
            # ITCM, which the L1 caches do not cover, and passes.
            flags = ("--unsafe-no-cache-maintenance",)
            out.append(Case(f"nomaint-ram-{prof}", prof, "ram", "-simlc-nomaint",
                            NOMAINT, NOMAINT_REMOVE, flags, "no_pass",
                            "no cache maintenance, the launcher left the caches on"))
            out.append(Case(f"nomaint-mixed-{prof}", prof, "mixed", "-simlc-nomaint",
                            NOMAINT, NOMAINT_REMOVE, flags, "pass",
                            "no cache maintenance, but nothing here needs it"))
        out.append(Case(f"badcrc-{prof}", prof, "ram", expect="table_crc"))
    return out


def select_cases(cases, patterns):
    """Cases matching any name or glob, in run order. Every pattern must match."""
    if not patterns:
        return list(cases)
    for p in patterns:
        if not any(fnmatch.fnmatchcase(c.name, p) for c in cases):
            raise RunnerError(f"no case matches {p!r} (see --list)")
    return [c for c in cases if any(fnmatch.fnmatchcase(c.name, p) for p in patterns)]


# ---------------------------------------------------------------------------
# Flash image: Intel HEX from the packed ELF's PT_LOAD bytes

def _ihex_record(offset, rtype, data):
    b = bytes([len(data), (offset >> 8) & 0xFF, offset & 0xFF, rtype]) + data
    return ":" + (b + bytes([(-sum(b)) & 0xFF])).hex().upper()


def ihex(segments, width=16):
    """Intel HEX text for [(address, bytes)]: type 04 (extended linear
    address) records as needed, data records that never cross 64 KiB, EOF."""
    lines, upper = [], None
    for addr, data in sorted(segments):
        pos = 0
        while pos < len(data):
            a = addr + pos
            if a >> 16 != upper:
                upper = a >> 16
                lines.append(_ihex_record(0, 4, struct.pack(">H", upper)))
            n = min(width, len(data) - pos, 0x10000 - (a & 0xFFFF))
            lines.append(_ihex_record(a & 0xFFFF, 0, data[pos:pos + n]))
            pos += n
    lines.append(_ihex_record(0, 1, b""))
    return "\r\n".join(lines) + "\r\n"   # CRLF, as objcopy writes it


def image_segments(packed, region):
    """[(paddr, bytes)] of the packed ELF's PT_LOADs; all must lie in region."""
    elf = dp.read_elf(packed)
    segs = [(s.paddr, elf.data[s.offset:s.offset + s.filesz])
            for s in elf.segments if s.type == dp.PT_LOAD and s.filesz]
    if not segs:
        raise RunnerError(f"{packed}: no PT_LOAD bytes")
    lo, hi = region
    for pa, data in segs:
        if pa < lo or pa + len(data) > hi:
            raise RunnerError(f"{packed}: PT_LOAD {pa:#010x}..{pa + len(data):#010x} "
                              f"is outside the profile region {lo:#010x}..{hi:#010x}")
    return segs


def write_hex(packed, hexpath, region):
    text = ihex(image_segments(packed, region))
    Path(hexpath).parent.mkdir(parents=True, exist_ok=True)
    with open(hexpath, "w", encoding="ascii", newline="") as f:
        f.write(text)


# ---------------------------------------------------------------------------
# Failure-path image: corrupt the SLI header's table_crc

def file_offset(elf, addr, n):
    for s in elf.segments:
        if s.type == dp.PT_LOAD and s.paddr <= addr and addr + n <= s.paddr + s.filesz:
            return s.offset + addr - s.paddr
    raise RunnerError(f"{elf.path}: {addr:#010x} is not in any PT_LOAD")


def corrupt_table_crc(packed):
    """Invert the header's table_crc in place (located as `daisypack info`
    does). Returns (address, file offset, old value, new value)."""
    elf = dp.read_elf(packed)
    pi = dp.inspect_packed(elf)
    if pi is None:
        raise RunnerError(f"{packed}: not a packed image")
    addr = pi.hdr_addr + 32          # table_crc: the header's last word
    off = file_offset(elf, addr, 4)
    data = bytearray(elf.data)
    old, = struct.unpack_from("<I", data, off)
    if old != pi.hdr["table_crc"]:
        raise RunnerError(f"{packed}: table_crc not where expected")
    new = old ^ 0xFFFFFFFF
    struct.pack_into("<I", data, off, new)
    Path(packed).write_bytes(bytes(data))
    return addr, off, old, new


# ---------------------------------------------------------------------------
# Poison: the RAM the stub must load, overwritten before the reset

def ram_rows(packed):
    """[(address, size)] of the RAM rows of a packed image, as `daisypack
    info` reads them: every row but the in-place (XIP) ones, which the stub
    only verifies."""
    pi = dp.inspect_packed(dp.read_elf(packed))
    if pi is None:
        raise RunnerError(f"{packed}: not a packed image")
    return [(r.lma, r.size) for r in pi.rows
            if r.method != dp.METHOD_IN_PLACE and r.size]


def poison_addrs(rows):
    """Sorted, distinct word addresses to overwrite with POISON: for each
    row the aligned word holding its first byte, the one holding its last
    byte (so an odd start or end is covered, and the bytes around it are
    poisoned too), and the one holding byte start + k * POISON_STRIDE for
    every k that stays inside the row. The app compares each row with its
    expected bytes, and stale RAM from an earlier identical run would pass;
    with this spacing a stub that skips any stretch of POISON_STRIDE bytes or
    more hits a poisoned word, and fails. Rows in the SDRAM are left out: the
    FMC is off before the reset."""
    out = set()
    for addr, size in rows:
        if SDRAM[0] <= addr < SDRAM[1]:
            continue
        out.add(addr & ~3)
        out.add((addr + size - 1) & ~3)
        out.update((addr + k) & ~3 for k in range(POISON_STRIDE, size, POISON_STRIDE))
    return sorted(out)


def _within(a, rng):
    return rng[0] <= a < rng[1]


def alloc_ranges(elf):
    """[(start, end)] of every SHF_ALLOC section with a size in the app's
    ELF: what its startup code may legitimately write."""
    return [(s.addr, s.addr + s.size) for s in dp.read_elf(elf).sections
            if s.flags & dp.SHF_ALLOC and s.size]


def guard_bytes(rows, alloc=()):
    """Sorted [(byte address, row address, row size)]: the GUARD_LEN bytes
    before and after each row (SDRAM rows excepted), a stub writing past
    either end of the row would overwrite. Left out are the bytes that are
    owned: in any row, in `alloc` (the app's sections), in the top half of
    DTCM, or outside the known RAM."""
    owned = [(a, a + n) for a, n in rows] + list(alloc) + [DTCM_TOP]
    out = {}
    for addr, size in rows:
        if not size or _within(addr, SDRAM):
            continue
        for lo in (addr - GUARD_LEN, addr + size):
            for b in range(lo, lo + GUARD_LEN):
                if (any(_within(b, r) for r in RAM_RANGES)
                        and not any(_within(b, o) for o in owned)):
                    out.setdefault(b, (addr, size))
    return sorted((b, *row) for b, row in out.items())


def poison_plan(rows, alloc=()):
    """(word addresses to poison, guard bytes): the rows' words, and the
    words holding the guard bytes."""
    guards = guard_bytes(rows, alloc)
    return sorted(set(poison_addrs(rows)) | {b & ~3 for b, _, _ in guards}), guards


def guard_words(guards):
    return sorted({b & ~3 for b, _, _ in guards})


def check_guards(guards, words):
    """Reasons, one per guard byte that no longer holds its POISON byte;
    `words` is {word address: value} as read back."""
    why = []
    for b, addr, size in guards:
        got = (words[b & ~3] >> (8 * (b & 3))) & 0xFF
        if got != (POISON >> (8 * (b & 3))) & 0xFF:
            side = "before its start" if b < addr else "past its end"
            why.append(f"row {_h(addr)}+{size}: byte {_h(b)} {side} "
                       f"overwritten (0x{got:02X})")
    return why


# ---------------------------------------------------------------------------
# STM32_Programmer_CLI output

_R32_LINE = re.compile(r"^\s*0x([0-9A-Fa-f]{1,8})\s*:\s*(.*)$")


def parse_r32(text):
    """{address: word} from every `0xADDR : WORD WORD ...` line of -r32
    output (several reads may share one output)."""
    words = {}
    for line in text.splitlines():
        m = _R32_LINE.match(line)
        if not m:
            continue
        a = int(m.group(1), 16)
        for tok in m.group(2).split():
            if not re.fullmatch(r"(0x)?[0-9A-Fa-f]{8}", tok):
                break
            words[a] = int(tok[-8:], 16)
            a += 4
    return words


def _cmdline(argv):
    return subprocess.list2cmdline([str(a) for a in argv])


def _h(v):
    return f"0x{v:08X}"


@dataclass
class Diag:
    status: int
    data: int
    version: int
    fail: int
    cycles: int
    app: int
    words: dict = field(default_factory=dict)   # the guard words read back
    irq: int = None    # DIAG_APP_IRQ; None: not read

    def irq_state(self):
        """Text for DIAG_APP_IRQ: the word, and what its bits say."""
        if self.irq is None:
            return None
        if self.irq & 0xFF000000 != IRQ_BASE:
            return f"{_h(self.irq)} (not written)"
        bits = [n for b, n in IRQ_BITS if self.irq & b]
        return f"{_h(self.irq)} ({', '.join(bits) or 'nothing live'})"

    def lines(self):
        out = [f"app {_h(self.app)}  fail {_h(self.fail)}  boot_info status "
               f"{_h(self.status)} version {self.version}"]
        if self.irq is not None:
            out.append(f"irq {self.irq_state()}")
        if self.cycles:
            out.append(f"cycles {self.cycles:,} ({self.cycles * 1000.0 / CORE_HZ:.3f} ms "
                       f"at {CORE_HZ // 1_000_000} MHz)")
        return out


class Runner:
    """Runs (or, in a dry run, only prints) every external command."""

    def __init__(self, dry=False, verbose=False, reset="hard", settle=None):
        self.dry = dry
        self.verbose = verbose
        self.reset = reset
        self.settle = settle
        self.cli = os.environ.get("CUBEPROG_CLI", CUBE_DEFAULT)
        self.loader = str(Path(self.cli).parent / "ExternalLoader" / QSPI_LOADER)
        self.flash_state = None      # what internal flash holds: None, "bootloader", "image"
        self.log = []                # every command, as printed

    # -- plumbing
    def say(self, text):
        print(text, flush=True)

    def note(self, text):
        """A step done in-process (shown in the dry-run list)."""
        self.log.append(f"# {text}")
        if self.dry or self.verbose:
            self.say(f"    # {text}")

    def run(self, argv, what, check=True, timeout=600):
        argv = [str(a) for a in argv]
        line = _cmdline(argv)
        self.log.append(line)
        if self.dry or self.verbose:
            self.say(f"    $ {line}")
        if self.dry:
            return 0, ""
        try:
            r = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True,
                               timeout=timeout)
        except FileNotFoundError:
            raise RunnerError(f"{what}: cannot run {argv[0]}")
        except subprocess.TimeoutExpired:
            raise RunnerError(f"{what}: timed out after {timeout} s")
        out = (r.stdout or "") + (r.stderr or "")
        if self.verbose:
            for ln in out.splitlines():
                self.say(f"      | {ln}")
        if check and r.returncode != 0:
            tail = "\n".join("      | " + ln for ln in out.strip().splitlines()[-12:])
            raise RunnerError(f"{what}: exit {r.returncode}\n{tail}")
        return r.returncode, out

    def cube(self, conn, args, what):
        if not self.dry and not Path(self.cli).is_file():
            raise RunnerError(f"STM32_Programmer_CLI not found at {self.cli} "
                              f"(set CUBEPROG_CLI)")
        rc, out = self.run([os.path.abspath(self.cli), *conn, *args], what)
        if not self.dry and re.search(r"^\s*Error\b", out, re.M):
            tail = "\n".join("      | " + ln for ln in out.strip().splitlines()[-12:])
            raise RunnerError(f"{what}: STM32_Programmer_CLI reported an error\n{tail}")
        return out

    def wait(self, seconds):
        self.log.append(f"# wait {seconds:g} s")
        if self.dry or self.verbose:
            self.say(f"    # wait {seconds:g} s")
        if not self.dry:
            time.sleep(seconds)

    # -- board steps
    def flash_internal(self, hexpath, what):
        self.flash_state = None
        self.cube(CONN_UR, ["-w", hexpath, "-v"], what)

    def flash_qspi(self, hexpath, what):
        if not self.dry and not Path(self.loader).is_file():
            raise RunnerError(f"QSPI external loader not found: {self.loader}")
        self.cube(CONN_UR, ["-el", os.path.abspath(self.loader), "-w", hexpath, "-v"],
                  what)

    def read_regs(self, addrs, what):
        args = []
        for a in addrs:
            args += ["-r32", _h(a), "4"]
        return parse_r32(self.cube(CONN_HOT, args, what))

    def _rmw(self, words, addr, bit, name):
        """-w32 args setting `bit` (a mask) in a register read just before."""
        v = words.get(addr)
        if v is None:
            if not self.dry:
                raise RunnerError(f"could not read {name} at {_h(addr)}")
            return ["-w32", _h(addr), f"<{name}|{_h(bit)}>"]
        return ["-w32", _h(addr), _h(v | bit)]

    def prepare(self, prof, hexpath, bootloader):
        """Put the image (and for stock-bl, the bootloader) on the board."""
        if prof.target == "flash":
            self.flash_internal(hexpath, "write internal flash")
            self.flash_state = "image"
            return
        if self.flash_state != "bootloader":
            if bootloader is None:
                raise RunnerError("DAISYPACK_BOOTLOADER_HEX is not set")
            self.flash_internal(bootloader, "write stock bootloader")
            self.flash_state = "bootloader"
        self.flash_qspi(hexpath, "write QSPI")

    def arm_and_reset(self, prof, poison=()):
        """Poison the RAM rows (word addresses in `poison`), clear the diag
        words, arm boot_info as the profile says, then reset."""
        # None: the rows are not known (a dry run before the first pack)
        unknown = poison is None
        poison = [] if unknown else list(poison)
        d2 = unknown or any(D2_SRAM[0] <= a < D2_SRAM[1] for a in poison)
        # the debugger can write D2 SRAM only with its bank clocks on
        want = [RCC_AHB4ENR, PWR_CR1] + ([RCC_AHB2ENR] if d2 else [])
        regs = self.read_regs(want, "read RCC/PWR")
        args = []
        if d2:
            args += self._rmw(regs, RCC_AHB2ENR, RCC_AHB2ENR_D2SRAM_ALL, "RCC_AHB2ENR")
        args += (self._rmw(regs, RCC_AHB4ENR, RCC_AHB4ENR_BKPRAMEN, "RCC_AHB4ENR")
                 + self._rmw(regs, PWR_CR1, PWR_CR1_DBP, "PWR_CR1"))
        for a in poison:
            args += ["-w32", _h(a), _h(POISON)]
        # ITCM and AXI SRAM (ECC over 64-bit words) hold a 32-bit write in a
        # buffer until the next write to the same RAM, and a reset drops it
        # [measured]: the last word poisoned in each would stay unpoisoned.
        # Writing it again commits the first copy.
        for rng in (ITCM, AXI_SRAM):
            inside = [a for a in poison if _within(a, rng)]
            if inside:
                args += ["-w32", _h(inside[-1]), _h(POISON)]
        if unknown:
            args += ["-w32", "<each row's first, last and every 1 KiB word, and the guard words>", _h(POISON)]
        for a in (DIAG_FAIL, DIAG_CYCLES, DIAG_APP_RESULT, DIAG_APP_IRQ):
            args += ["-w32", _h(a), _h(0)]
        status, version = prof.arm_boot_info
        args += ["-w32", _h(BOOT_INFO_STATUS), _h(status)]
        if version is not None:
            args += ["-w32", _h(BOOT_INFO_VERSION), _h(version)]
        args += ["-hardRst"] if self.reset == "hard" else ["-rst"]
        self.cube(CONN_HOT, args, "poison rows, clear diag words and reset")

    def read_diag(self, gwords=()):
        """The diag words, and the guard words `gwords` (None: not known yet,
        a dry run before the first pack)."""
        unknown = gwords is None
        gwords = [] if unknown else list(gwords)
        d2 = unknown or any(_within(a, D2_SRAM) for a in gwords)
        regs = self.read_regs([RCC_AHB4ENR] + ([RCC_AHB2ENR] if d2 else []), "read RCC")
        args = self._rmw(regs, RCC_AHB2ENR, RCC_AHB2ENR_D2SRAM_ALL, "RCC_AHB2ENR") if d2 else []
        args += self._rmw(regs, RCC_AHB4ENR, RCC_AHB4ENR_BKPRAMEN, "RCC_AHB4ENR")
        args += ["-r32", _h(BKPSRAM), "0xC", "-r32", _h(DIAG_FAIL), "0x10"]
        for a in gwords:
            args += ["-r32", _h(a), "4"]
        if unknown:
            args += ["-r32", "<each guard word>", "4"]
        out = self.cube(CONN_HOT, args, "read diag and guard words")
        if self.dry:
            return None
        w = parse_r32(out)
        need = (BOOT_INFO_STATUS, BOOT_INFO_DATA, BOOT_INFO_VERSION, DIAG_FAIL,
                DIAG_CYCLES, DIAG_APP_RESULT)
        missing = [a for a in need + tuple(gwords) if a not in w]
        if missing:
            raise RunnerError("could not parse the -r32 output for "
                              + ", ".join(_h(a) for a in missing))
        if DIAG_APP_IRQ not in w:
            raise RunnerError(f"could not parse the -r32 output for "
                              f"{_h(DIAG_APP_IRQ)}")
        return Diag(*(w[a] for a in need), words={a: w[a] for a in gwords},
                    irq=w[DIAG_APP_IRQ])

    def run_and_read(self, prof, poison=(), guards=()):
        """Reset, wait, read. With no --settle, while neither the app nor the
        stub has written a verdict yet, read again each second up to
        EXTRA_WAIT more: the regions app's checks, run in place from QSPI,
        take a little longer than the stock-bl wait [measured]."""
        self.arm_and_reset(prof, poison)
        gw = None if guards is None else guard_words(guards)
        waited = self.settle if self.settle is not None else prof.wait
        self.wait(waited)
        d = self.read_diag(gw)
        while (d is not None and self.settle is None and not d.app and not d.fail
               and waited < prof.wait + EXTRA_WAIT):
            self.wait(1.0)
            waited += 1.0
            d = self.read_diag(gw)
        if d is not None and waited > prof.wait and (d.app or d.fail):
            self.say(f"    note: verdict written only after {waited:g} s")
        return d


# ---------------------------------------------------------------------------
# Cases

@dataclass
class Result:
    case: Case
    status: str                 # PASS FAIL SKIP DRY PACKED
    lines: list = field(default_factory=list)


def verdict(case, d):
    """(passed, reasons). A missing cycle count is only noted. A reason on a
    passing "no_pass" case is also only a note."""
    why = []
    if case.expect == "pass":
        if d.app != APP_PASS:
            why.append("app result " + (
                "not written" if d.app == 0 else
                f"check {d.app & 0xFFFFF} failed" if d.app & 0xFFF00000 == APP_FAIL_BASE
                else _h(d.app)))
        if d.fail:
            why.append(f"stub failure {_h(d.fail)}")
        want = PROFILES[case.profile].expect_boot_info
        if want is not None and (d.status, d.version) != want:
            why.append(f"boot_info (status {_h(d.status)}, version {d.version}), "
                       f"expected (status {_h(want[0])}, version {want[1]}) "
                       f"written at the hand-off")
        if d.irq is not None and case.irq_check == "quiet" and d.irq != IRQ_BASE:
            why.append(f"irq = quiesce left the interrupt state {d.irq_state()}; "
                       f"expected {_h(IRQ_BASE)} (nothing live)")
        elif d.irq is not None and case.irq_check == "live" and not (
                d.irq & 0xFF000000 == IRQ_BASE and d.irq & 0xFF):
            why.append(f"control: the stock bootloader leaves SysTick and an "
                       f"IRQ line live, but irq is {d.irq_state()}; the irq "
                       f"check could not see it")
        ok = not why
        if case.timing and not d.cycles:
            why.append("note: the timing stub left no cycle count")
        return ok, why
    elif case.expect == "no_pass":
        # negative control: the stub, with no cache maintenance, must
        # let the app break. Anything but a pass is the expected result.
        if d.app == APP_PASS:
            why.append("the app PASSED; the control stub was meant to break it "
                       "(the control proves nothing)")
        else:
            why.append("as expected, app result " + (
                "not written" if d.app == 0 else
                f"check {d.app & 0xFFFFF} failed" if d.app & 0xFFF00000 == APP_FAIL_BASE
                else _h(d.app)))
        return d.app != APP_PASS, why
    else:
        if d.fail != FAIL_TABLE_CRC:
            why.append(f"DIAG_FAIL {_h(d.fail)}, expected {_h(FAIL_TABLE_CRC)}")
        if d.app:
            why.append(f"app ran (result {_h(d.app)}); expected it never to start")
    return not why, why


STUB_LIBRARY = "build/stubs/daisy-seed/daisy-seed.a"


def stub_args(case, linked):
    """The pack options for the case's stub: the prebuilt ld variant, or
    (--linked) a stub linked by daisypack from the component library: the
    profile's components, with the case's additions and removals (the same
    component set as the variant). `linked` is False, or the extra pack
    options as a list ([] for the default glue mode)."""
    if linked is False:
        return ["--stub", case.stub], case.stub
    extra = []
    if "--stub-all-decoders" in linked and not {DEFLATE, DEFLATE_BIT} & set(case.needs):
        # every decoder of the library would include dec_deflate_tab, which the
        # prebuilt variants of the other cases do not have (dec_deflate, the
        # alt_decoder, is never included unasked)
        extra += ["--stub-remove", DEFLATE]
    if DEFLATE_BIT in case.needs:
        extra += ["--stub-add", DEFLATE_BIT]
    for c in case.add:
        extra += ["--stub-add", c]
    for c in case.remove:
        extra += ["--stub-remove", c]
    return (["--stub-library", STUB_LIBRARY] + extra + list(case.flags)
            + list(linked)), STUB_LIBRARY


def pack_case(case, r, linked=False, via_unpack=False):
    """Pack (and for the failure path, corrupt); check with `info`; write hex.
    via_unpack: pack, `daisypack unpack`, pack the unpacked ELF again, and
    require the repack to be byte-identical to the first pack; the repack is
    what is checked and flashed."""
    sargs, sfile = stub_args(case, linked)
    if not r.dry:
        missing = [p for p in (sfile, case.app, case.config) if not (ROOT / p).is_file()]
        if missing:
            raise RunnerError("missing " + ", ".join(missing) + " (run with --build)")
        (ROOT / OUT_DIR).mkdir(parents=True, exist_ok=True)
    py = [sys.executable, str(DAISYPACK)]
    common = ["-c", case.config, "--profile-dir", PROFILE_DIR, *sargs]
    if via_unpack:
        first = f"{OUT_DIR}/{case.name}-first.elf"
        unpacked = f"{OUT_DIR}/{case.name}-unpacked.elf"
        r.run(py + ["pack", case.app, *common, "-o", first], "pack")
        r.run(py + ["unpack", first, "-o", unpacked], "unpack")
        r.run(py + ["pack", unpacked, *common, "-o", case.packed], "repack")
        r.note(f"require {case.packed} == {first}, byte for byte")
        if not r.dry and (ROOT / first).read_bytes() != (ROOT / case.packed).read_bytes():
            raise RunnerError(f"repack of the unpacked image differs from the "
                              f"first pack ({case.packed} vs {first})")
    else:
        r.run(py + ["pack", case.app, *common, "-o", case.packed], "pack")
    if case.expect == "table_crc":
        r.note(f"corrupt table_crc of {case.packed}")
        if not r.dry:
            addr, off, old, new = corrupt_table_crc(ROOT / case.packed)
            r.note(f"table_crc at {_h(addr)} (file offset {off:#x}): "
                   f"{_h(old)} -> {_h(new)}")
    rc, out = r.run(py + ["info", case.packed], "info", check=False)
    if not r.dry:
        if case.expect == "pass" and rc != 0:
            raise RunnerError(f"daisypack info failed on {case.packed}:\n{out}")
        if case.expect == "table_crc" and (rc != 1 or not re.search(
                r"^table_crc\s+MISMATCH", out, re.M)):
            raise RunnerError(f"daisypack info did not flag the table_crc:\n{out}")
    r.note(f"write {case.hexfile} from the PT_LOADs of {case.packed}")
    if not r.dry:
        write_hex(ROOT / case.packed, ROOT / case.hexfile, PROFILES[case.profile].region)


def run_case(case, r, bootloader, no_board, linked=False, via_unpack=False):
    prof = PROFILES[case.profile]
    if case.irq and linked is False:
        return Result(case, "SKIP", [f"irq = {case.irq} needs a linked stub "
                                     f"(the prebuilt variants have no "
                                     f"irq_quiesce); use --linked glue or table"])
    if (prof.target == "qspi" and bootloader is None and not no_board
            and r.flash_state != "bootloader"):
        return Result(case, "SKIP", ["DAISYPACK_BOOTLOADER_HEX is not set"])
    try:
        pack_case(case, r, linked, via_unpack)
        if no_board:
            return Result(case, "PACKED")
        r.prepare(prof, case.hexfile, bootloader)
        packed, app = ROOT / case.packed, ROOT / case.app
        if r.dry and not (packed.is_file() and app.is_file()):
            poison = guards = None       # the rows are not known yet
        else:
            poison, guards = poison_plan(ram_rows(packed),
                                         alloc_ranges(app) + list(prof.owned))
        d = r.run_and_read(prof, poison, guards)
    except (RunnerError, dp.DaisypackError) as e:
        return Result(case, "FAIL", str(e).splitlines())
    if d is None:
        return Result(case, "DRY")
    ok, why = verdict(case, d)
    bad = check_guards(guards, d.words)
    if bad and case.expect == "pass":
        ok = False
        why += bad
    else:
        why += ["note: " + b for b in bad]
    return Result(case, "PASS" if ok else "FAIL", d.lines() + why)


def build(r):
    docker = shutil.which("docker")
    if docker is None and not r.dry:
        raise RunnerError("docker not found on PATH")
    # the stubs: the archive and the shipped variants, and the experiment
    # variants (the prebuilt simlc and nomaint cases use their ELFs)
    for d, targets in (("src/stubs/daisy-seed", ["all", "experiments"]),
                       ("tests/apps/selftest", [])):
        r.run([docker or "docker", "run", "--rm", "-v", f"{ROOT}:/w", "-w", "/w",
               "ds3-arm", "make", "-C", d, *targets], f"build {d}")


BOOTLOADER_PLACEHOLDER = "<DAISYPACK_BOOTLOADER_HEX>"


def bootloader_hex(dry=False):
    """The stock bootloader's hex, absolute; a placeholder in a dry run."""
    p = os.environ.get("DAISYPACK_BOOTLOADER_HEX")
    if p:
        return os.path.abspath(p)
    return BOOTLOADER_PLACEHOLDER if dry else None


def main_cases(argv):
    ap = argparse.ArgumentParser(
        prog="run_target.py",
        description="Run the Daisy Seed stub cases on a board. "
                    "Also: run_target.py flash-packed --help")
    ap.add_argument("cases", nargs="*", metavar="CASE",
                    help="case names or globs (default: all)")
    ap.add_argument("--list", action="store_true", help="list the cases and exit")
    ap.add_argument("--build", action="store_true",
                    help="build the stubs and the self-test app first (docker)")
    ap.add_argument("--dry-run", action="store_true",
                    help="print every command and step; run nothing")
    ap.add_argument("--no-board", action="store_true",
                    help="pack, check and write the hex files; skip the board")
    ap.add_argument("--reset", choices=("hard", "soft"), default="hard",
                    help="reset with -hardRst (NRST, default) or -rst (SYSRESETREQ)")
    ap.add_argument("--settle", type=float, metavar="S",
                    help="seconds from reset to reading (default: per profile)")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="echo commands and their output")
    ap.add_argument("--linked", choices=("glue", "table", "prebuilt"),
                    default="glue",
                    help="the stub: linked by daisypack from the component "
                         "library (glue, the default: generated dispatch and "
                         "pruned decoders, as a plain pack; table: the "
                         "ld-equivalent table mode), or prebuilt: the "
                         "ld-built variant ELF")
    ap.add_argument("--via-unpack", action="store_true",
                    help="pack, `daisypack unpack`, and pack again; the repack "
                         "must equal the first pack byte for byte, and is "
                         "what is checked and flashed")
    a = ap.parse_args(argv)
    linked = {"prebuilt": False, "glue": [],
              "table": ["--stub-table", "--stub-all-decoders",
                        "--stub-ld-order"]}[a.linked]
    try:
        cases = select_cases(all_cases(), a.cases)
    except RunnerError as e:
        print(f"run_target: {e}", file=sys.stderr)
        return 2
    if a.list:
        for c in cases:
            print(f"{c.name:24} {c.describe()}")
        return 0
    r = Runner(dry=a.dry_run, verbose=a.verbose, reset=a.reset, settle=a.settle)
    bl = bootloader_hex(a.dry_run)
    if bl is None and any(c.profile == "stock-bl" for c in cases) and not a.no_board:
        print("note: DAISYPACK_BOOTLOADER_HEX is not set; stock-bl cases are skipped")
    elif bl and not a.dry_run and not a.no_board and not Path(bl).is_file():
        print(f"run_target: DAISYPACK_BOOTLOADER_HEX: {bl} not found", file=sys.stderr)
        return 2
    if a.build:
        print("build")
        try:
            build(r)
        except RunnerError as e:
            print(f"run_target: {e}", file=sys.stderr)
            return 1
    results = []
    for c in cases:
        print(f"{c.name}")
        res = run_case(c, r, bl, a.no_board, linked, a.via_unpack)
        results.append(res)
        print(f"  {res.status:6} {c.name}")
        for ln in res.lines:
            print(f"         {ln}")
    counts = {}
    for res in results:
        counts[res.status] = counts.get(res.status, 0) + 1
    print("summary: " + ", ".join(f"{n} {s.lower()}" for s, n in counts.items())
          + f" ({len(results)} case{'s' if len(results) != 1 else ''})")
    for res in results:
        if res.status == "FAIL":
            print(f"  FAIL {res.case.name}")
    return 1 if counts.get("FAIL") else 0


def main_flash_packed(argv):
    ap = argparse.ArgumentParser(
        prog="run_target.py flash-packed",
        description="Flash any packed image with the same board preparation "
                    "as the cases (stock-bl: bootloader from "
                    "DAISYPACK_BOOTLOADER_HEX if set, image to QSPI).")
    ap.add_argument("packed", metavar="PACKED.elf")
    ap.add_argument("--profile", required=True, choices=sorted(PROFILES))
    ap.add_argument("--read-diag", action="store_true",
                    help="poison the RAM rows, clear the diag words, reset, "
                         "wait and read them; also checks the guard bytes "
                         "around the rows (only the rows count as owned, as "
                         "there is no app ELF; a changed byte is a note, "
                         "never a failure)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--reset", choices=("hard", "soft"), default="hard")
    ap.add_argument("--settle", type=float, metavar="S")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    prof = PROFILES[a.profile]
    r = Runner(dry=a.dry_run, verbose=a.verbose, reset=a.reset, settle=a.settle)
    packed = Path(a.packed).resolve()
    hexpath = ROOT / OUT_DIR / (packed.stem + ".hex")
    bl = bootloader_hex()
    if prof.target == "qspi" and bl is None:
        print("note: DAISYPACK_BOOTLOADER_HEX is not set; assuming the stock "
              "bootloader is already in internal flash")
        r.flash_state = "bootloader"
    try:
        r.note(f"check {packed} as `daisypack info` does")
        r.note(f"write {hexpath} from its PT_LOADs")
        if not r.dry:
            pi = dp.inspect_packed(dp.read_elf(packed))
            if pi is None:
                raise RunnerError(f"{packed}: not a packed image")
            text, ok = dp.format_packed_info(pi)
            if not ok:
                raise RunnerError(f"{packed}: packed image checks failed:\n{text}")
            write_hex(packed, hexpath, prof.region)
        r.prepare(prof, hexpath, bl)
        if a.read_diag:
            # no app ELF here: only the rows are owned, and a changed guard
            # byte is a note, never a failure
            poison, guards = (None, None) if r.dry else poison_plan(
                ram_rows(packed), list(prof.owned))
            d = r.run_and_read(prof, poison, guards)
            for ln in (d.lines() + ["note: " + b for b in check_guards(guards, d.words)]
                       if d else []):
                print(f"  {ln}")
        else:
            r.cube(CONN_HOT, ["-hardRst"] if r.reset == "hard" else ["-rst"], "reset")
    except (RunnerError, dp.DaisypackError) as e:
        print(f"run_target: {e}", file=sys.stderr)
        return 1
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["flash-packed"]:
        return main_flash_packed(argv[1:])
    return main_cases(argv)


if __name__ == "__main__":
    sys.exit(main())
