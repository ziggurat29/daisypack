"""Helpers for running a built stub under the unicorn emulator.

Nothing here depends on the packer's own ELF reading: it has a tiny ELF32
reader of its own so the stub's symbols can be found independently.
"""

import faulthandler
import struct
import zlib

import pytest

from unicorn import (Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS,
                     UC_HOOK_CODE)
from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
                               UC_ARM_REG_R3, UC_ARM_REG_SP, UC_ARM_REG_LR,
                               UC_CPU_ARM_CORTEX_M7)

PAGE = 0x1000
FLASH_BASE = 0x90040000
FLASH_SIZE = 0x100000
RAM1 = (0x20000000, 0x20000)
RAM2 = (0x24000000, 0x80000)
SCS = 0xE000E000
VTOR = 0xE000ED08
STACK_TOP = 0x20020000
WORK = 0x2001F700
FILL = 0xA5               # RAM is pre-filled with this, to catch stray writes
INSN_CAP = 100_000_000


def read_elf_symbols(path):
    """Return {name: value} for the ELF32 file's symbol table."""
    d = open(path, "rb").read()
    shoff, = struct.unpack_from("<I", d, 0x20)
    shentsize, shnum = struct.unpack_from("<HH", d, 0x2E)
    secs = [struct.unpack_from("<IIIIIIIIII", d, shoff + i * shentsize)
            for i in range(shnum)]
    out = {}
    for s in secs:
        if s[1] == 2:  # SHT_SYMTAB
            strs = secs[s[6]]
            for k in range(s[5] // 16):
                nm, val, _sz, _info, _oth, _shn = struct.unpack_from(
                    "<IIIBBH", d, s[4] + 16 * k)
                end = d.index(b"\0", strs[4] + nm)
                out[d[strs[4] + nm:end].decode()] = val
    return out


def read_elf_load(path):
    """Return (vaddr, bytes) of the ELF's first PT_LOAD (filesz bytes)."""
    d = open(path, "rb").read()
    phoff, = struct.unpack_from("<I", d, 0x1C)
    phentsize, phnum = struct.unpack_from("<HH", d, 0x2A)
    for i in range(phnum):
        t, off, va, _pa, fsz, _msz, _fl, _al = struct.unpack_from(
            "<IIIIIIII", d, phoff + i * phentsize)
        if t == 1:
            return va, d[off:off + fsz]
    raise AssertionError("no PT_LOAD")


def crc32(data, crc=0):
    return zlib.crc32(data, crc) & 0xFFFFFFFF


class Emu:
    """A Cortex-M7 emulator with flash, two RAMs and the System Control Space."""

    _shared = None

    @classmethod
    def get(cls):
        """One emulator for the whole session, reset on each use: creating
        and dropping several unicorn instances crashed the interpreter on
        Windows (measured)."""
        if cls._shared is None:
            # unicorn's first mem_map makes faulthandler print a harmless
            # (handled) access-violation banner; keep it out of the output
            was = faulthandler.is_enabled()
            faulthandler.disable()
            try:
                cls._shared = cls()
            finally:
                if was:
                    faulthandler.enable()
        cls._shared.fill_ram()
        # host-side memory writes do not invalidate translated code
        cls._shared.uc.ctl_flush_tb()
        return cls._shared

    def __init__(self):
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        self.uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M7)
        self.uc.mem_map(FLASH_BASE, FLASH_SIZE)
        self.uc.mem_map(*RAM1)
        self.uc.mem_map(*RAM2)
        self.uc.mem_map(SCS, PAGE)
        self.fill_ram()

    def fill_ram(self):
        for base, size in (RAM1, RAM2):
            self.uc.mem_write(base, bytes([FILL]) * size)
        self.uc.mem_write(SCS, bytes(PAGE))
        self.uc.mem_write(FLASH_BASE, bytes(FLASH_SIZE))

    def run(self, start, stops, sp=None, regs=None):
        """Run from `start` (Thumb bit included) until PC reaches one of
        `stops` (a dict name -> even address). Returns (name or None, uc)."""
        uc = self.uc
        hit = []

        def cb(_uc, addr, _size, _user):
            hit.append(addr)
            _uc.emu_stop()

        hooks = [uc.hook_add(UC_HOOK_CODE, cb, begin=a, end=a)
                 for a in stops.values()]
        if sp is not None:
            uc.reg_write(UC_ARM_REG_SP, sp)
        for reg, val in (regs or {}).items():
            uc.reg_write(reg, val)
        try:
            uc.emu_start(start, 0xFFFFFFF0, count=INSN_CAP)
        finally:
            for h in hooks:
                uc.hook_del(h)
        if not hit:
            return None
        for name, a in stops.items():
            if a == hit[0]:
                return name
        raise AssertionError("stopped at an unknown address")

    def call(self, addr, args, sp=STACK_TOP):
        """Call a Thumb function (addr without the Thumb bit); returns r0."""
        sentinel = FLASH_BASE + FLASH_SIZE - 0x100
        regs = {UC_ARM_REG_LR: sentinel | 1}
        for reg, val in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
                             UC_ARM_REG_R3), args):
            regs[reg] = val
        got = self.run(addr | 1, {"ret": sentinel}, sp=sp, regs=regs)
        assert got == "ret", "function call did not return"
        return self.uc.reg_read(UC_ARM_REG_R0)


def require_stub(root):
    """Skip unless the template stub is built and unicorn is present."""
    elf = root / "build" / "stubs" / "template" / "template.elf"
    ref = root / "build" / "stubs" / "template" / "template-ref.elf"
    if not elf.exists() or not ref.exists():
        pytest.skip("template stub not built: run the docker build "
                    "(make -C src/stubs/template in the ds3-arm image)")
    return elf, ref
