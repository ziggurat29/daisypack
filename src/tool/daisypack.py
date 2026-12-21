#!/usr/bin/env python3
"""daisypack: post-link packager for self-loading firmware images.

Reads a normally linked ELF32 image, classifies each loadable section by its
load address (LMA) against a target profile's memory map, chooses a storage
method for the sections that load into RAM, lays out the output (entry vector,
app XIP content, stub, header, segment table, payloads) and checks it.

Commands:
  pack           the above (the default command: `daisypack.py app.elf` packs
                 to app.packed.elf, with the profile a *.dpb bundle beside this
                 script names). The stub is linked here from a component
                 library (.a), or a prebuilt stub ELF is given with --stub. An
                 image with nothing to load is written unchanged, with no stub;
                 an image that is already packed is refused.
  unpack         rebuild the input ELF from a packed image, exactly when the
                 image carries its .daisypack.src provenance record (a repack
                 then gives the same image), else best effort.
  info           describe a stub, a bundle, or check a packed image.
  check-library  statically check a stub component library (an .a, a bundle
                 directory or a bundle zip).
  bundle         make a platform bundle (a *.dpb: a zip of objects, profiles
                 and a manifest) from a component library and its profiles.

Stdlib only. For use, see user-guide.md, which ships with this script. The
design is docs/self-loading-image.md in the source repository (sections 3-5
for the format and layout, 13 for stub components and the linker, 13.7a for
provenance and unpack).
"""

import argparse
import io
import os
import re
import struct
import sys
import tomllib
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# Format constants (design section 5.3). Nothing is serialised yet.

FORMAT_VERSION = 1
MAGIC = b"SLI1"
# magic, version, header_size, app_vectors, app_reset, flags, seg_count,
# seg_size, image_size, image_crc, table_crc
HEADER_FMT = "<4sHHIIIHHIII"
HEADER_SIZE = 36
# lma, size, src, src_size, method, flags, reserved, crc
ROW_FMT = "<IIIIBBHI"
ROW_SIZE = 24
ROW_FLAG_VERIFY = 1

METHOD_IN_PLACE = 0
METHOD_ZERO = 4      # fill size bytes at lma with 0; no payload
assert struct.calcsize(HEADER_FMT) == HEADER_SIZE
assert struct.calcsize(ROW_FMT) == ROW_SIZE

DEFAULT_METHOD = "lz4"
PLACEHOLDER_STUB_SIZE = 1024

# Stub scratch estimate, used until the stub's .daisypack.info is read
# (step 4): a stack, plus the largest work area among the methods in use.
SCRATCH_STACK_ESTIMATE = 256
SCRATCH_WORK_ESTIMATE = {"stored": 0, "lz4": 0, "deflate": 2048, "zero": 0,
                         "xip": 0}
# NOBITS sections the app's own startup re-creates, so the stub's scratch
# may share them (it is finished before the app's startup runs).
SCRATCH_SHAREABLE = {".bss", "._user_heap_stack", ".heap", ".stack"}

# Stub self-description (.daisypack.info), design 5.2 / stub-authoring 5:
# magic, abi, size, methods (bit n = decodes method id n), stack, work[8]
# (decoder work-area bytes per method id), id (provenance, NUL padded).
STUB_ABI = 1
INFO_MAGIC = b"DPKI"
INFO_FMT = "<4sHHII8I32s"
INFO_SIZE = 80
assert struct.calcsize(INFO_FMT) == INFO_SIZE
# Scratch symbols: absolute in the stub (value 0); the packer points their
# R_ARM_ABS32 references at the placed scratch.
SCRATCH_SYMBOLS = ("daisypack_stack_top", "daisypack_work")

# ELF constants
SHT_NULL, SHT_PROGBITS, SHT_SYMTAB, SHT_NOBITS = 0, 1, 2, 8
SHT_RELA, SHT_REL = 4, 9
SHN_UNDEF, SHN_ABS = 0, 0xFFF1
STT_SECTION = 3
SHF_WRITE = 1
SHF_ALLOC = 2
SHF_TLS = 0x400
PT_LOAD = 1
SHT_ARM_ATTRIBUTES = 0x70000003

# The interface this tool offers to platform bundles (design 13.8): a
# bundle's manifest names the one it needs, and a newer one is refused.
TOOL_INTERFACE = 1
BUNDLE_FORMAT = 1

# ARM relocation types (AAELF32). ABS32 is the only one the packer rewrites.
R_ARM_NONE, R_ARM_ABS32, R_ARM_V4BX = 0, 2, 40
# Place-relative within the stub: already correct after a rebase, provided
# the target is inside the stub too.
R_ARM_PCREL = {
    3: "R_ARM_REL32", 10: "R_ARM_THM_CALL", 11: "R_ARM_THM_PC8",
    30: "R_ARM_THM_JUMP24", 42: "R_ARM_PREL31", 49: "R_ARM_THM_MOVW_PREL_NC",
    50: "R_ARM_THM_MOVT_PREL", 51: "R_ARM_THM_JUMP19", 102: "R_ARM_THM_JUMP11",
    103: "R_ARM_THM_JUMP8", 104: "R_ARM_THM_ALU_PREL_11_0",
    105: "R_ARM_THM_PC12",
}
# Absolute, and not rebased by read_stub's path (only the stub linker's own
# output, which records the whole value, may carry them).
R_ARM_THM_MOVW_ABS_NC, R_ARM_THM_MOVT_ABS = 47, 48
R_ARM_OTHER = {5: "R_ARM_ABS16", 6: "R_ARM_ABS12", 8: "R_ARM_ABS8",
               38: "R_ARM_TARGET1", 47: "R_ARM_THM_MOVW_ABS_NC",
               48: "R_ARM_THM_MOVT_ABS"}


class DaisypackError(Exception):
    """Any user-facing failure (bad input, bad config, failed check)."""


# ---------------------------------------------------------------------------
# Compressors: name -> (method id, function(bytes) -> bytes)

def _compress_stored(data):
    return bytes(data)


def _compress_deflate(data):
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    return c.compress(data) + c.flush()


# LZ4 block format rules (no frame, no size prefix):
#   sequence = token, [literal-length extension], literals, offset, [match ext]
#   token: high nibble = literal length, low nibble = match length - 4;
#     a nibble of 15 is extended by bytes of 255 plus a final byte < 255
#   offset: u16 little-endian, 1..65535 (may overlap the output: offset < len)
#   minimum match length 4
#   the last sequence is literals only (no offset)
#   the last 5 bytes of the block are always literals (LASTLITERALS)
#   a match must not start within the last 12 bytes (MFLIMIT)
# Match finder: exact 4-byte keys, hash chains over the 64 KiB window, depth
# LZ4_CHAIN_DEPTH, and lazy matching.  Deterministic, no external packages.

LZ4_WINDOW = 65535
LZ4_MIN_MATCH = 4
LZ4_MFLIMIT = 12
LZ4_LASTLITERALS = 5
LZ4_CHAIN_DEPTH = 256


def _lz4_len(out, n):
    """Append the 255-run extension for a length field whose nibble was 15."""
    n -= 15
    while n >= 255:
        out.append(255)
        n -= 255
    out.append(n)


def _lz4_emit(out, lits, mlen, offset):
    """Append one sequence; mlen == 0 means the final literals-only one."""
    ll = len(lits)
    token = (15 if ll >= 15 else ll) << 4
    if mlen:
        ml = mlen - LZ4_MIN_MATCH
        token |= 15 if ml >= 15 else ml
    out.append(token)
    if ll >= 15:
        _lz4_len(out, ll)
    out += lits
    if mlen:
        out += struct.pack("<H", offset)
        if mlen - LZ4_MIN_MATCH >= 15:
            _lz4_len(out, mlen - LZ4_MIN_MATCH)


def _compress_lz4(data):
    src = bytes(data)
    n = len(src)
    out = bytearray()
    last_start = n - LZ4_MFLIMIT      # last position a match may start at
    if last_start < 0:
        _lz4_emit(out, src, 0, 0)
        return bytes(out)
    head = {}                         # 4-byte key -> most recent position
    prev = [0] * n                    # position -> previous with same key
    state = [0]                       # next position to insert

    def find(i):
        """Best (length, offset) at i; length 0 if none.  Inserts up to i-1."""
        for p in range(state[0], i):
            k = src[p:p + 4]
            prev[p] = head.get(k, -1)
            head[k] = p
        state[0] = max(state[0], i)
        maxlen = n - LZ4_LASTLITERALS - i
        best = 0
        boff = 0
        c = head.get(src[i:i + 4], -1)
        depth = LZ4_CHAIN_DEPTH
        while c >= 0 and i - c <= LZ4_WINDOW and depth:
            depth -= 1
            if best < 4 or src[c + best] == src[i + best]:
                l = 4
                step = 64
                while step:
                    while l + step <= maxlen and \
                            src[c + l:c + l + step] == src[i + l:i + l + step]:
                        l += step
                    step >>= 1
                if l > best:
                    best, boff = l, i - c
                    if l >= maxlen:
                        break
            c = prev[c]
        return best, boff

    i = anchor = 0
    cur = None
    while i <= last_start:
        m = cur if cur else find(i)
        cur = None
        if m[0] >= LZ4_MIN_MATCH:
            if i + 1 <= last_start:   # lazy: is the next position better?
                m2 = find(i + 1)
                if m2[0] > m[0]:
                    i += 1
                    cur = m2
                    continue
            _lz4_emit(out, src[anchor:i], m[0], m[1])
            i += m[0]
            anchor = i
        else:
            i += 1
    _lz4_emit(out, src[anchor:], 0, 0)
    return bytes(out)


COMPRESSORS = {
    "stored": (1, _compress_stored),
    "lz4": (2, _compress_lz4),
    "deflate": (3, _compress_deflate),
}
# Method name -> id, for every row method (incl. the payload-less ones).
_METHOD_IDS = {"xip": METHOD_IN_PLACE, "zero": METHOD_ZERO,
               **{k: v[0] for k, v in COMPRESSORS.items()}}


# ---------------------------------------------------------------------------
# Reference decompressors (host-side oracle for the stub): method id -> fn.
# Each takes (payload, size) and returns exactly `size` bytes or raises.

def _decompress_stored(payload, size):
    if len(payload) != size:
        raise DaisypackError(f"stored: payload {len(payload)} B, expected {size}")
    return bytes(payload)


def _decompress_zero(payload, size):
    if payload:
        raise DaisypackError("zero-fill: unexpected payload")
    return bytes(size)


def _decompress_deflate(payload, size):
    d = zlib.decompressobj(-15)
    try:
        out = d.decompress(payload, size + 1)
    except zlib.error as e:
        raise DaisypackError(f"deflate: {e}") from None
    if len(out) != size or not d.eof or d.unused_data:
        raise DaisypackError(f"deflate: bad stream or size (got {len(out)}, expected {size})")
    return out


def _decompress_lz4(payload, size):
    src = bytes(payload)
    n = len(src)
    out = bytearray()
    i = 0

    def ext(i):
        total = 0
        while True:
            if i >= n:
                raise DaisypackError("lz4: truncated length")
            b = src[i]
            i += 1
            total += b
            if b != 255:
                return total, i

    while True:
        if i >= n:
            raise DaisypackError("lz4: missing token")
        token = src[i]
        i += 1
        ll = token >> 4
        if ll == 15:
            e, i = ext(i)
            ll += e
        if i + ll > n:
            raise DaisypackError("lz4: literals overrun input")
        out += src[i:i + ll]
        i += ll
        if len(out) > size:
            raise DaisypackError("lz4: output exceeds expected size")
        if i == n:
            break                     # final literals-only sequence
        if i + 2 > n:
            raise DaisypackError("lz4: truncated offset")
        off = src[i] | src[i + 1] << 8
        i += 2
        ml = token & 15
        if ml == 15:
            e, i = ext(i)
            ml += e
        ml += LZ4_MIN_MATCH
        if off == 0 or off > len(out):
            raise DaisypackError(f"lz4: bad offset {off} at output {len(out)}")
        if len(out) + ml > size:
            raise DaisypackError("lz4: output exceeds expected size")
        s = len(out) - off
        if off >= ml:
            out += out[s:s + ml]
        else:                         # overlapping: repeat the off-byte period
            pat = bytes(out[s:])
            out += (pat * (ml // off + 1))[:ml]
    if len(out) != size:
        raise DaisypackError(f"lz4: decoded {len(out)} B, expected {size}")
    return bytes(out)


DECOMPRESSORS = {
    1: _decompress_stored,
    2: _decompress_lz4,
    3: _decompress_deflate,
    4: _decompress_zero,
}


def unpack_row(method_id, payload, size):
    """Reconstruct a row's `size` bytes from its payload (method ids 1-4)."""
    try:
        fn = DECOMPRESSORS[method_id]
    except KeyError:
        raise DaisypackError(f"unpack_row: no payload decoder for method {method_id}") from None
    return fn(payload, size)


# ---------------------------------------------------------------------------
# Small helpers

def align(x, a):
    return (x + a - 1) // a * a


def hexa(x):
    return "0x%08X" % x


def num(n):
    return f"{n:,}"


# ---------------------------------------------------------------------------
# ELF32 little-endian reader

@dataclass
class Section:
    index: int
    name: str
    type: int
    flags: int
    addr: int
    offset: int
    size: int
    link: int
    info: int
    entsize: int
    lma: int = None  # set by loadable_sections()
    addralign: int = 1


@dataclass
class Segment:
    type: int
    offset: int
    vaddr: int
    paddr: int
    filesz: int
    memsz: int
    flags: int


@dataclass
class Symbol:
    name: str
    value: int
    type: int    # STT_*
    shndx: int   # SHN_UNDEF (0), SHN_ABS (0xFFF1), or a section index
    bind: int = 0  # STB_*
    size: int = 0


@dataclass
class Elf:
    path: str
    data: bytes
    entry: int
    segments: list
    sections: list
    symbols: dict  # name -> value (defined symbols only)
    symtab: list = field(default_factory=list)  # Symbol, by index (relocs)
    etype: int = 0   # e_type: 1 for a relocatable object
    machine: int = 0

    def section_bytes(self, sec):
        return self.data[sec.offset:sec.offset + sec.size]


def _unpack(fmt, data, off, what):
    size = struct.calcsize(fmt)
    if off < 0 or off + size > len(data):
        raise DaisypackError(f"ELF truncated reading {what}")
    return struct.unpack_from(fmt, data, off)


def _cstr(data, off):
    end = data.find(b"\0", off)
    if off < 0 or end < 0:
        return ""
    return data[off:end].decode("utf-8", "replace")


def read_elf(path):
    path = str(path)
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        raise DaisypackError(f"cannot read {path}: {e.strerror or e}")
    return parse_elf(data, path)


def parse_elf(data, path):
    """An ELF32 little-endian file from its bytes; `path` names it in errors
    (a file, or an archive member)."""
    if len(data) < 16 or data[:4] != b"\x7fELF":
        raise DaisypackError(f"{path}: not an ELF file")
    if data[4] != 1:
        raise DaisypackError(f"{path}: ELF64 is not supported (need ELF32)")
    if data[5] != 1:
        raise DaisypackError(f"{path}: big-endian ELF is not supported")
    (e_type, e_machine, _ver, e_entry, e_phoff, e_shoff, _fl, _ehsize,
     e_phentsize, e_phnum, e_shentsize, e_shnum, e_shstrndx) = _unpack(
         "<HHIIIIIHHHHHH", data, 16, "ELF header")

    segments = []
    for i in range(e_phnum):
        t, off, va, pa, fsz, msz, fl, _al = _unpack(
            "<8I", data, e_phoff + i * e_phentsize, "program header")
        segments.append(Segment(t, off, va, pa, fsz, msz, fl))

    raw = []
    for i in range(e_shnum):
        raw.append(_unpack("<10I", data, e_shoff + i * e_shentsize,
                           "section header"))
    shstr_off = raw[e_shstrndx][4] if 0 <= e_shstrndx < len(raw) else 0
    sections = []
    for i, (nm, t, fl, ad, off, sz, lk, inf, al, es) in enumerate(raw):
        if t != SHT_NOBITS and t != SHT_NULL and off + sz > len(data):
            raise DaisypackError(f"{path}: section {i} extends past end of file")
        sections.append(Section(i, _cstr(data, shstr_off + nm), t, fl, ad,
                                off, sz, lk, inf, es, addralign=max(al, 1)))

    symbols = {}
    symtab = []
    for sec in sections:
        if sec.type != SHT_SYMTAB:
            continue
        strsec = sections[sec.link] if sec.link < len(sections) else None
        if strsec is None:
            continue
        for k in range(sec.size // 16):
            nm, val, sz, info, _oth, shndx = _unpack(
                "<IIIBBH", data, sec.offset + k * 16, "symbol")
            name = _cstr(data, strsec.offset + nm) if nm else ""
            symtab.append(Symbol(name, val, info & 0xF, shndx, info >> 4, sz))
            if shndx == 0 or nm == 0:
                continue
            symbols.setdefault(name, val)
        break  # one SHT_SYMTAB per file; relocations index into it
    return Elf(path, data, e_entry, segments, sections, symbols, symtab,
               e_type, e_machine)


def loadable_sections(elf):
    """Sections that carry bytes to be loaded (ALLOC, not NOBITS, size > 0),
    with .lma derived from the containing PT_LOAD."""
    out = []
    loads = [s for s in elf.segments if s.type == PT_LOAD]
    for sec in elf.sections:
        if not (sec.flags & SHF_ALLOC) or sec.type in (SHT_NOBITS, SHT_NULL):
            continue
        if sec.size == 0:
            continue
        for seg in loads:
            if (seg.offset <= sec.offset and
                    sec.offset + sec.size <= seg.offset + seg.filesz):
                sec.lma = seg.paddr + (sec.offset - seg.offset)
                break
        else:
            raise DaisypackError(
                f"section {sec.name} (VMA {hexa(sec.addr)}, {num(sec.size)} B) "
                f"is allocated but lies in no PT_LOAD segment")
        out.append(sec)
    return out


def nobits_sections(elf):
    """Allocated NOBITS sections of nonzero size (.bss and friends), excluding
    TLS templates (.tbss), which occupy no memory of their own."""
    return [s for s in elf.sections
            if s.type == SHT_NOBITS and s.flags & SHF_ALLOC and s.size
            and not s.flags & SHF_TLS]


# ---------------------------------------------------------------------------
# ARM build attributes (ARM ABI addenda, "Build attributes"): which core an
# object or an app was built for. The packer compares a stub library's with
# the app's (design 13.13); only three attributes are read.

TAG_CPU_ARCH, TAG_CPU_ARCH_PROFILE, TAG_FP_ARCH = 6, 7, 10
PROFILE_M = 0x4D
# Tag_CPU_arch values in scope (ARMv7-M and later), and how new each is: a
# library built for a higher rank does not run on a lower one.
ARCH_NAMES = {10: "v7-M", 13: "v7E-M", 17: "v8-M.mainline"}
ARCH_RANK = {10: 1, 13: 2, 17: 3}
ARCH_OUT_OF_SCOPE = {11: "v6-M", 12: "v6S-M", 16: "v8-M.baseline"}


def _uleb(b, pos, end, where):
    v = shift = 0
    while True:
        if pos >= end:
            raise DaisypackError(f"{where}: truncated attribute")
        c = b[pos]
        pos += 1
        v |= (c & 0x7F) << shift
        shift += 7
        if not c & 0x80:
            return v, pos


def _ntbs(b, pos, end, where):
    z = b.find(b"\0", pos, end)
    if z < 0:
        raise DaisypackError(f"{where}: unterminated attribute string")
    return b[pos:z].decode("utf-8", "replace"), z + 1


def arm_attributes(elf):
    """{tag: value} of the file-scope attributes of the "aeabi" vendor
    section in .ARM.attributes (value: an int, or a str for the NTBS tags),
    or None if the file has no such section."""
    sec = next((s for s in elf.sections if s.type == SHT_ARM_ATTRIBUTES), None)
    if sec is None:
        return None
    b = bytes(elf.section_bytes(sec))
    where = f"{elf.path}: .ARM.attributes"
    if not b or b[0] != 0x41:        # format version 'A'
        raise DaisypackError(f"{where}: unknown format version")
    out = {}
    pos = 1
    while pos < len(b):
        if pos + 5 > len(b):
            raise DaisypackError(f"{where}: truncated")
        n = struct.unpack_from("<I", b, pos)[0]
        end = pos + n
        if n < 5 or end > len(b):
            raise DaisypackError(f"{where}: bad subsection length")
        z = b.find(b"\0", pos + 4, end)
        if z < 0:
            raise DaisypackError(f"{where}: unterminated vendor name")
        vendor = b[pos + 4:z]
        p = z + 1
        while vendor == b"aeabi" and p < end:
            if p + 5 > end:
                raise DaisypackError(f"{where}: truncated")
            kind = b[p]
            m = struct.unpack_from("<I", b, p + 1)[0]
            sub_end = p + m
            if m < 5 or sub_end > end:
                raise DaisypackError(f"{where}: bad attributes length")
            if kind == 1:           # Tag_File; Section and Symbol are skipped
                q = p + 5
                while q < sub_end:
                    tag, q = _uleb(b, q, sub_end, where)
                    if tag == 32:       # Tag_compatibility: ULEB, then NTBS
                        val, q = _uleb(b, q, sub_end, where)
                        _s, q = _ntbs(b, q, sub_end, where)
                    elif tag in (4, 5) or (tag > 32 and tag & 1):
                        val, q = _ntbs(b, q, sub_end, where)
                    else:
                        val, q = _uleb(b, q, sub_end, where)
                    out[tag] = val
            p = sub_end
        pos = end
    return out


@dataclass(frozen=True)
class Cpu:
    arch: int        # Tag_CPU_arch
    fp: bool         # any floating point (Tag_FP_arch nonzero)

    @property
    def arch_name(self):
        return ARCH_NAMES.get(self.arch, f"arch {self.arch}")

    @property
    def text(self):
        """The manifest and record spelling: "v7E-M", or "v7E-M+fp"."""
        return self.arch_name + ("+fp" if self.fp else "")

    @property
    def shown(self):
        return self.arch_name + (" FP" if self.fp else "")


def _object_cpu(elf, who):
    """(Cpu or None, [problem]) of one object or app: None if it carries no
    CPU attributes."""
    attrs = arm_attributes(elf)
    if attrs is None or TAG_CPU_ARCH not in attrs:
        return None, []
    probs = []
    arch = attrs[TAG_CPU_ARCH]
    prof = attrs.get(TAG_CPU_ARCH_PROFILE, 0)
    if prof not in (0, PROFILE_M):
        probs.append(f"{who}: built for profile {chr(prof) if 32 < prof < 127 else prof}, "
                     f"not Cortex-M (M)")
    if arch not in ARCH_RANK:
        what = ARCH_OUT_OF_SCOPE.get(arch)
        probs.append(f"{who}: built for ARM architecture "
                     f"{what or f'(Tag_CPU_arch {arch})'}, which is out of scope "
                     f"(the tool supports ARMv7-M and later: v7-M, v7E-M)")
    return Cpu(arch, bool(attrs.get(TAG_FP_ARCH, 0))), probs


def library_cpu(items):
    """(Cpu or None, [problem]) of a library: the newest architecture among its
    objects, and FP if any uses it. `items` is [(member name, Elf)]."""
    best, fp, probs, any_attr = None, False, [], False
    for member, elf in items:
        try:
            c, p = _object_cpu(elf, member)
        except DaisypackError as e:
            probs.append(f"{member}: {e}")
            continue
        probs += p
        if c is None:
            continue
        any_attr = True
        fp = fp or c.fp
        if c.arch in ARCH_RANK and (best is None or
                                    ARCH_RANK[c.arch] > ARCH_RANK[best]):
            best = c.arch
    if not any_attr or best is None:
        return None, probs
    return Cpu(best, fp), probs


def cpu_check(lib, app):
    """Compare a library's CPU with the app ELF's. Returns the report line
    (a successful check, or why none was made); raises when the library would
    not run on the app's core."""
    lc = lib.cpu
    if lc is None:
        return "cpu      not checked: library has no ARM build attributes"
    try:
        ac, probs = _object_cpu(app, str(app.path))
    except DaisypackError as e:
        raise DaisypackError(f"cpu check: {e}") from None
    if ac is None:
        return "cpu      not checked: app has no ARM build attributes"
    if probs:
        raise DaisypackError("cpu check: " + probs[0])
    if ARCH_RANK[lc.arch] > ARCH_RANK[ac.arch]:
        raise DaisypackError(f"cpu check: the stub library {lib.name} is built "
                             f"for {lc.arch_name}, newer than the app's "
                             f"{ac.arch_name}")
    if lc.fp and not ac.fp:
        raise DaisypackError(f"cpu check: the stub library {lib.name} uses the "
                             f"FPU, but the app is built without floating "
                             f"point")
    return f"cpu      library {lc.shown}, app {ac.shown}: ok"


# ---------------------------------------------------------------------------
# Profile and app config

@dataclass
class Memory:
    name: str
    kind: str
    start: int
    size: int
    limit: int
    available: bool = True
    why: str = ""
    # stub components a row loading into this range needs (a linked stub
    # gets them only then: e.g. a RAM controller's or a bank clock's bring-up)
    requires: list = field(default_factory=list)


@dataclass
class Profile:
    name: str
    path: Path
    description: str
    stub: Path
    vectors: str
    memory: dict
    region_start: int
    region_limit: int
    sp_reject: list
    entry_accept: list
    scratch_memory: str = None   # RAM range whose top holds the stub's scratch
    stub_library: Path = None    # component library (.a) to link a stub from
    components: list = field(default_factory=list)  # the stub's components
    stub_params: dict = field(default_factory=dict)  # [stub.params]
    launcher_leaves: list = field(default_factory=list)  # [handoff]: state the
                                                         # launcher leaves set
    needs: list = field(default_factory=list)   # [handoff]: state the app needs
                                                # (an app's [stub] needs
                                                # replaces it, in load_config)
    irq: str = "restore"    # [handoff] irq: the interrupt policy (an app's
                            # [stub] irq replaces it); see IRQ_POLICIES
    origin: str = ""        # where the profile came from (a file, or a bundle
                            # and the member), for the report
    bundle: object = None   # the Bundle whose objects are stub_library, if
                            # the profile named its own bundle's library
    default_method: str = None    # [defaults] method (None: not set)
    default_verify: bool = None   # [defaults] verify (None: not set)


@dataclass
class Reserve:
    name: str
    start: int
    size: int

    @property
    def end(self):
        return self.start + self.size


@dataclass
class Config:
    path: Path
    profile: Profile  # effective: app narrowing already applied
    default_method: str
    default_verify: bool
    sections: dict    # section name -> {"method": .., "verify": ..} (subset)
    vectors: str      # app vectors symbol, or None
    reserves: list
    stub_add: list = field(default_factory=list)      # app [stub] add
    stub_remove: list = field(default_factory=list)   # app [stub] remove
    stub_params: dict = field(default_factory=dict)   # app [stub.params]
    method_source: str = "tool default"   # where default_method came from


def _read_toml(path):
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except OSError as e:
        raise DaisypackError(f"cannot read {path}: {e.strerror or e}")
    except tomllib.TOMLDecodeError as e:
        raise DaisypackError(f"{path}: TOML syntax error: {e}")


def _check_keys(table, allowed, where):
    if not isinstance(table, dict):
        raise DaisypackError(f"{where}: expected a table")
    for k in table:
        if k not in allowed:
            raise DaisypackError(f"{where}: unknown key '{k}'")


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _deep_merge(base, over):
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


# ---------------------------------------------------------------------------
# Bundles (design 13.8): a platform's component objects, profiles and a
# manifest, as a directory or the same layout in a zip.
#
#   manifest.toml
#   objects/NAME.o        the library's members, listed in the manifest
#   profiles/NAME.toml

MANIFEST = "manifest.toml"
BUNDLE_SUFFIX = ".dpb"      # a convention: the file is a zip all the same
_MANIFEST_REQUIRED = {"bundle_format", "tool_interface", "platform", "version",
                      "library", "cpu", "objects"}
# default_profile: the profile `pack` uses when no -c or --profile names one
_MANIFEST_KEYS = _MANIFEST_REQUIRED | {"default_profile"}


def _bundle_entry_ok(name, where):
    """A bundle's entry names are plain relative paths: the zip is read in
    memory and nothing is extracted, but a name that could escape a directory
    is refused all the same."""
    parts = name.split("/")
    if (name.startswith("/") or "\\" in name or ":" in name or
            any(p in ("", ".", "..") for p in parts)):
        raise DaisypackError(f"{where}: unsafe entry name {name!r}")


class Bundle:
    """A bundle read in full, on first use. `manifest` is the parsed
    manifest.toml; `members` is [(name, bytes)] of the objects in manifest
    order; `profiles` is {profile name: bytes}."""

    def __init__(self, source):
        self.source = Path(source)
        self._done = False

    def __str__(self):
        return str(self.source)

    def _files(self):
        src, where = self.source, str(self.source)
        files = {}
        if src.is_dir():
            try:
                for ent in sorted(src.iterdir()):
                    if ent.is_file():
                        files[ent.name] = ent.read_bytes()
                    elif ent.name in ("objects", "profiles"):
                        for f in sorted(ent.iterdir()):
                            if f.is_file():
                                files[f"{ent.name}/{f.name}"] = f.read_bytes()
                            else:
                                files[f"{ent.name}/{f.name}/"] = b""
                    else:
                        files[ent.name + "/"] = b""
            except OSError as e:
                raise DaisypackError(f"cannot read {where}: {e.strerror or e}")
            return files
        try:
            with zipfile.ZipFile(src) as z:
                for info in z.infolist():
                    n = info.filename
                    if n.endswith("/"):
                        _bundle_entry_ok(n[:-1], where)
                        continue                # a directory entry
                    _bundle_entry_ok(n, where)
                    if n in files:
                        raise DaisypackError(f"{where}: entry {n!r} twice")
                    files[n] = z.read(info)
        except OSError as e:
            raise DaisypackError(f"cannot read {where}: {e.strerror or e}")
        except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError,
                RuntimeError) as e:
            raise DaisypackError(f"{where}: bad zip file: {e}")
        return files

    def _load(self):
        if self._done:
            return
        where = str(self.source)
        files = self._files()
        if MANIFEST not in files:
            raise DaisypackError(f"{where}: not a bundle: no {MANIFEST}")
        try:
            m = tomllib.loads(files[MANIFEST].decode("utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
            raise DaisypackError(f"{where}: {MANIFEST}: {e}")
        mw = f"{where} {MANIFEST}"
        iface = m.get("tool_interface")
        if _is_int(iface) and iface > TOOL_INTERFACE:
            raise DaisypackError(
                f"{where}: the bundle needs tool interface {iface}, but this "
                f"tool provides interface {TOOL_INTERFACE}; use a newer "
                f"daisypack")
        if "module" in m:
            raise DaisypackError(f"platform modules are not supported by this "
                                 f"tool (manifest names module {m['module']!r})")
        _check_keys(m, _MANIFEST_KEYS, mw)
        for k in sorted(_MANIFEST_REQUIRED - set(m)):
            raise DaisypackError(f"{mw}: missing '{k}'")
        if m["bundle_format"] != BUNDLE_FORMAT or not _is_int(m["bundle_format"]):
            raise DaisypackError(f"{mw}: bundle_format {m['bundle_format']!r} "
                                 f"is not supported (this tool reads "
                                 f"{BUNDLE_FORMAT})")
        if not _is_int(iface) or iface < 1:
            raise DaisypackError(f"{mw}: tool_interface must be an integer >= 1")
        for k in ("platform", "version", "library", "cpu"):
            if not isinstance(m[k], str) or not m[k]:
                raise DaisypackError(f"{mw}: {k} must be a non-empty string")
        if "/" in m["library"] or "\\" in m["library"]:
            raise DaisypackError(f"{mw}: library must be a file name")
        objs = m["objects"]
        if not isinstance(objs, list) or not all(isinstance(o, str) for o in objs):
            raise DaisypackError(f"{mw}: objects must be a list of names")
        listed = set()
        for o in objs:
            if (not o.startswith("objects/") or "/" in o[8:] or len(o) <= 8 or
                    not o.endswith(".o")):
                raise DaisypackError(f"{mw}: bad object name {o!r} (want "
                                     f"objects/NAME.o)")
            if o in listed:
                raise DaisypackError(f"{mw}: object {o!r} is listed twice")
            listed.add(o)
            if o not in files:
                raise DaisypackError(f"{where}: {MANIFEST} lists {o}, which is "
                                     f"not in the bundle")
        profiles = {}
        for n in files:
            if n == MANIFEST:
                continue
            if n.startswith("objects/") and "/" not in n[8:] and n.endswith(".o"):
                if n not in listed:
                    raise DaisypackError(f"{where}: {n} is in the bundle but "
                                         f"{MANIFEST} does not list it")
            elif (n.startswith("profiles/") and "/" not in n[9:] and
                    n.endswith(".toml") and len(n) > 14):
                profiles[n[9:-5]] = files[n]
            else:
                raise DaisypackError(f"{where}: unexpected entry {n!r} (a bundle "
                                     f"holds {MANIFEST}, objects/*.o and "
                                     f"profiles/*.toml)")
        if "default_profile" in m:
            dp_name = m["default_profile"]
            if not isinstance(dp_name, str) or not dp_name:
                raise DaisypackError(f"{mw}: default_profile must be a "
                                     f"non-empty string")
            if dp_name not in profiles:
                raise DaisypackError(
                    f"{mw}: default_profile {dp_name!r} is not a profile in "
                    f"the bundle (it has: {', '.join(sorted(profiles))})")
        self._manifest = m
        self._members = [(o[8:], files[o]) for o in objs]
        self._profiles = profiles
        self._done = True

    @property
    def manifest(self):
        self._load()
        return self._manifest

    @property
    def default_profile(self):
        """The manifest's default_profile, or None (an older bundle)."""
        return self.manifest.get("default_profile")

    @property
    def members(self):
        self._load()
        return self._members

    @property
    def profiles(self):
        self._load()
        return self._profiles


def _is_bundle_path(p):
    p = Path(p)
    if p.is_dir():
        return True
    try:
        with open(p, "rb") as f:
            return f.read(2) == b"PK"
    except OSError:
        return False


def _bundles_in(d):
    """The bundles in a directory: each *.dpb, and each sub-directory that
    holds a manifest."""
    d = Path(d)
    if not d.is_dir():
        return []
    out = []
    for e in sorted(d.iterdir()):
        if (e.is_file() and e.suffix.lower() == BUNDLE_SUFFIX) or \
                (e.is_dir() and (e / MANIFEST).is_file()):
            out.append(Bundle(e))
    return out


def _tool_dir():
    """The directory daisypack.py is in (looked up on each call)."""
    return Path(__file__).resolve().parent


def sidecar_bundles():
    """The *.dpb files directly beside daisypack.py: a bundle dropped next to
    the tool is used without being named."""
    d = _tool_dir()
    if not d.is_dir():
        return []
    return [Bundle(e) for e in sorted(d.iterdir())
            if e.is_file() and e.suffix.lower() == BUNDLE_SUFFIX]


def _env_bundles():
    """The bundles $DAISYPACK_BUNDLES names (each a bundle, or a directory of
    them)."""
    out = []
    for d in os.environ.get("DAISYPACK_BUNDLES", "").split(os.pathsep):
        if not d:
            continue
        if Path(d).is_dir() and not (Path(d) / MANIFEST).is_file():
            out += _bundles_in(d)       # a directory of bundles
        elif Path(d).exists():
            out.append(Bundle(d))
    return out


def _explicit_bundles(bundles):
    out = []
    for b in bundles:
        if not _is_bundle_path(b):
            raise DaisypackError(f"--bundle {b}: not found (want a bundle "
                                 f"file or directory)")
        out.append(Bundle(b))
    return out


class SidecarSet:
    """Several sidecar bundles, searched as one place: a profile name may be
    in only one of them, since nothing says which the user meant."""

    def __init__(self, bundles):
        self.bundles = list(bundles)

    def __str__(self):
        return ", ".join(str(b) for b in self.bundles)

    def ambiguity(self, what):
        return DaisypackError(f"{what}: there are several sidecar bundles "
                              f"beside daisypack.py ({self}); pass --bundle "
                              f"to say which")


def default_profile_dirs(extra=(), bundles=()):
    """Where a profile is looked for, in order: --profile-dir directories,
    --bundle bundles, $DAISYPACK_PROFILES directories, $DAISYPACK_BUNDLES
    bundles (or directories of them), <tool dir>/profiles, and, when no
    --bundle is given and $DAISYPACK_BUNDLES is unset, the sidecar bundles
    (*.dpb beside daisypack.py). A list of directories (Path), Bundles and
    (for several sidecars) a SidecarSet."""
    locs = [Path(d) for d in extra]
    locs += _explicit_bundles(bundles)
    env = os.environ.get("DAISYPACK_PROFILES", "")
    locs += [Path(d) for d in env.split(os.pathsep) if d]
    envb = _env_bundles()
    locs += envb
    locs.append(_tool_dir() / "profiles")
    if not bundles and not _env_bundles_named():
        side = sidecar_bundles()
        if len(side) == 1:
            locs += side
        elif side:
            locs.append(SidecarSet(side))
    return locs


def _env_bundles_named():
    return any(os.environ.get("DAISYPACK_BUNDLES", "").split(os.pathsep))


def default_bundle(bundles=()):
    """The one bundle whose default_profile `pack` uses when nothing names a
    profile: the --bundle given (if one), else the one $DAISYPACK_BUNDLES
    names, else the sidecar. Zero or several is an error."""
    if bundles:
        found, how = _explicit_bundles(bundles), "--bundle"
    elif _env_bundles_named():
        found, how = _env_bundles(), "$DAISYPACK_BUNDLES"
    else:
        found, how = sidecar_bundles(), "sidecar"
    if len(found) == 1:
        return found[0]
    hint = ("name a profile with --profile NAME or -c APP.toml, or pass "
            "--bundle")
    if not found:
        if how == "sidecar":
            raise DaisypackError(
                f"no profile named: there is no bundle (*.dpb) beside "
                f"{_tool_dir() / 'daisypack.py'} and no --bundle was given; "
                f"{hint}")
        raise DaisypackError(f"no profile named: no bundle found ({how}); "
                             f"{hint}")
    where = {"--bundle": "--bundle names", "$DAISYPACK_BUNDLES": "$DAISYPACK_BUNDLES "
             "names", "sidecar": "there are"}[how]
    raise DaisypackError(
        f"no profile named, and {where} {len(found)} bundles "
        f"({', '.join(str(b) for b in found)}) so there is no one default; "
        f"pass --bundle with a single bundle, or --profile NAME or -c "
        f"APP.toml")


class _FileProfile:
    """A profile TOML in a directory."""

    def __init__(self, path):
        self.path = Path(path).resolve()
        self.stem = self.path.stem
        self.key = self.path
        self.label = str(self.path)
        self.home = self.path.parent       # `extends` looks here first
        self.bundle = None

    def read(self):
        return _read_toml(self.path)

    def sibling(self, rel):
        return str((self.path.parent / rel).resolve())


class _BundleProfile:
    """A profile TOML in a bundle."""

    def __init__(self, bundle, stem):
        self.bundle, self.stem = bundle, stem
        self.path = bundle.source / "profiles" / f"{stem}.toml"
        self.key = (str(bundle.source.resolve()), stem)
        self.label = f"{bundle.source} (profiles/{stem}.toml)"
        self.home = bundle

    def read(self):
        try:
            return tomllib.loads(self.bundle.profiles[self.stem].decode("utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
            raise DaisypackError(f"{self.label}: TOML syntax error: {e}")


@dataclass(frozen=True)
class BundleLibrary:
    """A profile's stub_library in a bundle: the bundle's own objects."""
    bundle: Bundle
    name: str


def _find_profile(name, dirs):
    """The first profile called `name` in `dirs` (directories and bundles):
    a _FileProfile or a _BundleProfile."""
    for d in dirs:
        if isinstance(d, Bundle):
            if name in d.profiles:
                return _BundleProfile(d, name)
            continue
        if isinstance(d, SidecarSet):
            have = [b for b in d.bundles if name in b.profiles]
            if len(have) > 1:
                raise d.ambiguity(f"profile '{name}' is in "
                                  f"{', '.join(str(b) for b in have)}")
            if have:
                return _BundleProfile(have[0], name)
            continue
        p = Path(d) / (name + ".toml")
        if p.is_file():
            return _FileProfile(p)
    searched = ", ".join(str(d) for d in dirs) or "(none)"
    raise DaisypackError(f"profile '{name}' not found; searched: {searched}")


_PROFILE_KEYS = {"description", "stub", "vectors", "extends", "memory",
                 "region", "host", "scratch", "stub_library", "components",
                 "handoff", "defaults"}
_DEFAULTS_KEYS = {"method", "verify"}       # a profile's or an app's [defaults]
_STUB_TABLE_KEYS = {"params"}                     # a profile's [stub] table
_APP_STUB_KEYS = {"add", "remove", "params", "needs", "irq"}   # an app's [stub]
_HANDOFF_KEYS = {"launcher_leaves", "needs", "irq"}   # a profile's [handoff]
_HANDOFF_TAG_KEYS = {"launcher_leaves", "needs"}      # ... the tag lists

# The interrupt hand-off policies (design 13.6). `restore` adds nothing: the
# app gets the launcher's PRIMASK and whatever interrupt sources were live.
# `quiesce` adds the component IRQ_QUIESCE_COMP, which stops them.
IRQ_POLICIES = ("restore", "quiesce")
IRQ_QUIESCE_COMP = "irq_quiesce"


def _irq_policy(v, where):
    if not isinstance(v, str) or v not in IRQ_POLICIES:
        raise DaisypackError(f"{where}: irq = {v!r} is not one of "
                             f"{', '.join(repr(p) for p in IRQ_POLICIES)}")
    return v


def _stub_params(t, where):
    out = {}
    if not isinstance(t, dict):
        raise DaisypackError(f"{where}: expected a table of NAME = value")
    for k, v in t.items():
        if not _is_int(v) or not 0 <= v <= 0xFFFFFFFF:
            raise DaisypackError(f"{where}: {k} = {v!r} is not a 32-bit "
                                 f"unsigned integer")
        out[k] = v
    return out


def _name_list(v, where):
    if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
        raise DaisypackError(f"{where}: expected a list of component names")
    return list(v)


STATE_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def _tag_list(v, where):
    """A list of hand-off state tags (design 13.6a), de-duplicated in order."""
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise DaisypackError(f"{where}: expected a list of state tags")
    for x in v:
        if not STATE_TAG_RE.match(x):
            raise DaisypackError(f"{where}: bad state tag {x!r} (lowercase "
                                 f"letters, digits and '-', not starting "
                                 f"with '-')")
    return list(dict.fromkeys(v))


_MEMORY_KEYS = {"kind", "start", "size", "limit", "available", "why",
                "requires"}


def _load_profile_dict(src, dirs, stack):
    """A profile's table, with `extends` merged in. `src` is a _FileProfile
    or _BundleProfile; relative paths in a file profile are made absolute. A
    bundle profile's stub_library becomes a BundleLibrary (its own bundle's
    objects), and it may not name a prebuilt stub."""
    if src.key in [s.key for s in stack]:
        chain = " -> ".join(p.stem for p in stack + [src])
        raise DaisypackError(f"profile extends cycle: {chain}")
    d = src.read()
    where = src.label
    _check_keys(d, _PROFILE_KEYS, where)
    for tbl, keys in (("region", {"start", "limit"}),
                      ("host", {"sp_reject", "entry_accept"}),
                      ("scratch", {"memory", "place"})):
        if tbl in d:
            _check_keys(d[tbl], keys, f"{where} [{tbl}]")
    for mname, m in d.get("memory", {}).items():
        _check_keys(m, _MEMORY_KEYS, f"{where} [memory.{mname}]")
        if "requires" in m:
            _name_list(m["requires"], f"{where} [memory.{mname}] requires")
    # `stub` is a prebuilt stub ELF (a string), or a table ([stub.params])
    # for a stub linked from `stub_library`
    if isinstance(d.get("stub"), str):
        if src.bundle is not None:
            raise DaisypackError(f"{where}: a profile in a bundle may not name "
                                 f"a prebuilt stub ('stub'); the bundle's "
                                 f"library is linked at pack time")
        d["stub"] = src.sibling(d["stub"])
    elif "stub" in d:
        _check_keys(d["stub"], _STUB_TABLE_KEYS, f"{where} [stub]")
        d["stub_params"] = _stub_params(d["stub"].get("params", {}),
                                        f"{where} [stub.params]")
        del d["stub"]
    if "stub_library" in d:
        if not isinstance(d["stub_library"], str):
            raise DaisypackError(f"{where}: stub_library must be a path")
        if src.bundle is not None:
            want = src.bundle.manifest["library"]
            if Path(d["stub_library"]).name != want:
                raise DaisypackError(
                    f"{where}: stub_library {d['stub_library']!r} is not the "
                    f"library this bundle replaces ({want!r})")
            d["stub_library"] = BundleLibrary(src.bundle, want)
        else:
            d["stub_library"] = src.sibling(d["stub_library"])
    if "components" in d:
        _name_list(d["components"], f"{where} components")
    if "defaults" in d:
        _check_defaults(d["defaults"], f"{where} [defaults]")
    if "handoff" in d:
        _check_keys(d["handoff"], _HANDOFF_KEYS, f"{where} [handoff]")
        for k in _HANDOFF_TAG_KEYS & set(d["handoff"]):
            d["handoff"][k] = _tag_list(d["handoff"][k], f"{where} [handoff] {k}")
        if "irq" in d["handoff"]:
            _irq_policy(d["handoff"]["irq"], f"{where} [handoff]")
    if "stub" in d and "stub_library" in d:
        raise DaisypackError(f"{where}: 'stub' (a prebuilt stub) and "
                             f"'stub_library' (a stub linked at pack time) are "
                             f"exclusive")
    parent_name = d.pop("extends", None)
    if parent_name is None:
        return d
    parent_src = _find_profile(parent_name, [src.home] + list(dirs))
    parent = _load_profile_dict(parent_src, dirs, stack + [src])
    # a child's prebuilt stub replaces an inherited library, and vice versa
    # (`components` and [stub.params] stay: they describe the composition,
    # which --stub-library links when the profile names a prebuilt stub)
    if "stub" in d:
        parent.pop("stub_library", None)
    if "stub_library" in d:
        parent.pop("stub", None)
    return _deep_merge(parent, d)


def _ranges(v, where):
    out = []
    if not isinstance(v, list):
        raise DaisypackError(f"{where}: expected a list of [lo, hi] pairs")
    for r in v:
        if (not isinstance(r, list) or len(r) != 2 or
                not all(_is_int(x) for x in r) or r[0] >= r[1]):
            raise DaisypackError(f"{where}: bad range {r!r} (want [lo, hi], lo < hi)")
        out.append((r[0], r[1]))
    return out


def _build_profile(d, name, path, origin=""):
    where = f"profile {name}"
    if "stub" not in d and "stub_library" not in d:
        raise DaisypackError(f"{where}: missing 'stub' (or 'stub_library')")
    for req in ("memory", "region"):
        if req not in d:
            raise DaisypackError(f"{where}: missing '{req}'")
    memory = {}
    for mname, m in d["memory"].items():
        mw = f"{where} [memory.{mname}]"
        if m.get("kind") not in ("ram", "nv"):
            raise DaisypackError(f"{mw}: kind must be \"ram\" or \"nv\"")
        if not _is_int(m.get("start")) or not _is_int(m.get("size")) or m["size"] <= 0:
            raise DaisypackError(f"{mw}: start and size must be integers (size > 0)")
        limit = m.get("limit", m["start"] + m["size"])
        if not _is_int(limit) or not (m["start"] < limit <= m["start"] + m["size"]):
            raise DaisypackError(f"{mw}: limit must be in (start, start+size]")
        if m.get("requires") and m["kind"] != "ram":
            raise DaisypackError(f"{mw}: requires applies only to RAM ranges "
                                 f"(rows load into RAM)")
        memory[mname] = Memory(mname, m["kind"], m["start"], m["size"], limit,
                               bool(m.get("available", True)), m.get("why", ""),
                               list(m.get("requires", [])))
    r = d["region"]
    if not (_is_int(r.get("start")) and _is_int(r.get("limit")) and
            r["start"] < r["limit"]):
        raise DaisypackError(f"{where} [region]: need integer start < limit")
    host = d.get("host", {})
    scratch_mem = None
    if "scratch" in d:
        sc = d["scratch"]
        scratch_mem = sc.get("memory")
        if scratch_mem not in memory or memory[scratch_mem].kind != "ram":
            raise DaisypackError(f"{where} [scratch]: memory must name a RAM range "
                                 f"of this profile")
        if sc.get("place", "top") != "top":
            raise DaisypackError(f"{where} [scratch]: place must be \"top\" "
                                 f"(the only placement so far)")
    lib = d.get("stub_library")
    bundle = None
    if isinstance(lib, BundleLibrary):
        bundle, lib = lib.bundle, lib.name
    return Profile(name, path, d.get("description", ""),
                   Path(d["stub"]) if "stub" in d else None,
                   d.get("vectors"), memory, r["start"], r["limit"],
                   _ranges(host.get("sp_reject", []), f"{where} host.sp_reject"),
                   _ranges(host.get("entry_accept", []), f"{where} host.entry_accept"),
                   scratch_mem, Path(lib) if lib else None,
                   list(d.get("components", [])), dict(d.get("stub_params", {})),
                   list(d.get("handoff", {}).get("launcher_leaves", [])),
                   list(d.get("handoff", {}).get("needs", [])),
                   d.get("handoff", {}).get("irq", "restore"),
                   origin, bundle, d.get("defaults", {}).get("method"),
                   d.get("defaults", {}).get("verify"))


_APP_KEYS = {"profile", "defaults", "sections", "app", "reserve", "region",
             "memory", "stub"}


def _check_method(m, where):
    if not isinstance(m, str) or m not in COMPRESSORS:
        raise DaisypackError(
            f"{where}: unknown method {m!r} (known: {', '.join(COMPRESSORS)})")


def _check_bool(v, where):
    if not isinstance(v, bool):
        raise DaisypackError(f"{where}: expected true or false")


def _check_defaults(t, where):
    """A [defaults] table (a profile's or an app's): method and verify."""
    _check_keys(t, _DEFAULTS_KEYS, where)
    if "method" in t:
        _check_method(t["method"], f"{where} method")
    if "verify" in t:
        _check_bool(t["verify"], f"{where} verify")


def _choose_profile(dflt, elf, profile_dirs, bundles, method, verify):
    """With nothing naming a profile: pick one from the bundle `dflt` by what
    fits `elf`. Fit is about addresses only (row planning succeeds for the
    profile), not size. Returns (profile name, reason)."""
    fits, why = [], {}
    for name in sorted(dflt.profiles):
        cfg = load_config(None, profile_dirs, bundles, method=method,
                          verify=verify, _pick=(dflt, name))
        try:
            _plan_rows(elf, cfg)
        except DaisypackError as e:
            why[name] = str(e)
        else:
            fits.append(name)
    named = dflt.default_profile
    if not fits:
        lines = "".join(f"\n  {n}: {w}" for n, w in why.items())
        raise DaisypackError(
            f"no profile in {dflt} fits {elf.path}:{lines}\n"
            f"name a profile with --profile NAME or -c APP.toml")
    if len(fits) == 1:
        only = ("the only profile in the bundle" if len(dflt.profiles) == 1
                else "the only profile that fits this ELF")
        return fits[0], only
    if named in fits:
        also = ", ".join(n for n in fits if n != named)
        return named, f"bundle default; also fits: {also}"
    if named is None:
        why_not = f"{dflt} names no default_profile"
    else:
        why_not = (f"the bundle's default profile {named} does not fit this "
                   f"ELF")
    raise DaisypackError(
        f"several profiles in {dflt} fit {elf.path} ({', '.join(fits)}) and "
        f"{why_not}; pass --profile NAME to choose")


def load_config(app_toml, profile_dirs=(), bundles=(), profile=None,
                method=None, verify=None, elf=None, _pick=None):
    """The effective configuration of a pack.

    `app_toml` is the app config, or None for none: then the app's settings
    are all empty and the profile is `profile` (a name, or a path ending in
    .toml), else the one the bundle in effect gives: with `elf`, the profile
    that fits it (the default_profile if several do), without, the bundle's
    default_profile. `method` and `verify` are the command line's (--method,
    --verify). `_pick` is (bundle, name), internal."""
    note = ""
    if app_toml is not None:
        app_toml = Path(app_toml)
        d = _read_toml(app_toml)
        where = str(app_toml)
        _check_keys(d, _APP_KEYS, where)
        if "profile" not in d:
            raise DaisypackError(f"{where}: missing 'profile'")
        if profile is not None:
            raise DaisypackError("--profile and an app config (-c) are "
                                 "exclusive: the config names the profile")
        pname, dflt = d["profile"], None
        base = app_toml.parent
    else:
        d, where, base = {}, "(no app config)", Path.cwd()
        pname, dflt = profile, None
        if _pick is not None:
            dflt, pname = _pick
        elif pname is None:
            dflt = default_bundle(bundles)
            if elf is not None:
                pname, note = _choose_profile(dflt, elf, profile_dirs, bundles,
                                              method, verify)
            else:
                pname = dflt.default_profile
            if pname is None:
                raise DaisypackError(f"{dflt} names no default_profile (an "
                                     f"older bundle); pass --profile NAME or "
                                     f"-c APP.toml")

    dirs = default_profile_dirs(profile_dirs, bundles)
    if pname.endswith(".toml"):
        ppath = (base / pname).resolve()
        if not ppath.is_file():
            raise DaisypackError(f"profile file {ppath} not found")
        psrc = _FileProfile(ppath)
    elif dflt is not None:
        # the default profile of a bundle: that bundle's own, whatever else
        # of the same name a search would find first
        psrc = _BundleProfile(dflt, pname)
    else:
        psrc = _find_profile(pname, dirs)
    prof = _build_profile(_load_profile_dict(psrc, dirs, []), psrc.stem,
                          psrc.path, psrc.label)
    if note:
        prof.origin += f" ({note})"

    defaults = d.get("defaults", {})
    _check_defaults(defaults, f"{where} [defaults]")
    # method: the app's [sections] entry (below), then --method, then the
    # app's [defaults], then the profile's [defaults], then the tool's
    if method is not None:
        _check_method(method, "--method")
        msrc = "--method"
    elif "method" in defaults:
        method, msrc = defaults["method"], "app config"
    elif prof.default_method is not None:
        method, msrc = prof.default_method, f"profile {prof.name}"
    else:
        method, msrc = DEFAULT_METHOD, "tool default"
    if verify:
        verify = True
    elif "verify" in defaults:
        verify = defaults["verify"]
    elif prof.default_verify is not None:
        verify = prof.default_verify
    else:
        verify = False

    sections = {}
    for sname, s in d.get("sections", {}).items():
        sw = f'{where} [sections."{sname}"]'
        _check_keys(s, {"method", "verify", "zero"}, sw)
        if "method" in s:
            _check_method(s["method"], sw + " method")
        if "verify" in s:
            _check_bool(s["verify"], sw + " verify")
        if "zero" in s:
            _check_bool(s["zero"], sw + " zero")
            if s["zero"] and "method" in s:
                raise DaisypackError(f"{sw}: 'zero' and 'method' are exclusive "
                                     f"(a zero-filled section has no payload)")
        sections[sname] = dict(s)

    _check_keys(d.get("app", {}), {"vectors"}, f"{where} [app]")
    vectors = d.get("app", {}).get("vectors", prof.vectors)

    reserves = []
    for rname, r in d.get("reserve", {}).items():
        rw = f"{where} [reserve.{rname}]"
        _check_keys(r, {"start", "size"}, rw)
        if not (_is_int(r.get("start")) and _is_int(r.get("size")) and r["size"] > 0):
            raise DaisypackError(f"{rw}: need integer start and size > 0")
        reserves.append(Reserve(rname, r["start"], r["size"]))

    _check_keys(d.get("region", {}), {"limit"}, f"{where} [region]")
    if "limit" in d.get("region", {}):
        lim = d["region"]["limit"]
        if not _is_int(lim) or lim <= prof.region_start:
            raise DaisypackError(f"{where} [region] limit must be > region start "
                                 f"{hexa(prof.region_start)}")
        if lim > prof.region_limit:
            raise DaisypackError(
                f"{where} [region] limit {hexa(lim)} widens the profile's "
                f"{hexa(prof.region_limit)}; app configs may only narrow")
        prof.region_limit = lim

    for mname, m in d.get("memory", {}).items():
        mw = f"{where} [memory.{mname}]"
        _check_keys(m, {"limit"}, mw)
        if mname not in prof.memory:
            raise DaisypackError(f"{mw}: profile {prof.name} has no memory range "
                                 f"'{mname}'")
        mem = prof.memory[mname]
        lim = m.get("limit")
        if not _is_int(lim) or lim <= mem.start:
            raise DaisypackError(f"{mw}: limit must be an integer > {hexa(mem.start)}")
        if lim > mem.limit:
            raise DaisypackError(f"{mw}: limit {hexa(lim)} widens the profile's "
                                 f"{hexa(mem.limit)}; app configs may only narrow")
        mem.limit = lim

    st = d.get("stub", {})
    _check_keys(st, _APP_STUB_KEYS, f"{where} [stub]")
    add = _name_list(st.get("add", []), f"{where} [stub] add")
    remove = _name_list(st.get("remove", []), f"{where} [stub] remove")
    sparams = _stub_params(st.get("params", {}), f"{where} [stub.params]")
    if "needs" in st:   # replaces the profile's, so an app can say needs = []
        prof.needs = _tag_list(st["needs"], f"{where} [stub] needs")
    if "irq" in st:     # replaces the profile's
        prof.irq = _irq_policy(st["irq"], f"{where} [stub]")
    return Config(app_toml, prof, method, verify, sections, vectors, reserves,
                  add, remove, sparams, msrc)


# ---------------------------------------------------------------------------
# Stub

@dataclass
class StubSelfInfo:
    """The parsed .daisypack.info."""
    abi: int
    methods: set         # method ids the stub decodes
    stack: int
    work: list           # work-area bytes per method id 0..7
    id: str


@dataclass
class Reloc:
    offset: int          # byte offset into the stub image
    type: int
    symbol: str          # name, or the scratch symbol it targets; "" = in-stub
    scratch: str = ""    # the SCRATCH_SYMBOLS name, if this is a scratch ref
    value: int = 0       # MOVW/MOVT only: the full 32-bit value at base 0
                         # (a MOVT holds only the high half, so the carry from
                         # the low half needs the whole value)


@dataclass
class StubInfo:
    path: Path
    present: bool
    size: int
    entry_off: int = 0
    warnings: list = field(default_factory=list)
    image: bytes = b""   # loadable bytes as linked at 0
    end_off: int = 0     # daisypack_end: the header goes exactly here
    info: StubSelfInfo = None
    relocs: list = field(default_factory=list)  # Reloc, ABS32 only
    rel_counts: dict = field(default_factory=dict)  # type name -> count
    align: int = 8       # placement alignment the stub needs
    linked: object = None  # LinkedStub, if linked from a library (not read)
    symbols: dict = field(default_factory=dict)  # linked: name -> offset
    cpu_note: str = ""   # the report's cpu line (design 13.13), if checked


def _reloc_name(t):
    if t == R_ARM_ABS32:
        return "R_ARM_ABS32"
    return R_ARM_PCREL.get(t, R_ARM_OTHER.get(t, f"type {t}"))


def _parse_info(path, elf):
    sec = next((s for s in elf.sections if s.name == ".daisypack.info"), None)
    if sec is None:
        raise DaisypackError(f"stub {path}: no .daisypack.info section")
    if sec.flags & SHF_ALLOC:
        raise DaisypackError(f"stub {path}: .daisypack.info must not be "
                             f"allocated (it is not part of the flashed bytes)")
    raw = elf.section_bytes(sec)
    if len(raw) < 8 or raw[:4] != INFO_MAGIC:
        raise DaisypackError(f"stub {path}: .daisypack.info has no "
                             f"'{INFO_MAGIC.decode()}' magic")
    abi, size = struct.unpack_from("<HH", raw, 4)
    if abi != STUB_ABI:
        raise DaisypackError(f"stub {path}: ABI {abi}, but this daisypack "
                             f"speaks ABI {STUB_ABI}")
    if size < INFO_SIZE or len(raw) < size:
        raise DaisypackError(f"stub {path}: .daisypack.info is {len(raw)} B and "
                             f"claims {size} B; ABI {STUB_ABI} needs {INFO_SIZE}")
    f = struct.unpack_from(INFO_FMT, raw, 0)
    methods = {n for n in range(32) if f[3] >> n & 1}
    ident = f[13].split(b"\0", 1)[0].decode("ascii", "replace")
    return StubSelfInfo(abi, methods, f[4], list(f[5:13]), ident)


def read_stub(path):
    """Read and check a stub ELF against the stub contract (design 5.2).

    Anything the packer could not rebase faithfully is refused here rather
    than guessed at: a stub that is wrong is a stub-author bug, and the
    output would fail on the target with no clue why.
    """
    path = Path(path)
    elf = read_elf(path)
    loads = [s for s in elf.segments if s.type == PT_LOAD and s.memsz]
    if len(loads) != 1:
        raise DaisypackError(f"stub {path}: needs exactly one loadable segment, "
                             f"has {len(loads)}")
    seg = loads[0]
    if seg.vaddr != 0 or seg.paddr != 0:
        raise DaisypackError(f"stub {path}: linked at {hexa(seg.vaddr)}; stubs "
                             f"are linked at 0")
    if seg.memsz != seg.filesz:
        raise DaisypackError(f"stub {path}: {num(seg.memsz - seg.filesz)} B of "
                             f".bss-like memory; stubs have no .data or .bss "
                             f"(scratch is declared, not allocated)")
    size = seg.filesz
    image = elf.data[seg.offset:seg.offset + size]
    for sec in elf.sections:
        if not sec.flags & SHF_ALLOC or not sec.size:
            continue
        if sec.flags & SHF_WRITE or sec.type == SHT_NOBITS:
            raise DaisypackError(f"stub {path}: writable section {sec.name}; "
                                 f"stubs have no .data or .bss")
        if not (0 <= sec.addr and sec.addr + sec.size <= size):
            raise DaisypackError(f"stub {path}: section {sec.name} lies outside "
                                 f"its loadable segment")
    for sym in ("daisypack_entry", "daisypack_end"):
        if sym not in elf.symbols:
            raise DaisypackError(f"stub {path}: lacks symbol {sym}")
    entry_off = elf.symbols["daisypack_entry"] & ~1
    end_off = elf.symbols["daisypack_end"]
    if entry_off != 0 or not elf.symbols["daisypack_entry"] & 1:
        raise DaisypackError(f"stub {path}: daisypack_entry must be the Thumb "
                             f"function at offset 0 (the head), not "
                             f"{hexa(elf.symbols['daisypack_entry'])}")
    if end_off != size or end_off & 3:
        raise DaisypackError(f"stub {path}: daisypack_end {hexa(end_off)} must be "
                             f"the 4-aligned end of the image ({hexa(size)})")
    _check_head(path, image)
    info = _parse_info(path, elf)
    relocs, counts = _stub_relocs(path, elf, size)
    salign = max([8] + [s.addralign for s in elf.sections
                        if s.flags & SHF_ALLOC and s.size])
    return StubInfo(path, True, size, entry_off, [], bytes(image), end_off,
                    info, relocs, counts, salign)


def _check_head(path, image):
    """format.md section 1: B.N over {reserved u16, 'DPAK', header ptr}."""
    if len(image) < 12:
        raise DaisypackError(f"stub {path}: too small to hold the stub head")
    bn, _res, magic = struct.unpack_from("<HH4s", image, 0)
    if bn >> 11 != 0x1C:
        raise DaisypackError(f"stub {path}: does not start with a B.N "
                             f"(the stub head); got {bn:#06x}")
    target = 4 + 2 * (bn & 0x7FF if not bn & 0x400 else (bn & 0x7FF) - 0x800)
    if target < 12 or target >= len(image):
        raise DaisypackError(f"stub {path}: head branch lands at {hexa(target)}")
    if magic != b"DPAK":
        raise DaisypackError(f"stub {path}: head magic {magic!r}, expected b'DPAK'")


def _stub_relocs(path, elf, size):
    """Collect the relocations that apply to the loadable image.

    -q (--emit-relocs) keeps them in the final link, with r_offset a virtual
    address, i.e. an offset into the image for a stub linked at 0.
    """
    by_index = {s.index: s for s in elf.sections}
    relocs = []
    counts = {}
    for rs in elf.sections:
        if rs.type == SHT_RELA:
            raise DaisypackError(f"stub {path}: RELA section {rs.name}; ARM "
                                 f"stubs use REL")
        if rs.type != SHT_REL:
            continue
        target = by_index.get(rs.info)
        if target is None or not target.flags & SHF_ALLOC:
            continue  # relocations for debug/info sections: not flashed
        for k in range(rs.size // 8):
            r_off, r_info = _unpack("<II", elf.data, rs.offset + k * 8, "reloc")
            rtype, sidx = r_info & 0xFF, r_info >> 8
            if rtype in (R_ARM_NONE, R_ARM_V4BX):
                continue
            name = _reloc_name(rtype)
            counts[name] = counts.get(name, 0) + 1
            sym = elf.symtab[sidx] if sidx < len(elf.symtab) else None
            sname = (sym.name if sym and sym.type != STT_SECTION
                     else (by_index[sym.shndx].name if sym and
                           sym.shndx in by_index else "?"))
            where = f"stub {path}: {name} at {hexa(r_off)} against {sname or '?'}"
            if not 0 <= r_off <= size - 4:
                raise DaisypackError(f"{where}: outside the image")
            if rtype in R_ARM_PCREL:
                if sym is None or sym.shndx == SHN_UNDEF or sym.shndx == SHN_ABS:
                    raise DaisypackError(f"{where}: PC-relative to something "
                                         f"outside the stub")
                continue
            if rtype != R_ARM_ABS32:
                raise DaisypackError(f"{where}: relocation type the packer "
                                     f"does not rebase")
            if sym is not None and sym.shndx == SHN_ABS:
                if sym.name not in SCRATCH_SYMBOLS:
                    raise DaisypackError(f"{where}: absolute symbol; only "
                                         f"{', '.join(SCRATCH_SYMBOLS)} may be")
                if sym.value != 0:
                    raise DaisypackError(f"{where}: scratch symbols must be 0 "
                                         f"in the stub, not {hexa(sym.value)}")
                relocs.append(Reloc(r_off, rtype, sym.name, sym.name))
            elif sym is None or sym.shndx == SHN_UNDEF:
                raise DaisypackError(f"{where}: undefined symbol")
            elif not (sym.shndx in by_index and
                      by_index[sym.shndx].flags & SHF_ALLOC):
                raise DaisypackError(f"{where}: target is not in the loadable "
                                     f"image")
            else:
                relocs.append(Reloc(r_off, rtype, sname))
    if not counts:
        raise DaisypackError(f"stub {path}: no relocations; link it with -q "
                             f"(--emit-relocs) so the packer can rebase it")
    return relocs, counts


def rebase_stub(stub, base, scratch):
    """The stub's bytes as if linked at `base`, with scratch symbols bound.

    scratch: {"daisypack_stack_top": addr, "daisypack_work": addr}. ABS32
    words against in-stub symbols get += base; against a scratch symbol
    (value 0 in the stub), += that symbol's address. Everything else is
    place-relative within the stub and is already right.
    """
    out = bytearray(stub.image)
    for r in stub.relocs:
        if r.scratch:
            if r.scratch not in scratch:
                raise DaisypackError(f"stub refers to {r.scratch}, but no "
                                     f"scratch was placed")
            add = scratch[r.scratch]
        else:
            add = base
        if r.type in (R_ARM_THM_MOVW_ABS_NC, R_ARM_THM_MOVT_ABS):
            # only a linked-from-library stub has these (read_stub refuses
            # them): the whole value is kept in the Reloc
            _rel_put(out, r.offset, r.type, (r.value + add) & 0xFFFFFFFF)
            continue
        (w,) = struct.unpack_from("<I", out, r.offset)
        struct.pack_into("<I", out, r.offset, (w + add) & 0xFFFFFFFF)
    return bytes(out)


def load_stub(profile, dry_run):
    path = profile.stub
    if not path.is_file():
        if not dry_run:
            raise DaisypackError(f"stub {path} not found (not built?)")
        return StubInfo(path, False, PLACEHOLDER_STUB_SIZE)
    return read_stub(path)


# ---------------------------------------------------------------------------
# Stub linker (design section 13): a stub linked from a component library.
#
# A library is an ar archive of relocatable ELF32 ARM objects, one component
# each, every one carrying its metadata in .daisypack.comp
# (src/stubs/common/daisypack_comp.h). The linker selects components, drops
# unreferenced sections, lays the rest out from offset 0 and applies the
# relocations itself, so the result is the same StubInfo an ld-built stub
# gives read_stub(): one blob at 0, head first, scratch symbols referenced by
# R_ARM_ABS32, and the in-stub ABS32 words recorded for rebase_stub().
#
# Written from the ELF and ARM ELF (AAELF32) specifications and the stub
# contract; it implements only what stub components need.

ET_REL, EM_ARM = 1, 40
STB_LOCAL, STB_GLOBAL, STB_WEAK = 0, 1, 2
STT_NOTYPE, STT_OBJECT, STT_FUNC, STT_FILE = 0, 1, 2, 4
SHN_COMMON = 0xFFF2
R_ARM_REL32, R_ARM_THM_CALL, R_ARM_THM_JUMP24 = 3, 10, 30
R_ARM_THM_JUMP19, R_ARM_THM_JUMP11, R_ARM_THM_JUMP8 = 51, 102, 103
# The relocations a component may use (design 13.4, plus THM_JUMP19).
LINK_RELOCS = (R_ARM_ABS32, R_ARM_REL32, R_ARM_THM_CALL, R_ARM_THM_JUMP24,
               R_ARM_THM_JUMP19, R_ARM_THM_JUMP11, R_ARM_THM_JUMP8,
               R_ARM_THM_MOVW_ABS_NC, R_ARM_THM_MOVT_ABS)
_THUMB_BRANCH = {R_ARM_THM_CALL: 1 << 24, R_ARM_THM_JUMP24: 1 << 24,
                 R_ARM_THM_JUMP19: 1 << 20, R_ARM_THM_JUMP11: 1 << 11,
                 R_ARM_THM_JUMP8: 1 << 8}   # range: -r <= offset < r

COMP_KEYS = ("name", "version", "phase", "order", "method", "provides",
             "default", "requires", "stack", "work", "params", "leaves",
             "state", "desc", "role", "alt_decoder")
COMP_MAIN_REQUIRED = ("version", "stack", "work", "leaves", "desc")
ROLE_CACHE, ROLE_DISPATCH = "cache-maintenance", "dispatch"
COMP_ROLES = (ROLE_CACHE, ROLE_DISPATCH)
HOOK_PHASES = ("entry", "bringup", "handoff")
HANDOFF_CACHE_ORDER = "99999"
ALWAYS_COMPONENTS = ("head", "core")
TABLE_SYMBOLS = {"entry": "dp_entry_fns", "bringup": "dp_bringup_fns",
                 "handoff": "dp_handoff_fns", "decoders": "dp_decoders"}
DISPATCH_SYMBOLS = {"entry": "dp_run_entry", "bringup": "dp_run_bringup",
                    "handoff": "dp_run_handoff", "decoders": "dp_decode"}
STUB_RECORD_SECTION = ".daisypack.stub"
EXC_FRAME = 32      # a fault's exception frame, counted in the stub's stack
GLUE = "(generated)"
TABLES = "(tables)"
METHOD_FAIL_REASON = 6   # DP_FAIL_METHOD


# ---- ar archives

def read_archive(path):
    """[(member name, bytes)] of an ar archive, in archive order."""
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as e:
        raise DaisypackError(f"cannot read {path}: {e.strerror or e}")
    return parse_archive(data, str(path))


def parse_archive(data, where):
    """GNU (and SysV) ar: "!<arch>\\n", then 60-byte member headers, each
    member padded to an even offset. "/" (the symbol index) is skipped; "//"
    holds the long names, which members name as "/<offset>"."""
    if not data.startswith(b"!<arch>\n"):
        raise DaisypackError(f"{where}: not an ar archive")
    pos, longnames, out = 8, b"", []
    while pos < len(data):
        if data[pos:pos + 1] == b"\n":      # stray padding
            pos += 1
            continue
        hdr = data[pos:pos + 60]
        if len(hdr) < 60 or hdr[58:60] != b"`\n":
            raise DaisypackError(f"{where}: bad member header at offset {pos}")
        name = hdr[0:16].decode("ascii", "replace").rstrip(" ")
        try:
            size = int(hdr[48:58].decode("ascii").strip())
        except ValueError:
            raise DaisypackError(f"{where}: bad member size at offset {pos}") from None
        body = data[pos + 60:pos + 60 + size]
        if len(body) != size:
            raise DaisypackError(f"{where}: member {name!r} is truncated")
        pos += 60 + size + (size & 1)
        if name in ("/", "/SYM64/", "__.SYMDEF", "__.SYMDEF SORTED"):
            continue
        if name == "//":
            longnames = body
            continue
        if name.startswith("/") and name[1:].isdigit():
            off = int(name[1:])
            end = longnames.find(b"\n", off)
            if off >= len(longnames) or end < 0:
                raise DaisypackError(f"{where}: member {name!r}: no such long name")
            name = longnames[off:end].decode("utf-8", "replace").rstrip("/")
        elif name.startswith("#1/") and name[3:].isdigit():   # BSD long name
            n = int(name[3:])
            name, body = body[:n].decode("utf-8", "replace").rstrip("\0"), body[n:]
        else:
            name = name[:-1] if name.endswith("/") else name
        out.append((name, bytes(body)))
    return out


# ---- components

@dataclass
class Hook:
    phase: str
    order: str
    sec: int          # index of its .daisypack.fn section in the object


@dataclass
class Decoder:
    method: int
    sec: int          # index of its .daisypack.dec section


@dataclass
class Component:
    name: str
    member: str
    elf: Elf
    meta: dict        # the main record
    hooks: list
    decoders: list
    defs: dict        # global symbol name -> Symbol
    relocs: dict      # target section index -> [(offset, type, symbol index)]
    problems: list    # what check-library reports; the linker refuses them

    def keys(self, k):
        return [x.strip() for x in self.meta.get(k, "").split(",") if x.strip()]

    def num(self, k):
        v = self.meta.get(k, "0")
        return int(v) if v.isdigit() else 0

    @property
    def role(self):
        return self.meta.get("role", "")

    @property
    def version(self):
        return self.meta.get("version", "?")


def _comp_records(elf, probs):
    recs = []
    for s in elf.sections:
        if s.name != ".daisypack.comp":
            continue
        blob = bytes(elf.section_bytes(s))
        if blob and not blob.endswith(b"\0"):
            probs.append(".daisypack.comp does not end with a NUL")
        for raw in blob.split(b"\0"):
            if not raw.strip():
                continue
            rec = {}
            for line in raw.decode("utf-8", "replace").split("\n"):
                if not line:
                    continue
                k, eq, v = line.partition("=")
                if not eq:
                    probs.append(f"record line {line!r} is not key=value")
                    continue
                if k not in COMP_KEYS:
                    probs.append(f"unknown metadata key {k!r}")
                if k in rec:
                    probs.append(f"key {k!r} repeated in one record")
                rec[k] = v
            recs.append(rec)
    return recs


def parse_component(member, data, where=""):
    """A Component from one archive member's bytes. Problems with the
    metadata are collected (Component.problems), not raised: check-library
    reports them all at once, and the linker refuses a component that has
    any."""
    elf = parse_elf(data, f"{where}({member})" if where else member)
    probs = []
    if elf.etype != ET_REL:
        probs.append("not a relocatable object (ET_REL)")
    if elf.machine != EM_ARM:
        probs.append(f"ELF machine {elf.machine}, not ARM")
    recs = _comp_records(elf, probs)
    stem = member[:-2] if member.endswith(".o") else member
    names = {r.get("name") for r in recs}
    if not recs:
        probs.append("no .daisypack.comp metadata record")
        name = stem
    elif len(names) != 1 or None in names:
        probs.append(f"its records name {sorted(map(str, names))}; one name "
                     f"in every record")
        name = next((n for n in names if n), stem)
    else:
        name = names.pop()
    mains = [r for r in recs if "phase" not in r and "method" not in r]
    if recs and len(mains) != 1:
        probs.append(f"{len(mains)} main records (want exactly one, DP_COMP)")
    meta = mains[0] if mains else {"name": name}
    if mains:
        for k in COMP_MAIN_REQUIRED:
            if k not in meta:
                probs.append(f"main record has no '{k}'")
        if "version" in meta and not (meta["version"].isdigit() and
                                      int(meta["version"]) >= 1):
            probs.append(f"version {meta['version']!r} is not an integer >= 1")
        for k in ("stack", "work"):
            if k in meta and not meta[k].isdigit():
                probs.append(f"{k} {meta[k]!r} is not a non-negative integer")
        if meta.get("stack", "0").isdigit() and int(meta.get("stack", "0")) % 4:
            probs.append(f"stack {meta['stack']} is not a multiple of 4")
        for t in [x.strip() for x in meta.get("state", "").split(",")]:
            if t and not STATE_TAG_RE.match(t):
                probs.append(f"state tag {t!r} is not lowercase letters, "
                             f"digits and '-' (not starting with '-')")
        if meta.get("role", "") and meta["role"] not in COMP_ROLES:
            probs.append(f"unknown role {meta['role']!r} (known: "
                         f"{', '.join(COMP_ROLES)})")
    want_hooks, want_decs = [], []
    for r in recs:
        if "phase" in r:
            if r["phase"] not in HOOK_PHASES:
                probs.append(f"hook record phase {r['phase']!r} (known: "
                             f"{', '.join(HOOK_PHASES)})")
            if not (len(r.get("order", "")) == 5 and r["order"].isdigit()):
                probs.append(f"hook record order {r.get('order')!r} is not 5 digits")
            want_hooks.append((r["phase"], r.get("order", "")))
        elif "method" in r:
            if not (len(r["method"]) == 2 and r["method"].isdigit()):
                probs.append(f"decoder record method {r['method']!r} is not 2 digits")
            want_decs.append(r["method"])

    hooks, decs = [], []
    for s in elf.sections:
        if s.name.startswith(".daisypack.fn."):
            parts = s.name.split(".", 5)       # '', daisypack, fn, ph, ord, name
            if len(parts) != 6 or parts[3] not in HOOK_PHASES or \
                    not (len(parts[4]) == 5 and parts[4].isdigit()):
                probs.append(f"hook section {s.name} is not "
                             f".daisypack.fn.<phase>.<order5>.<name>")
                continue
            if parts[5] != name:
                probs.append(f"hook section {s.name} names component "
                             f"{parts[5]!r}, not {name!r}")
            if s.size != 4:
                probs.append(f"hook section {s.name} is {s.size} B, not one "
                             f"function pointer")
            hooks.append(Hook(parts[3], parts[4], s.index))
        elif s.name.startswith(".daisypack.dec."):
            key = s.name[len(".daisypack.dec."):]
            if not (len(key) == 2 and key.isdigit()):
                probs.append(f"decoder section {s.name} is not .daisypack.dec.<NN>")
                continue
            if s.size != 8:
                probs.append(f"decoder section {s.name} is {s.size} B, not "
                             f"{{method, fn}}")
            elif struct.unpack_from("<I", elf.data, s.offset)[0] != int(key):
                probs.append(f"decoder section {s.name} holds method "
                             f"{struct.unpack_from('<I', elf.data, s.offset)[0]}")
            decs.append(Decoder(int(key), s.index))
        elif (s.flags & SHF_ALLOC and s.size and
              (s.flags & SHF_WRITE or s.type == SHT_NOBITS)):
            probs.append(f"writable section {s.name} ({s.size} B): a stub has "
                         f"no .data or .bss")
    if sorted(want_hooks) != sorted((h.phase, h.order) for h in hooks):
        probs.append(f"hook records {sorted(want_hooks)} do not match the hook "
                     f"sections {sorted((h.phase, h.order) for h in hooks)}")
    if sorted(want_decs) != sorted(f"{d.method:02d}" for d in decs):
        probs.append(f"decoder records {sorted(want_decs)} do not match the "
                     f"decoder sections")

    defs = {}
    for sym in elf.symtab:
        if sym.bind not in (STB_GLOBAL, STB_WEAK) or not sym.name:
            continue
        if sym.shndx == SHN_COMMON:
            probs.append(f"COMMON symbol {sym.name}: a stub has no .bss")
        elif sym.shndx == SHN_ABS:
            probs.append(f"absolute global symbol {sym.name}")
        elif sym.shndx != SHN_UNDEF and sym.shndx < 0xFF00:
            defs[sym.name] = sym

    relocs = {}
    for rs in elf.sections:
        if rs.type == SHT_RELA:
            probs.append(f"RELA section {rs.name}: ARM objects use REL")
            continue
        if rs.type != SHT_REL or rs.info >= len(elf.sections):
            continue
        tsec = elf.sections[rs.info]
        lst = relocs.setdefault(rs.info, [])
        for k in range(rs.size // 8):
            off, info = _unpack("<II", elf.data, rs.offset + 8 * k, "reloc")
            rtype, sidx = info & 0xFF, info >> 8
            if rtype in (R_ARM_NONE, R_ARM_V4BX):
                continue
            if sidx >= len(elf.symtab):
                probs.append(f"{tsec.name}: relocation against symbol {sidx}, "
                             f"past the symbol table")
                continue
            if tsec.flags & SHF_ALLOC and rtype not in LINK_RELOCS:
                sym = elf.symtab[sidx]
                sname = (sym.name if sym.type != STT_SECTION else
                         elf.sections[sym.shndx].name if sym.shndx < len(elf.sections)
                         else "?")
                probs.append(f"{tsec.name}+{off:#x}: {_reloc_name(rtype)} against "
                             f"{sname or '?'} is not a relocation the stub "
                             f"linker supports")
            lst.append((off, rtype, sidx))
    return Component(name, member, elf, meta, hooks, decs, defs, relocs, probs)


@dataclass
class Library:
    path: Path
    comps: dict       # component name -> Component, in archive order
    definers: dict    # global symbol -> [component names]
    problems: list    # (where, text): members that could not be read
    crc: int          # CRC-32 over the members (members_crc), the same for
                      # an .a, a bundle directory and a bundle zip
    name: str = ""    # the library's file name ("daisy-seed.a"); for a bundle,
                      # the manifest's `library`
    form: str = "ar"  # "ar", "dir" or "zip"
    source: Path = None   # what was read (path is where the library "is":
                          # for a bundle, the manifest's name beside it)
    bundle: object = None
    cpu: object = None    # Cpu of the objects, or None: no build attributes
    members: list = field(default_factory=list)   # [(name, bytes)], in order


def members_crc(members):
    """CRC-32 over the members sorted by name, each as its name (UTF-8), a
    NUL, its length (4 bytes, little-endian) and its bytes. The same library
    gets the same value whatever form it came in (design 13.8)."""
    crc = 0
    for name, data in sorted(members, key=lambda m: m[0].encode("utf-8")):
        crc = zlib.crc32(name.encode("utf-8") + b"\0" +
                         struct.pack("<I", len(data)), crc)
        crc = zlib.crc32(data, crc)
    return crc


def _read_library_file(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError as e:
        raise DaisypackError(f"cannot read stub library {path}: {e.strerror or e}")


def load_library(path):
    """A component library from an ar archive (.a), a bundle directory or a
    bundle zip. All three give the same members (name, bytes), and from them
    the same components."""
    path = Path(path)
    bundle = None
    if path.is_dir():
        bundle = Bundle(path)
        form = "dir"
    else:
        raw = _read_library_file(path)
        if raw.startswith(b"!<arch>\n"):
            form = "ar"
        elif raw[:2] == b"PK":
            bundle, form = Bundle(path), "zip"
        else:
            raise DaisypackError(f"{path}: not a component library (want an "
                                 f"ar archive, a bundle directory or a bundle "
                                 f"zip)")
    return _library(path, bundle, form,
                    None if bundle else parse_archive(raw, str(path)))


def load_bundle_library(bundle):
    """The library of a Bundle already open."""
    return _library(bundle.source, bundle,
                    "dir" if bundle.source.is_dir() else "zip", None)


def _library(path, bundle, form, members):
    where = path.name
    name = path.name
    if bundle is not None:
        members = bundle.members
        name = bundle.manifest["library"]
        where = name
        lpath = path.parent / name
    else:
        lpath = path
    comps, problems = {}, []
    elfs = []
    for member, data in members:
        if not data.startswith(b"\x7fELF"):
            problems.append((member, "not an ELF object"))
            continue
        try:
            c = parse_component(member, data, where)
        except DaisypackError as e:
            problems.append((member, str(e)))
            continue
        if c.name in comps:
            problems.append((member, f"component name {c.name!r} is also "
                                     f"{comps[c.name].member}'s"))
            continue
        comps[c.name] = c
        elfs.append((member, c.elf))
    definers = {}
    for c in comps.values():
        for s in c.defs:
            definers.setdefault(s, []).append(c.name)
    cpu, cpu_probs = library_cpu(elfs)
    problems += [(p.split(":", 1)[0], p.split(":", 1)[1].strip())
                 for p in cpu_probs]
    lib = Library(lpath, comps, definers, problems, members_crc(members), name,
                  form, path, bundle, cpu, list(members))
    if bundle is not None:
        have = cpu.text if cpu else "none"
        if bundle.manifest["cpu"] != have:
            raise DaisypackError(f"{path}: manifest cpu is "
                                 f"{bundle.manifest['cpu']!r}, but its objects "
                                 f"are built for {have!r}")
    return lib


def _sym_label(c, sidx):
    sym = c.elf.symtab[sidx]
    if sym.type == STT_SECTION and sym.shndx < len(c.elf.sections):
        return c.elf.sections[sym.shndx].name
    return sym.name or "?"


def _reloc_fn(c, sec):
    """The (symbol index, addend word) of a hook or decoder section's function
    pointer: the R_ARM_ABS32 at offset 0 (hook) or 4 (decoder)."""
    at = 4 if c.elf.sections[sec].name.startswith(".daisypack.dec.") else 0
    for off, t, sidx in c.relocs.get(sec, []):
        if off == at and t == R_ARM_ABS32:
            return sidx
    return None


# ---- check-library

def check_library(lib):
    """Static checks over a whole component library, with no configuration
    linked: returns a list of error strings (empty: the library is sound).
    The rules are the ones the linker relies on, so a collision is found when
    the library is built, not when some user's composition first hits it."""
    errs = [f"{m}: {t}" for m, t in lib.problems]
    comps = lib.comps
    for c in comps.values():
        errs += [f"{c.name} ({c.member}): {p}" for p in c.problems]

    # alternatives: every multiply defined symbol is declared by all definers;
    # what a component provides it defines; at most one default per group
    groups = {}
    for c in comps.values():
        prov, dflt = set(c.keys("provides")), set(c.keys("default"))
        for s in sorted(prov - set(c.defs)):
            errs.append(f"{c.name}: provides {s} but defines no such global symbol")
        for s in sorted(dflt - prov):
            errs.append(f"{c.name}: default {s} is not in its provides")
        for s in prov:
            groups.setdefault(s, []).append(c.name)
    for s, who in sorted(lib.definers.items()):
        if len(who) < 2:
            continue
        undeclared = [n for n in who if s not in comps[n].keys("provides")]
        if undeclared:
            errs.append(f"symbol {s} is defined by {', '.join(who)}, but "
                        f"{', '.join(undeclared)} do{'es' if len(undeclared) == 1 else ''} "
                        f"not declare it in provides (an undeclared multiple "
                        f"definition)")
    for s, who in sorted(groups.items()):
        dflts = [n for n in who if s in comps[n].keys("default")]
        if len(dflts) > 1:
            errs.append(f"alternatives group {s} has {len(dflts)} defaults: "
                        f"{', '.join(dflts)} (at most one)")

    def alternatives(a, b):
        return bool(set(comps[a].keys("provides")) & set(comps[b].keys("provides")))

    # requires
    for c in comps.values():
        for r in c.keys("requires"):
            if r not in comps:
                errs.append(f"{c.name}: requires {r}, which is not in the library")

    # hook order: a (phase, order) belongs to one component (or to
    # alternatives of each other, which never share a stub)
    slots = {}
    for c in comps.values():
        for h in c.hooks:
            slots.setdefault((h.phase, h.order), set()).add(c.name)
            if h.phase == "handoff" and h.order == HANDOFF_CACHE_ORDER and \
                    c.role != ROLE_CACHE:
                errs.append(f"{c.name}: hand-off order {HANDOFF_CACHE_ORDER} is "
                            f"reserved for the cache maintenance (role="
                            f"{ROLE_CACHE})")
        if c.role == ROLE_CACHE and not any(
                h.phase == "handoff" and h.order == HANDOFF_CACHE_ORDER
                for h in c.hooks):
            errs.append(f"{c.name}: role={ROLE_CACHE} but no hand-off hook at "
                        f"{HANDOFF_CACHE_ORDER}")
    for (ph, order), who in sorted(slots.items()):
        who = sorted(who)
        clash = [(a, b) for i, a in enumerate(who) for b in who[i + 1:]
                 if not alternatives(a, b)]
        if clash:
            errs.append(f"{ph} order {order} is used by {', '.join(who)}: give "
                        f"each its own order, so the sequence is stated, not "
                        f"left to the component names")

    # decoders: one component per method
    meths = {}
    for c in comps.values():
        for d in c.decoders:
            meths.setdefault(d.method, []).append(c.name)
    for m, who in sorted(meths.items()):
        # an alternative decoder (alt_decoder=1) is linked only when asked for,
        # so a method may have one ordinary decoder and any number of those
        std = [n for n in who if not comps[n].meta.get("alt_decoder")]
        if len(who) > 1 and len(std) != 1:
            errs.append(f"method {m} is decoded by {', '.join(who)} (one "
                        f"each, or one and the rest alt_decoder=1)")
        if m == METHOD_IN_PLACE:
            errs.append(f"{who[0]}: method 0 (in place) is the core's")

    # params: defined, 4-byte, read-only data
    for c in comps.values():
        for p in c.keys("params"):
            sym = c.defs.get(p)
            if sym is None:
                errs.append(f"{c.name}: parameter {p} is not a global symbol it defines")
                continue
            sec = c.elf.sections[sym.shndx]
            if not sec.name.startswith(".rodata") or sym.size != 4:
                errs.append(f"{c.name}: parameter {p} must be a 4-byte const "
                            f"in .rodata (is {sym.size} B in {sec.name})")
    roles = [c.name for c in comps.values() if c.role == ROLE_DISPATCH]
    if len(roles) > 1:
        errs.append(f"several dispatch components: {', '.join(roles)}")
    for n in ALWAYS_COMPONENTS:
        if n not in comps:
            errs.append(f"no component {n!r} (every stub has it)")
    return errs


def cmd_check_library(args):
    lib = load_library(args.library)
    errs = check_library(lib)
    for e in errs:
        print(f"{args.library}: error: {e}")
    nh = sum(len(c.hooks) for c in lib.comps.values())
    nd = sum(len(c.decoders) for c in lib.comps.values())
    cpu = lib.cpu.text if lib.cpu else "none (no ARM build attributes)"
    print(f"{args.library}: cpu {cpu}")
    print(f"{args.library}: decodes "
          + (", ".join(method_names(library_methods(lib))) or "none"))
    print(f"{args.library}: {len(lib.comps)} components, {nh} hooks, "
          f"{nd} decoders: " + (f"{len(errs)} error{'s' if len(errs) != 1 else ''}"
                                if errs else "OK"))
    return 1 if errs else 0


# ---- relocation field access (Thumb-2 encodings: ARM ARM, AAELF32 5.6)

def _sx(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


def _rel_get(buf, o, t):
    """The addend a REL relocation of type `t` keeps in its field."""
    if t in (R_ARM_ABS32, R_ARM_REL32):
        return _sx(struct.unpack_from("<I", buf, o)[0], 32)
    if t == R_ARM_THM_JUMP11:
        return _sx((struct.unpack_from("<H", buf, o)[0] & 0x7FF) << 1, 12)
    if t == R_ARM_THM_JUMP8:
        return _sx((struct.unpack_from("<H", buf, o)[0] & 0xFF) << 1, 9)
    hw1, hw2 = struct.unpack_from("<HH", buf, o)
    s, j1, j2 = hw1 >> 10 & 1, hw2 >> 13 & 1, hw2 >> 11 & 1
    if t in (R_ARM_THM_CALL, R_ARM_THM_JUMP24):
        i1, i2 = ~(j1 ^ s) & 1, ~(j2 ^ s) & 1
        return _sx(s << 24 | i1 << 23 | i2 << 22 | (hw1 & 0x3FF) << 12 |
                   (hw2 & 0x7FF) << 1, 25)
    if t == R_ARM_THM_JUMP19:
        return _sx(s << 20 | j2 << 19 | j1 << 18 | (hw1 & 0x3F) << 12 |
                   (hw2 & 0x7FF) << 1, 21)
    if t in (R_ARM_THM_MOVW_ABS_NC, R_ARM_THM_MOVT_ABS):
        return _sx((hw1 & 0xF) << 12 | (hw1 >> 10 & 1) << 11 |
                   (hw2 >> 12 & 7) << 8 | (hw2 & 0xFF), 16)
    raise DaisypackError(f"{_reloc_name(t)}: not a relocation the stub linker "
                         f"supports")


def _rel_put(buf, o, t, x):
    """Write `x` into the field of relocation type `t`: the word (ABS32,
    REL32), the branch offset from the instruction's PC+4 (Thumb branches),
    or the 32-bit value whose low or high half a MOVW or MOVT takes."""
    x &= 0xFFFFFFFF
    if t in (R_ARM_ABS32, R_ARM_REL32):
        struct.pack_into("<I", buf, o, x)
        return
    if t == R_ARM_THM_JUMP11:
        hw = struct.unpack_from("<H", buf, o)[0]
        struct.pack_into("<H", buf, o, hw & 0xF800 | x >> 1 & 0x7FF)
        return
    if t == R_ARM_THM_JUMP8:
        hw = struct.unpack_from("<H", buf, o)[0]
        struct.pack_into("<H", buf, o, hw & 0xFF00 | x >> 1 & 0xFF)
        return
    hw1, hw2 = struct.unpack_from("<HH", buf, o)
    if t in (R_ARM_THM_CALL, R_ARM_THM_JUMP24):
        s, i1, i2 = x >> 24 & 1, x >> 23 & 1, x >> 22 & 1
        j1, j2 = ~i1 & 1 ^ s, ~i2 & 1 ^ s
        hw1 = hw1 & 0xF800 | s << 10 | x >> 12 & 0x3FF
        hw2 = hw2 & 0xD000 | j1 << 13 | j2 << 11 | x >> 1 & 0x7FF
    elif t == R_ARM_THM_JUMP19:
        s, j2, j1 = x >> 20 & 1, x >> 19 & 1, x >> 18 & 1
        hw1 = hw1 & 0xFBC0 | s << 10 | x >> 12 & 0x3F
        hw2 = hw2 & 0xD000 | j1 << 13 | j2 << 11 | x >> 1 & 0x7FF
    elif t in (R_ARM_THM_MOVW_ABS_NC, R_ARM_THM_MOVT_ABS):
        v = x & 0xFFFF if t == R_ARM_THM_MOVW_ABS_NC else x >> 16
        hw1 = hw1 & 0xFBF0 | (v >> 11 & 1) << 10 | v >> 12
        hw2 = hw2 & 0x8F00 | (v >> 8 & 7) << 12 | v & 0xFF
    else:
        raise DaisypackError(f"{_reloc_name(t)}: not a relocation the stub "
                             f"linker supports")
    struct.pack_into("<HH", buf, o, hw1, hw2)


# ---- the link

@dataclass
class LinkOptions:
    """The offline decisions; each can be switched off for comparison."""
    glue: bool = True     # generated dispatch code, not table walks
    prune: bool = True    # decoders only for the methods the rows use
    pack: bool = True     # sections ordered to minimise alignment padding,
                          # not in ld's input order
    unsafe_no_cache_maintenance: bool = False

    def describe(self):
        return (f"dispatch={'generated' if self.glue else 'table'} "
                f"decoders={'used' if self.prune else 'all'} "
                f"layout={'packed' if self.pack else 'ld-order'}")


@dataclass
class StubRequest:
    components: list = field(default_factory=list)   # the profile's list
    add: list = field(default_factory=list)
    remove: list = field(default_factory=list)
    params: dict = field(default_factory=dict)       # name -> (value, source)
    methods: set = None    # storage method ids the rows use; None: unknown
    name: str = ""         # names the stub in its id (e.g. the profile)
    # components the rows' destinations require ([memory.X] requires):
    # name -> why
    needs: dict = field(default_factory=dict)
    # hand-off state (design 13.6a): what the launcher leaves set, and what
    # the app needs; the linker checks each need is provided
    launcher_leaves: list = field(default_factory=list)
    handoff_needs: list = field(default_factory=list)
    irq: str = "restore"   # the interrupt policy: "quiesce" selects irq_quiesce


@dataclass
class LinkedStub:
    """What the linker did, for the report and the output's record."""
    library: Path
    options: LinkOptions
    order: list            # selected component names, in link order
    why: dict              # component -> why it is in
    dropped: list          # (component, why) listed but left out
    sizes: dict            # component (or GLUE, TABLES) -> bytes placed
    hooks: dict            # phase -> [(function, component, order)]
    decoders: list         # [(method, component, function)]
    dispatch: dict         # phase -> how it is reached
    params: list           # [(name, value, source, component)]
    unsafe: list           # warnings that must be loud
    stack_rule: str
    versions: dict = field(default_factory=dict)  # component -> version
    leaves: list = field(default_factory=list)    # [(component, what it
                                                  # leaves changed)], link
                                                  # order, "nothing" omitted
    state: list = field(default_factory=list)     # [(component, [tag])],
                                                  # link order, tagged only
    launcher_leaves: list = field(default_factory=list)
    needs: list = field(default_factory=list)     # the app's needs, checked
    irq: str = "restore"                          # the interrupt policy
    record: str = ""
    relocs: list = field(default_factory=list)   # every applied relocation:
                                                 # (offset, type, symbol name)
    symbols: list = field(default_factory=list)  # (name, addr, size, type, bind)


@dataclass(frozen=True)
class _Tgt:
    kind: str      # "sec": a section of a component; "sym": a linker symbol;
                   # "abs": a scratch symbol (absolute 0, the packer binds it)
    ref: object    # (component, section index) | symbol name
    off: int       # offset in the section, Thumb bit removed
    thumb: int     # 1: a Thumb function (interworking bit)
    func: bool     # an STT_FUNC (so an even value means ARM state)
    name: str


@dataclass
class _LPiece:
    key: tuple     # (component, section index), or (GLUE, n)
    comp: str
    name: str
    data: bytearray
    align: int
    relocs: list   # [(offset, type, _Tgt)]
    addr: int = 0


class _Linker:
    def __init__(self, lib, req, opts):
        self.lib, self.req, self.opts = lib, req, opts
        self.comps = lib.comps
        self.sel = {}           # name -> why, in selection order
        self.dropped = []
        self.removed = set(req.remove)
        self.seen = set()       # (component, section) reached
        self.work = []
        self.targets = {}       # (component, section) -> [(off, type, _Tgt)]
        if opts.glue:
            self.synth = set(DISPATCH_SYMBOLS.values()) | {"daisypack_end"}
            self.forbidden = set(TABLE_SYMBOLS.values())
        else:
            self.synth = set(TABLE_SYMBOLS.values()) | {"daisypack_end"}
            self.forbidden = set()

    # -- selection
    def want(self, name, why):
        if name in self.sel:
            return
        c = self.comps.get(name)
        if c is None:
            near = ", ".join(sorted(self.comps))
            raise DaisypackError(f"stub component {name!r} ({why}) is not in "
                                 f"{self.lib.name} (it has: {near})")
        if name in self.removed:
            raise DaisypackError(f"stub component {name} was removed, but it is "
                                 f"{why}")
        if self.opts.glue and c.role == ROLE_DISPATCH:
            self.dropped.append((name, "replaced by the generated dispatch"))
            return
        if c.problems:
            raise DaisypackError(
                f"stub component {name} ({c.member}): {c.problems[0]}"
                + (f" (and {len(c.problems) - 1} more)" if len(c.problems) > 1 else "")
                + f"; run daisypack check-library {self.lib.source}")
        for s in c.defs:
            for o in self.sel:
                if s in self.comps[o].defs:
                    alt = s in c.keys("provides")
                    raise DaisypackError(
                        f"stub components {o} ({self.sel[o]}) and {name} ({why}) "
                        f"both define {s}" + (": they are alternatives, choose "
                                              "one" if alt else ""))
        for d in c.decoders:
            for o in self.sel:
                if any(e.method == d.method for e in self.comps[o].decoders):
                    raise DaisypackError(
                        f"stub components {o} ({self.sel[o]}) and {name} "
                        f"({why}) both decode {_METHOD_NAMES.get(d.method, d.method)}"
                        f": choose one")
        self.sel[name] = why
        for h in c.hooks:
            self.mark(name, h.sec)
        for d in c.decoders:
            self.mark(name, d.sec)
        for r in c.keys("requires"):
            self.want(r, f"required by {name}")

    def mark(self, cn, si):
        if (cn, si) not in self.seen:
            self.seen.add((cn, si))
            self.work.append((cn, si))

    def resolve_global(self, s, by, where):
        for o in self.sel:
            sym = self.comps[o].defs.get(s)
            if sym is not None:
                return self._sec_tgt(o, sym)
        if s in self.forbidden:
            raise DaisypackError(f"{where}: refers to {s}, a table that only a "
                                 f"table-dispatch stub has (--stub-table)")
        if s in self.synth:
            return _Tgt("sym", s, 0, 0, False, s)
        if s in SCRATCH_SYMBOLS:
            return _Tgt("abs", s, 0, 0, False, s)
        every = [n for n in self.lib.definers.get(s, [])
                 if not (self.opts.glue and self.comps[n].role == ROLE_DISPATCH)]
        cands = [n for n in every if n not in self.removed]
        if not cands:
            if every:
                raise DaisypackError(f"{where}: needs {s}, but its definer "
                                     f"{', '.join(every)} was removed")
            raise DaisypackError(f"{where}: undefined symbol {s} (no component "
                                 f"of {self.lib.name} defines it)")
        if len(cands) == 1:
            self.want(cands[0], f"needed by {by} for {s}" +
                      (" (the other definers were removed)"
                       if len(every) > 1 else ""))
        else:
            dflt = [n for n in cands if s in self.comps[n].keys("default")]
            if len(dflt) != 1:
                raise DaisypackError(
                    f"{s}, needed by {by}, has several providers: "
                    f"{', '.join(cands)}, and no default; choose one "
                    f"(--stub-add, or the profile's components)")
            self.want(dflt[0], f"default for {s} (needed by {by})")
        return self.resolve_global(s, by, where)

    def _sec_tgt(self, cn, sym):
        func = sym.type == STT_FUNC
        thumb = sym.value & 1 if func else 0
        c = self.comps[cn]
        nm = c.elf.sections[sym.shndx].name if sym.type == STT_SECTION else sym.name
        return _Tgt("sec", (cn, sym.shndx), sym.value & ~1 if func else sym.value,
                    thumb, func, nm)

    def target(self, cn, sidx, where):
        c = self.comps[cn]
        sym = c.elf.symtab[sidx]
        if sym.shndx == SHN_UNDEF:
            if not sym.name:
                raise DaisypackError(f"{where}: relocation against the null symbol")
            return self.resolve_global(sym.name, cn, where)
        if sym.shndx >= 0xFF00:
            raise DaisypackError(f"{where}: relocation against {sym.name or '?'}, "
                                 f"an absolute or common symbol; only the "
                                 f"scratch symbols (left undefined) may be absolute")
        return self._sec_tgt(cn, sym)

    def close(self):
        while self.work:
            cn, si = self.work.pop()
            c = self.comps[cn]
            lst = []
            for off, t, sidx in c.relocs.get(si, []):
                where = (f"{cn}: {c.elf.sections[si].name}+{off:#x} "
                         f"({_reloc_name(t)} against {_sym_label(c, sidx)})")
                tg = self.target(cn, sidx, where)
                if tg.kind == "sec":
                    self.mark(*tg.ref)
                lst.append((off, t, tg))
            self.targets[(cn, si)] = lst

    def select(self):
        for n in ALWAYS_COMPONENTS:
            if n in self.removed:
                raise DaisypackError(f"stub component {n} cannot be removed "
                                     f"(every stub has it)")
            self.want(n, "always")
        for n in self.removed:
            if n not in self.comps:
                raise DaisypackError(f"--stub-remove {n}: no such component in "
                                     f"{self.lib.name}")
        for n in self.req.components:
            if n in self.removed:
                self.dropped.append((n, "removed"))
                continue
            if self.unused_decoder(n):
                continue
            self.want(n, "profile")
        for n, why in self.req.needs.items():
            self.want(n, why)   # refuses a removed one
        if self.req.irq not in IRQ_POLICIES:
            raise DaisypackError(f"irq policy {self.req.irq!r} is not one of "
                                 f"{', '.join(IRQ_POLICIES)}")
        if self.req.irq == "quiesce":
            if IRQ_QUIESCE_COMP not in self.comps:
                raise DaisypackError(
                    f"irq = quiesce needs the component {IRQ_QUIESCE_COMP}, "
                    f"which is not in {self.lib.name}")
            if IRQ_QUIESCE_COMP in self.removed:
                raise DaisypackError(
                    f"irq = quiesce contradicts removing {IRQ_QUIESCE_COMP}: "
                    f"drop one of them")
            self.want(IRQ_QUIESCE_COMP, "irq policy quiesce")
        for n in self.req.add:
            self.want(n, "added")
        head = self.comps["head"]
        hs = [s.index for s in head.elf.sections if s.name == ".daisypack.head"]
        if len(hs) != 1:
            raise DaisypackError("component head has no .daisypack.head section")
        self.mark("head", hs[0])
        self.close()
        self.pick_decoders()
        self.close()
        # the cache maintenance: leaving it out takes an explicit flag
        lib_cache = [c.name for c in self.comps.values() if c.role == ROLE_CACHE]
        have = [n for n in self.sel if self.comps[n].role == ROLE_CACHE]
        self.unsafe = []
        if lib_cache and not have:
            if not self.opts.unsafe_no_cache_maintenance:
                raise DaisypackError(
                    f"this stub has no hand-off cache maintenance "
                    f"({', '.join(lib_cache)} is not in it); the app could run "
                    f"from stale cache lines. Pass --unsafe-no-cache-maintenance "
                    f"only for a negative-control test")
            self.unsafe.append(
                f"NO CACHE MAINTENANCE at the hand-off (--unsafe-no-cache-"
                f"maintenance): {', '.join(lib_cache)} left out; loaded bytes "
                f"may sit dirty in the D-cache when the app starts")
        for n in self.sel:
            for h in self.comps[n].hooks:
                if h.phase == "handoff" and h.order == HANDOFF_CACHE_ORDER and \
                        self.comps[n].role != ROLE_CACHE:
                    raise DaisypackError(f"{n}: hand-off order {h.order} is "
                                         f"reserved for the cache maintenance")
        self.check_needs()

    def check_needs(self):
        """Every state tag the app needs at the hand-off must be left set by
        the launcher or provided by a selected component (design 13.6a)."""
        have = set(self.req.launcher_leaves)
        have.update(state_providers(_state(self.comps, self.sel)))
        for t in self.req.handoff_needs:
            if t in have:
                continue
            cands = sorted(n for n, c in self.comps.items()
                           if t in c.keys("state") and n not in self.sel)
            if cands:
                hint = (f"{cands[0]} provides it: add it with --stub-add "
                        f"{cands[0]} (or `add` in the app config's [stub])")
            else:
                hint = f"no component in {self.lib.name} provides it"
            raise DaisypackError(
                f"the app needs hand-off state '{t}', but the launcher does not "
                f"leave it set and no component of this stub provides it; "
                f"{hint}. (Needs come from the profile's [handoff] needs or "
                f"the app config's [stub] needs.)")

    def unused_decoder(self, n):
        """Decoder pruning: a listed component that is only decoders (no
        hooks), none of them for a method the rows use, is left out. Its
        helpers go with it, unless something else still calls them."""
        c = self.comps.get(n)
        if not (self.opts.prune and self.req.methods is not None and c and
                c.decoders and not c.hooks):
            return False
        if any(d.method in self.req.methods for d in c.decoders):
            return False
        ms = ", ".join(_METHOD_NAMES.get(d.method, str(d.method)) for d in c.decoders)
        self.dropped.append((n, f"decoder for {ms}, which no row uses"))
        return True

    def pick_decoders(self):
        by_method = {}
        for c in self.comps.values():
            for d in c.decoders:
                by_method.setdefault(d.method, []).append(c.name)
        if self.opts.prune and self.req.methods is not None:
            need = sorted(m for m in self.req.methods if m != METHOD_IN_PLACE)
            why = "decoder for method {m} ({name}), which the rows use"
        else:
            need = sorted(by_method)
            why = "decoder for method {m} ({name}); all decoders"
        have = {d.method for n in self.sel for d in self.comps[n].decoders}
        for m in need:
            if m in have:
                continue
            # an alt_decoder component is never picked on its own: it is in a
            # stub only when the profile or --stub-add names it
            cands = [n for n in by_method.get(m, []) if n not in self.removed
                     and not self.comps[n].meta.get("alt_decoder")]
            mname = _METHOD_NAMES.get(m, f"method {m}")
            if not cands:
                gone = [n for n in by_method.get(m, []) if n in self.removed]
                if gone:
                    if self.req.methods is not None and m in self.req.methods:
                        raise DaisypackError(f"the rows use {mname}, but its "
                                             f"decoder {gone[0]} was removed")
                    # "all decoders" and no row needs this one: removing it is
                    # how a stub leaves out a decoder it was never asked for
                    continue
                if self.req.methods is not None and m in self.req.methods:
                    raise DaisypackError(f"the rows use {mname}, but no "
                                         f"component of {self.lib.name} "
                                         f"decodes it")
                continue
            if len(cands) > 1:
                raise DaisypackError(f"{mname} has several decoders: "
                                     f"{', '.join(cands)}; add one")
            self.want(cands[0], why.format(m=m, name=mname))

    # -- layout
    def piece(self, cn, si):
        c = self.comps[cn]
        s = c.elf.sections[si]
        if s.type == SHT_NOBITS:
            raise DaisypackError(f"{cn}: {s.name} has no contents (a stub has "
                                 f"no .bss)")
        return _LPiece((cn, si), cn, s.name, bytearray(c.elf.section_bytes(s)),
                       s.addralign, self.targets.get((cn, si), []))

    def hook_target(self, cn, sec):
        sidx = _reloc_fn(self.comps[cn], sec)
        if sidx is None:
            raise DaisypackError(f"{cn}: {self.comps[cn].elf.sections[sec].name} "
                                 f"has no function-pointer relocation")
        tg = next(t for o, ty, t in self.targets[(cn, sec)]
                  if ty == R_ARM_ABS32 and o == (4 if self.comps[cn].elf.sections[sec].name.startswith(".daisypack.dec.") else 0))
        if not tg.thumb:
            raise DaisypackError(f"{cn}: the function of "
                                 f"{self.comps[cn].elf.sections[sec].name} is not "
                                 f"a Thumb function")
        return tg

    def phase_hooks(self):
        rank = {n: i for i, n in enumerate(self.sel)}
        out = {}
        for ph in HOOK_PHASES:
            lst = []
            for n in self.sel:
                c = self.comps[n]
                for h in c.hooks:
                    if h.phase == ph:
                        lst.append((c.elf.sections[h.sec].name, rank[n], h.sec,
                                    n, h))
            lst.sort(key=lambda x: (x[0].encode(), x[1], x[2]))
            out[ph] = [(n, h, self.hook_target(n, h.sec)) for _nm, _r, _s, n, h in lst]
        decs = []
        for n in self.sel:
            c = self.comps[n]
            for d in c.decoders:
                decs.append((c.elf.sections[d.sec].name.encode(), rank[n], d.sec,
                             n, d))
        decs.sort(key=lambda x: (x[0], x[1], x[2]))
        out["decoders"] = [(n, d, self.hook_target(n, d.sec))
                           for _nm, _r, _s, n, d in decs]
        return out

    def link(self):
        self.select()
        hooks = self.phase_hooks()
        comps, opts = self.comps, self.opts
        laid = {}        # (comp, sec) -> _LPiece
        heads, texts = [], []
        for n in self.sel:
            c = comps[n]
            for s in c.elf.sections:
                if s.name == ".daisypack.head":
                    heads.append(self.piece(n, s.index))
        for kind in (".text", ".rodata"):
            for n in self.sel:
                c = comps[n]
                for s in c.elf.sections:
                    if (n, s.index) in self.seen and s.name.startswith(kind) \
                            and s.size:
                        texts.append(self.piece(n, s.index))
        for (n, si) in sorted(self.seen, key=lambda k: (list(self.sel).index(k[0]), k[1])):
            s = comps[n].elf.sections[si]
            if s.flags & SHF_ALLOC and s.size and not (
                    s.name == ".daisypack.head" or s.name.startswith(".text")
                    or s.name.startswith(".rodata")
                    or s.name.startswith(".daisypack.fn.")
                    or s.name.startswith(".daisypack.dec.")):
                raise DaisypackError(f"{n}: section {s.name} is referenced but "
                                     f"the stub layout places only .text*, "
                                     f".rodata* and the hook and decoder sections")

        glue_pieces, labels, aliases, dispatch = [], {}, {}, {}
        tables = []
        if opts.glue:
            glue_pieces, labels, aliases, dispatch = self.gen_glue(hooks)
        else:
            for ph in HOOK_PHASES + ("decoders",):
                tables.append(("label", TABLE_SYMBOLS[ph]))
                for n, h, _tg in hooks[ph]:
                    tables.append(("piece", self.piece(n, h.sec)))
                tables.append(("zero", 4))
                dispatch[ph] = f"table {TABLE_SYMBOLS[ph]} ({len(hooks[ph])})"

        if opts.pack:
            body = _pack_order(texts + glue_pieces, 4 + sum(len(p.data) for p in heads))
        else:
            ntext = sum(1 for p in texts if p.name.startswith(".text"))
            body = texts[:ntext] + glue_pieces + texts[ntext:]
        items = [("piece", p) for p in heads] + [("piece", p) for p in body]
        items += [("align", 4)] + tables + [("align", 4), ("label", "daisypack_end")]

        # assign addresses
        addr, symaddr, placed = 0, {}, []
        pieces = []
        for kind, v in items:
            if kind == "piece":
                addr = align(addr, max(v.align, 1))
                v.addr = addr
                addr += len(v.data)
                laid[v.key] = v
                pieces.append(v)
            elif kind == "align":
                addr = align(addr, v)
            elif kind == "zero":
                pieces.append(_LPiece(("zero", addr), TABLES, "", bytearray(v), 1, [], addr))
                addr += v
            elif kind == "label":
                symaddr[v] = addr
        size = addr
        for name, (key, off, thumb) in labels.items():
            symaddr[name] = laid[key].addr + off | thumb

        def addr_of(tg, where):
            if tg.kind == "abs":
                return 0
            if tg.kind == "sym":
                if tg.ref in aliases:
                    return addr_of(aliases[tg.ref], where)
                if tg.ref not in symaddr:
                    raise DaisypackError(f"{where}: {tg.ref} is not defined")
                return symaddr[tg.ref]
            p = laid.get(tg.ref)
            if p is None:
                raise DaisypackError(f"{where}: refers to {tg.name}, whose "
                                     f"section was not placed")
            return p.addr + tg.off | tg.thumb

        img = bytearray(size)
        for p in pieces:
            img[p.addr:p.addr + len(p.data)] = p.data
        relocs, counts, applied = [], {}, []
        for p in pieces:
            for off, t, tg in p.relocs:
                P = p.addr + off
                where = f"{p.comp}: {p.name}+{off:#x} ({_reloc_name(t)} against {tg.name})"
                S = addr_of(tg, where)
                A = _rel_get(img, P, t)
                if t == R_ARM_ABS32:
                    x = S + A
                elif t == R_ARM_REL32:
                    if tg.kind == "abs":
                        raise DaisypackError(f"{where}: place-relative to a "
                                             f"scratch symbol")
                    x = S + A - P
                elif t in (R_ARM_THM_MOVW_ABS_NC, R_ARM_THM_MOVT_ABS):
                    x = S + A
                else:
                    if tg.kind == "abs":
                        raise DaisypackError(f"{where}: branch to a scratch symbol")
                    if tg.func and not S & 1 and tg.kind == "sec":
                        raise DaisypackError(f"{where}: branch to an ARM-state "
                                             f"function (a stub is Thumb only)")
                    x = (S & ~1) + A - P
                    r = _THUMB_BRANCH[t]
                    if not -r <= x < r:
                        raise DaisypackError(f"{where}: branch offset {x} out "
                                             f"of range")
                    if t == R_ARM_THM_CALL:
                        hw2 = struct.unpack_from("<H", img, P + 2)[0]
                        if not hw2 & 0x1000:     # BLX to a Thumb function: BL
                            struct.pack_into("<H", img, P + 2, hw2 | 0x1000)
                _rel_put(img, P, t, x)
                name = _reloc_name(t)
                counts[name] = counts.get(name, 0) + 1
                applied.append((P, t, tg.name if tg.kind != "sec" else tg.name))
                if t == R_ARM_ABS32 or t in (R_ARM_THM_MOVW_ABS_NC,
                                             R_ARM_THM_MOVT_ABS):
                    sc = tg.ref if tg.kind == "abs" else ""
                    relocs.append(Reloc(P, t, tg.name, sc, (S + A) & 0xFFFFFFFF))
        return self.finish(img, size, pieces, laid, symaddr, aliases, hooks,
                           dispatch, relocs, counts, applied, addr_of)

    def gen_glue(self, hooks):
        """The dispatch functions as straight-line Thumb code. A phase with
        no hooks binds to the `movs r0, #0; bx lr` at the end of dp_decode; a
        phase with one hook binds straight to it (the core's BL lands on the
        hook); a phase with more is push, a BL per hook (an entry hook's
        nonzero return skips the rest: cbnz), pop."""
        pieces, labels, aliases, dispatch = [], {}, {}, {}

        def h16(*v):
            return b"".join(struct.pack("<H", x) for x in v)

        # dp_decode(row r0, work r1): tail-calls the decoder with r0, r1 intact
        code, rel = bytearray(h16(0x7C02)), []        # ldrb r2, [r0, #16]
        meths = []
        for n, d, tg in hooks["decoders"]:
            if not 0 < d.method < 256:
                raise DaisypackError(f"{n}: method {d.method} cannot be dispatched")
            code += h16(0x2A00 | d.method)            # cmp r2, #m
            rel.append((len(code), R_ARM_THM_JUMP19, tg))
            code += h16(0xF000, 0x8000)               # beq.w decoder
            _rel_put(code, len(code) - 4, R_ARM_THM_JUMP19, -4)
            meths.append(f"{d.method}->{tg.name}")
        code += h16(0x2000 | METHOD_FAIL_REASON, 0xB902)  # movs r0, #6; cbnz r2, 1f
        ret0 = len(code)
        code += h16(0x2000, 0x4770)                   # movs r0, #0; 1: bx lr
        key = (GLUE, 0)
        pieces.append(_LPiece(key, GLUE, "dp_decode", code, 2, rel))
        labels["dp_decode"] = (key, 0, 1)
        labels["dp_ret0"] = (key, ret0, 1)
        dispatch["decoders"] = ("generated: " + ", ".join(meths) if meths else
                                "generated: method 0 only")
        for k, ph in enumerate(HOOK_PHASES, 1):
            sym = DISPATCH_SYMBOLS[ph]
            hs = hooks[ph]
            if not hs:
                aliases[sym] = _Tgt("sym", "dp_ret0", 0, 1, True, "dp_ret0")
                dispatch[ph] = "no hooks: bound to dp_decode's return 0"
                continue
            if len(hs) == 1:
                aliases[sym] = hs[0][2]
                dispatch[ph] = f"bound to {hs[0][2].name} (one hook)"
                continue
            code, rel = bytearray(h16(0xB508)), []    # push {r3, lr}
            branches = []
            for i, (n, h, tg) in enumerate(hs):
                rel.append((len(code), R_ARM_THM_CALL, tg))
                code += h16(0xF000, 0xD000)           # bl hook
                _rel_put(code, len(code) - 4, R_ARM_THM_CALL, -4)
                if ph == "entry" and i < len(hs) - 1:
                    branches.append(len(code))
                    code += h16(0xB900)               # cbnz r0, out
            out = len(code)
            code += h16(0xBD08)                       # out: pop {r3, pc}
            for b in branches:
                off = out - (b + 4)
                if not 0 <= off <= 126:
                    raise DaisypackError(f"too many {ph} hooks for the generated "
                                         f"dispatch; use --stub-table")
                struct.pack_into("<H", code, b, 0xB900 | (off >> 6 & 1) << 9 |
                                 (off >> 1 & 0x1F) << 3)
            key = (GLUE, k)
            pieces.append(_LPiece(key, GLUE, sym, code, 2, rel))
            labels[sym] = (key, 0, 1)
            dispatch[ph] = "generated: " + ", ".join(t.name for _n, _h, t in hs)
        return pieces, labels, aliases, dispatch

    def finish(self, img, size, pieces, laid, symaddr, aliases, hooks, dispatch,
               relocs, counts, applied, addr_of):
        comps, opts, req = self.comps, self.opts, self.req
        # parameters
        plist = []
        owner = {}
        for n in self.sel:
            for p in comps[n].keys("params"):
                owner[p] = n
        for p, (v, src) in req.params.items():
            if p not in owner:
                elsewhere = [c.name for c in comps.values() if p in c.keys("params")]
                if elsewhere:
                    raise DaisypackError(f"stub parameter {p} ({src}) belongs to "
                                         f"{elsewhere[0]}, which is not in this "
                                         f"stub")
                have = ", ".join(sorted(owner)) or "none"
                raise DaisypackError(f"unknown stub parameter {p} ({src}); this "
                                     f"stub's parameters: {have}")
            if not (_is_int(v) and 0 <= v <= 0xFFFFFFFF):
                raise DaisypackError(f"stub parameter {p} ({src}): {v!r} is not "
                                     f"a 32-bit unsigned integer")
        for p in sorted(owner, key=lambda p: (list(self.sel).index(owner[p]), p)):
            n = owner[p]
            sym = comps[n].defs.get(p)
            piece = laid.get((n, sym.shndx)) if sym else None
            if piece is None:
                if p in req.params:
                    raise DaisypackError(f"stub parameter {p} of {n} is not used "
                                         f"by the linked code (its section was "
                                         f"dropped), so setting it has no effect")
                continue
            at = piece.addr + sym.value
            if p in req.params:
                v, src = req.params[p]
                struct.pack_into("<I", img, at, v)
            else:
                v, src = struct.unpack_from("<I", img, at)[0], "default"
            plist.append((p, v, src, n))

        # contract checks: head first, entry at 0, end aligned
        head = comps["head"]
        ent = head.defs.get("daisypack_entry")
        if ent is None or laid.get(("head", ent.shndx)) is None or \
                laid[("head", ent.shndx)].addr + (ent.value & ~1) != 0 or \
                not ent.value & 1:
            raise DaisypackError("head: daisypack_entry must be the Thumb "
                                 "function at offset 0")
        _check_head("linked stub", img)

        # sizes
        sizes = {}
        for p in pieces:
            sizes[p.comp] = sizes.get(p.comp, 0) + len(p.data)

        # info: methods, stack, work, id
        decs = [(d.method, n, tg.name) for n, d, tg in hooks["decoders"]]
        methods = {METHOD_IN_PLACE} | {m for m, _n, _f in decs}
        work = [0] * 8
        for m, n, _f in decs:
            if m < 8:
                work[m] = comps[n].num("work")
        core = comps["core"].num("stack")
        if opts.glue:
            frame = 8 if any(p.comp == GLUE and p.name != "dp_decode"
                             for p in pieces) else 0
            fwhy = "generated dispatch " + ("8 (push {r3, lr})" if frame else
                                            "0 (direct or tail calls)")
        else:
            dn = next((n for n in self.sel if comps[n].role == ROLE_DISPATCH), None)
            frame = comps[dn].num("stack") if dn else 0
            fwhy = f"{dn} {frame}"
        others = [(comps[n].num("stack"), n) for n in self.sel
                  if n not in ALWAYS_COMPONENTS and comps[n].role != ROLE_DISPATCH]
        deep, dname = max(others) if others else (0, "none")
        stack = align(core + frame + deep + EXC_FRAME, 8)
        rule = (f"core {core} + {fwhy} + deepest component {deep} ({dname}) + "
                f"exception frame {EXC_FRAME}, rounded up to 8 = {stack}")
        comp_text = ";".join(f"{n}@{comps[n].version}" for n in self.sel)
        ptext = ";".join(f"{p}={v}" for p, v, _s, _n in plist)
        # the id names the composition: a name (the profile's), and a digest
        # of the components, their versions, the parameters and the options;
        # the whole composition is in the output's .daisypack.stub record
        digest = zlib.crc32(f"{comp_text}|{ptext}|{opts.describe()}".encode())
        ident = f"{(req.name or Path(self.lib.name).stem)[:22]}:{digest:08x}"
        bits = 0
        for m in methods:
            bits |= 1 << m
        sinfo = StubSelfInfo(STUB_ABI, methods, stack, work, ident)

        hook_list = {ph: [(tg.name, n, h.order) for n, h, tg in hooks[ph]]
                     for ph in HOOK_PHASES}
        syms = []
        for n in self.sel:
            c = comps[n]
            for sym in c.elf.symtab:
                if not sym.name or sym.type in (STT_SECTION, STT_FILE) or \
                        sym.shndx in (SHN_UNDEF, SHN_ABS) or sym.shndx >= 0xFF00:
                    continue
                p = laid.get((n, sym.shndx))
                if p is not None:
                    syms.append((sym.name, p.addr + sym.value, sym.size, sym.type,
                                 sym.bind))
        for nm, a in symaddr.items():
            syms.append((nm, a, 0, STT_FUNC if a & 1 else STT_NOTYPE, STB_GLOBAL))
        for nm, tg in aliases.items():
            a = addr_of(tg, nm)
            syms.append((nm, a, 0, STT_FUNC, STB_GLOBAL))
        for nm in SCRATCH_SYMBOLS:
            syms.append((nm, 0, 0, STT_NOTYPE, STB_GLOBAL))
        link = LinkedStub(self.lib.path, opts, list(self.sel), dict(self.sel),
                          self.dropped, sizes, hook_list, decs, dispatch, plist,
                          self.unsafe, rule,
                          versions={n: comps[n].version for n in self.sel},
                          leaves=_leaves(comps, self.sel),
                          state=_state(comps, self.sel),
                          launcher_leaves=list(req.launcher_leaves),
                          needs=list(req.handoff_needs),
                          irq=req.irq,
                          relocs=applied, symbols=syms)
        link.record = _stub_record(self.lib, link, sinfo, size)
        st = StubInfo(self.lib.path, True, size, 0, [], bytes(img), size, sinfo,
                      relocs, counts,
                      max([8] + [p.align for p in pieces]), link)
        for nm, a, _sz, ty, bind in sorted(syms, key=lambda s: s[4] == STB_LOCAL):
            st.symbols.setdefault(nm, a)
        return st


def _pack_order(pieces, start):
    """Order sections to waste the least alignment padding: at each step the
    piece needing the least padding at the current address, preferring one
    that leaves the address 4-aligned, then the larger alignment, then the
    input order (so the result is deterministic)."""
    left = list(pieces)
    out = []
    addr = start
    while left:
        best = None
        for i, p in enumerate(left):
            a = max(p.align, 1)
            pad = (-addr) % a
            end = addr + pad + len(p.data)
            key = (pad, end % 4 != 0, -a, i)
            if best is None or key < best[0]:
                best = (key, i)
        p = left.pop(best[1])
        addr = align(addr, max(p.align, 1)) + len(p.data)
        out.append(p)
    return out


def _leaves(comps, names):
    """[(component, leaves text)] for the selected components whose `leaves`
    key says they change state the app inherits; a text that starts with
    "nothing" is left out (design 13.6a: the stub is transparent otherwise)."""
    out = []
    for n in names:
        t = comps[n].meta.get("leaves", "").strip()
        if t and not t.lower().startswith("nothing"):
            out.append((n, t))
    return out


def _state(comps, names):
    """[(component, [tag])] for the selected components that declare `state`
    tags (state the app inherits), in link order."""
    out = []
    for n in names:
        tags = list(dict.fromkeys(comps[n].keys("state")))
        if tags:
            out.append((n, tags))
    return out


def state_providers(state, tags=None):
    """{tag: [component]} from [(component, [tag])], in order; only `tags`
    (a collection) if given."""
    out = {}
    for n, ts in state:
        for t in ts:
            if tags is None or t in tags:
                out.setdefault(t, []).append(n)
    return out


def _stub_record(lib, link, info, size):
    """The key=value text the output ELF carries in .daisypack.stub."""
    lines = ["daisypack-stub-record=1",
             f"library={lib.name}",
             f"library_members_crc32=0x{lib.crc:08X}",
             f"cpu={lib.cpu.text if lib.cpu else 'none'}",
             f"id={info.id}",
             f"options={link.options.describe()}",
             f"size={size}",
             f"stack={info.stack}",
             f"methods={','.join(str(m) for m in sorted(info.methods))}"]
    for n in link.order:
        lines.append(f"component={n} version={lib.comps[n].version} "
                     f"size={link.sizes.get(n, 0)} why={link.why[n]}")
    for n, why in link.dropped:
        lines.append(f"dropped={n} why={why}")
    for n, t in link.leaves:
        lines.append(f"leaves.{n}={t}")
    for n, tags in link.state:
        lines.append(f"state.{n}={', '.join(tags)}")
    lines.append(f"launcher_leaves={', '.join(link.launcher_leaves)}")
    lines.append(f"needs={', '.join(link.needs)}")
    lines.append(f"irq={link.irq}")
    for k in (GLUE, TABLES):
        if link.sizes.get(k):
            lines.append(f"{'generated' if k == GLUE else 'tables'}_size={link.sizes[k]}")
    for ph in HOOK_PHASES:
        lines.append(f"hooks.{ph}=" + ",".join(f"{f}({n} {o})"
                                                for f, n, o in link.hooks[ph]))
        lines.append(f"dispatch.{ph}={link.dispatch[ph]}")
    lines.append("decoders=" + ",".join(f"{m}:{f}({n})" for m, n, f in link.decoders))
    lines.append(f"dispatch.decoders={link.dispatch['decoders']}")
    for p, v, src, n in link.params:
        lines.append(f"param.{p}=0x{v:X} ({v}) source={src} component={n}")
    for u in link.unsafe:
        lines.append(f"unsafe={u}")
    return "\n".join(lines) + "\n"


def link_stub(lib, req, opts=None):
    """Link a stub from `lib` (a Library) as `req` asks: a StubInfo with
    .linked (a LinkedStub) and .symbols set."""
    return _Linker(lib, req, opts or LinkOptions()).link()


def write_stub_elf(path, st):
    """Write a linked stub as a stub ELF (one PT_LOAD at 0, .text with its
    REL relocations, .daisypack.info, .daisypack.stub and a symbol table), so
    read_stub(), pack --stub and daisypack info take it like an ld-built one."""
    link = st.linked
    info = st.info
    bits = 0
    for m in info.methods:
        bits |= 1 << m
    info_blob = struct.pack(INFO_FMT, INFO_MAGIC, STUB_ABI, INFO_SIZE, bits,
                            info.stack, *info.work, info.id.encode()[:32])
    shstr = bytearray(b"\0")

    def sname(s):
        o = len(shstr)
        shstr.extend(s.encode() + b"\0")
        return o
    strtab = bytearray(b"\0")

    def stname(s):
        o = len(strtab)
        strtab.extend(s.encode() + b"\0")
        return o
    # symbols: null, .text section, locals, then globals
    syms = [struct.pack("<IIIBBH", 0, 0, 0, 0, 0, 0),
            struct.pack("<IIIBBH", 0, 0, 0, STT_SECTION, 0, 1)]
    loc = [s for s in link.symbols if s[4] == STB_LOCAL]
    glo = [s for s in link.symbols if s[4] != STB_LOCAL]
    index = {}
    for nm, a, sz, ty, bind in loc + glo:
        shn = SHN_ABS if nm in SCRATCH_SYMBOLS else 1
        index.setdefault(nm, len(syms))
        syms.append(struct.pack("<IIIBBH", stname(nm), a, sz,
                                (bind << 4) | ty, 0, shn))
    rel = bytearray()
    for off, t, nm in link.relocs:
        sidx = index[nm] if nm in SCRATCH_SYMBOLS else 1
        rel += struct.pack("<II", off, sidx << 8 | t)
    secs = [(".text", SHT_PROGBITS, SHF_ALLOC | SHF_EXECINSTR, 0, st.image, 0, 0, st.align, 0),
            (".rel.text", SHT_REL, 0, 0, bytes(rel), 5, 1, 4, 8),
            (".daisypack.info", SHT_PROGBITS, 0, 0, info_blob, 0, 0, 4, 0),
            (STUB_RECORD_SECTION, SHT_PROGBITS, 0, 0, link.record.encode(), 0, 0, 1, 0),
            (".symtab", SHT_SYMTAB, 0, 0, b"".join(syms), 6, 2 + len(loc), 4, 16),
            (".strtab", 3, 0, 0, bytes(strtab), 0, 0, 1, 0)]
    out = bytearray(52 + 32)
    hdrs = [bytes(40)]
    text_off = 0
    for nm, ty, fl, addr, data, link_, inf, al, es in secs:
        pos = align(len(out), max(al, 1))
        out += bytes(pos - len(out))
        if nm == ".text":
            text_off = pos
        out += data
        hdrs.append(struct.pack("<10I", sname(nm), ty, fl, addr, pos, len(data),
                                link_, inf, al, es))
    shst_name = sname(".shstrtab")
    pos = len(out)
    out += shstr
    hdrs.append(struct.pack("<10I", shst_name, 3, 0, 0, pos, len(shstr), 0, 0, 1, 0))
    shoff = align(len(out), 4)
    out += bytes(shoff - len(out))
    out += b"".join(hdrs)
    ehdr = (b"\x7fELF\x01\x01\x01" + bytes(9) +
            struct.pack("<HHIIIIIHHHHHH", 2, EM_ARM, 1, 1, 52, shoff, 0x05000000,
                        52, 32, 1, 40, len(hdrs), len(hdrs) - 1))
    out[0:52] = ehdr
    out[52:84] = struct.pack("<8I", PT_LOAD, text_off, 0, 0, st.size, st.size,
                             PF_R | PF_X, 4)
    write_output(path, bytes(out))


# ---------------------------------------------------------------------------
# Planning

@dataclass
class Row:
    lma: int
    size: int
    method: str
    verify: bool
    names: list
    src: int = 0
    src_size: int = 0
    payload: bytes = None
    crc: int = 0            # CRC-32 of the `size` bytes at lma once loaded
    indices: list = field(default_factory=list)   # input section indices

    @property
    def method_id(self):
        if self.method == "xip":
            return METHOD_IN_PLACE
        if self.method == "zero":
            return METHOD_ZERO
        return COMPRESSORS[self.method][0]


@dataclass
class Layout:
    profile: Profile
    region_start: int
    region_limit: int
    vector_kind: str     # "synthesised" or "patched"
    vector_addr: int
    vector_words: tuple  # (word0 or None, word1)
    vector_note: str
    app_vectors: int
    app_reset: int
    xip_runs: list       # (start, end, [names])
    stub: StubInfo
    stub_start: int
    stub_end: int
    header_addr: int
    table_addr: int
    rows: list
    image_end: int
    reserves: list       # (Reserve)
    host_lines: list
    warnings: list
    startup: list = field(default_factory=list)  # (section, text): app's duty
    scratch: "Scratch" = None
    xip_secs: list = field(default_factory=list)  # Section, stored in place
    packed: "Packed" = None    # assembled image (None while the stub is not built)
    vectors_symbol: str = ""   # the app vectors symbol plan() resolved
    method_note: str = ""      # the default method and where it came from

    @property
    def image_size(self):
        return self.image_end - self.region_start


def _find_range(prof, lo, hi):
    for m in prof.memory.values():
        if m.start <= lo and hi <= m.limit:
            return m
    return None


def _in_ranges(x, ranges):
    return any(lo <= x < hi for lo, hi in ranges)


@dataclass
class Scratch:
    start: int
    end: int             # also the stub's initial SP
    memory: str
    stack: int
    work: int
    work_method: str     # the method that sets the work area ("" if none)
    estimated: bool      # True until the stub's .daisypack.info is read
    shares: list         # (name, why) app areas the scratch overlaps, harmlessly

    @property
    def size(self):
        return self.end - self.start


def _place_scratch(prof, stub, rows, secs, nobits, zero_secs):
    """Place the stub's scratch at the top of the profile's scratch memory.

    The stub is finished before the app's startup runs, so the scratch may
    share RAM the app re-creates for itself (its stack, heap, .bss, and the
    VMA side of VMA != LMA copies), but nothing the stub loads, and nothing
    that must survive into the app.
    """
    if not prof.scratch_memory:
        return None
    mem = prof.memory[prof.scratch_memory]
    if not mem.available:
        raise DaisypackError(f"profile {prof.name} [scratch]: memory {mem.name} is "
                             f"unavailable" + (f": {mem.why}" if mem.why else ""))
    methods = {r.method for r in rows}
    info = stub.info
    if info is not None:
        # The stub's own figures (.daisypack.info), per method id.
        def need(m):
            return info.work[_METHOD_IDS[m]] if _METHOD_IDS[m] < 8 else 0
        stack = info.stack
    else:
        def need(m):
            return SCRATCH_WORK_ESTIMATE.get(m, 0)
        stack = SCRATCH_STACK_ESTIMATE
    work_method = max(sorted(methods), key=need, default="")
    work = need(work_method) if work_method else 0
    if not work:
        work_method = ""
    size = align(stack + work, 8)
    end = mem.limit & ~7
    start = end - size
    if start < mem.start:
        raise DaisypackError(f"stub scratch ({num(size)} B) does not fit in "
                             f"{mem.name}")

    def hit(lo, hi):
        return lo < end and start < hi

    for r in rows:
        if r.method != "xip" and hit(r.lma, r.lma + r.size):
            raise DaisypackError(
                f"stub scratch {hexa(start)} .. {hexa(end)} (top of {mem.name}) "
                f"overlaps the row for {' '.join(r.names)} at {hexa(r.lma)} .. "
                f"{hexa(r.lma + r.size)}: the stub would overwrite what it loads. "
                f"Link those sections clear of the top {num(size)} B of {mem.name}")
    shares = []
    zeroed = {s.name for s in zero_secs}
    for sec in secs:
        if sec.lma != sec.addr and hit(sec.addr, sec.addr + sec.size):
            shares.append((sec.name, "app startup copies it in"))
    for sec in nobits.values():
        if sec.name in zeroed or not hit(sec.addr, sec.addr + sec.size):
            continue
        if sec.name not in SCRATCH_SHAREABLE:
            raise DaisypackError(
                f"stub scratch {hexa(start)} .. {hexa(end)} (top of {mem.name}) "
                f"overlaps NOBITS section {sec.name} ({hexa(sec.addr)} .. "
                f"{hexa(sec.addr + sec.size)}), which may need to survive into the "
                f"app (e.g. .noinit or a hand-off block). Move it, or narrow "
                f"[memory.{mem.name}] limit in the app config below it")
        shares.append((sec.name, "app startup re-creates it"))
    return Scratch(start, end, mem.name, stack, work, work_method,
                   info is None, sorted(shares))


def methods_used(elf, config):
    """The storage method ids the image's rows will use (0 for a verify-only
    in-place row): what the stub linker needs to prune decoders. Raises the
    same config/input errors plan() would."""
    return {_METHOD_IDS[r.method] for r in _plan_rows(elf, config)[4]}


def stub_needs(elf, config):
    """The components the rows' destinations require (a profile's
    [memory.X] requires), as name -> why, in row order. Verify-only rows of
    in-place sections load nothing and need nothing."""
    out = {}
    for r in _plan_rows(elf, config)[4]:
        if r.method == "xip":
            continue
        rng = _find_range(config.profile, r.lma, r.lma + r.size)
        for n in (rng.requires if rng else []):
            out.setdefault(n, f"required by [memory.{rng.name}], which row "
                              f"{' '.join(r.names)} loads into")
    return out


def _plan_rows(elf, config):
    """Classify the sections and build the rows (uncompressed): returns
    (secs, xip, nobits, zero_secs, rows). Needs no stub."""
    prof = config.profile
    secs = loadable_sections(elf)
    names = {s.name for s in elf.sections}
    for sname in config.sections:
        if sname not in names:
            raise DaisypackError(f'config [sections."{sname}"]: no such section in '
                                 f'{elf.path}')

    xip = []       # sections stored in place
    ram_secs = []  # sections that become payload rows
    for sec in secs:
        lo, hi = sec.lma, sec.lma + sec.size
        rng = _find_range(prof, lo, hi)
        if rng is None:
            hint = ""
            for m in prof.memory.values():
                if m.start <= lo < m.start + m.size and hi > m.limit:
                    hint = f" (beyond the usable limit {hexa(m.limit)} of {m.name})"
            raise DaisypackError(
                f"section {sec.name}: load range {hexa(lo)} .. {hexa(hi)} is "
                f"not inside any usable range of profile {prof.name}{hint}")
        if not rng.available:
            raise DaisypackError(
                f"section {sec.name}: load range {hexa(lo)} .. {hexa(hi)} is in "
                f"{rng.name}, which is unavailable in profile {prof.name}"
                + (f": {rng.why}" if rng.why else ""))
        scfg = config.sections.get(sec.name, {})
        if rng.kind == "nv":
            if lo < prof.region_start or hi > prof.region_limit:
                raise DaisypackError(
                    f"section {sec.name}: XIP range {hexa(lo)} .. {hexa(hi)} is "
                    f"outside the output region {hexa(prof.region_start)} .. "
                    f"{hexa(prof.region_limit)}")
            if "method" in scfg:
                raise DaisypackError(
                    f"section {sec.name}: XIP sections are never compressed; "
                    f"remove 'method' from its [sections] entry")
            xip.append(sec)
        else:
            ram_secs.append(sec)

    # Zero-fill rows: NOBITS sections the app config names with zero = true.
    # Opt-in only: C zero-initialises .bss, but sections outside it are the
    # app's own business (e.g. buffers deliberately left uninitialised, or
    # state meant to survive a warm reset). Their "LMA" is the VMA.
    nobits = {s.name: s for s in nobits_sections(elf)}
    zero_secs = []
    for sname, scfg in config.sections.items():
        if not scfg.get("zero"):
            continue
        sec = nobits.get(sname)
        if sec is None:
            raise DaisypackError(
                f"section {sname}: 'zero = true' applies only to allocated "
                f"NOBITS sections (.bss-like); this one has contents or is TLS")
        lo, hi = sec.addr, sec.addr + sec.size
        rng = _find_range(prof, lo, hi)
        if rng is None or rng.kind != "ram":
            raise DaisypackError(
                f"section {sname}: zero range {hexa(lo)} .. {hexa(hi)} is not "
                f"inside any usable RAM range of profile {prof.name}")
        if not rng.available:
            raise DaisypackError(
                f"section {sname}: zero range {hexa(lo)} .. {hexa(hi)} is in "
                f"{rng.name}, which is unavailable in profile {prof.name}"
                + (f": {rng.why}" if rng.why else ""))
        sec.lma = sec.addr
        zero_secs.append(sec)

    # Payload rows: sort, check overlap, merge adjacent same-method rows.
    items = []
    for sec in sorted(ram_secs + zero_secs, key=lambda s: s.lma):
        scfg = config.sections.get(sec.name, {})
        method = ("zero" if scfg.get("zero")
                  else scfg.get("method", config.default_method))
        items.append((sec, method, scfg.get("verify", config.default_verify)))
    rows = []
    prev = None
    for sec, method, verify in items:
        if prev is not None and sec.lma < prev[0].lma + prev[0].size:
            raise DaisypackError(f"sections {prev[0].name} and {sec.name} overlap "
                                 f"at load address {hexa(sec.lma)}")
        prev = (sec, method, verify)
        last = rows[-1] if rows else None
        if (last is not None and last.lma + last.size == sec.lma and
                last.method == method and last.verify == verify):
            last.size += sec.size
            last.names.append(sec.name)
            last.indices.append(sec.index)
            if method != "zero":
                last.payload += elf.section_bytes(sec)
        else:
            data = b"" if method == "zero" else bytes(elf.section_bytes(sec))
            rows.append(Row(sec.lma, sec.size, method, verify, [sec.name], 0, 0,
                            data, indices=[sec.index]))

    # Verify-only rows for XIP sections (explicit per-section verify only;
    # [defaults] verify applies to RAM rows). Their CRC is taken from the
    # assembled image, since a patched vector table changes its bytes.
    for sec in xip:
        if config.sections.get(sec.name, {}).get("verify"):
            rows.append(Row(sec.lma, sec.size, "xip", True, [sec.name], sec.lma,
                            sec.size, indices=[sec.index]))
    rows.sort(key=lambda r: r.lma)
    return secs, xip, nobits, zero_secs, rows


def _app_vector(elf, config, secs):
    """(address, initial SP, reset handler) of the app's vector table."""
    vsym = config.vectors
    if not vsym:
        raise DaisypackError("no app vectors symbol: set [app] vectors or the "
                             "profile's 'vectors'")
    if vsym not in elf.symbols:
        raise DaisypackError(f"app vectors symbol '{vsym}' not found in "
                             f"{elf.path}'s symbol table")
    app_vectors = elf.symbols[vsym]
    vsec = next((s for s in secs if s.addr <= app_vectors and
                 app_vectors + 8 <= s.addr + s.size), None)
    if vsec is None:
        raise DaisypackError(f"app vectors symbol '{vsym}' ({hexa(app_vectors)}) "
                             f"is not inside any loadable section")
    if vsec.lma != vsec.addr:
        raise DaisypackError(
            f"app vector table must have VMA == LMA, but section {vsec.name} "
            f"has VMA {hexa(vsec.addr)} and LMA {hexa(vsec.lma)}")
    voff = vsec.offset + (app_vectors - vsec.addr)
    app_sp, app_reset = struct.unpack_from("<II", elf.data, voff)
    return app_vectors, app_sp, app_reset


def _startup_duties(secs, nobits, zero_secs):
    """What the app's own startup still has to do: the stub only makes bytes
    exist at LMAs (and zero-fills sections opted in), so any VMA != LMA copy,
    and any NOBITS section not opted in, is left to the app. (section, text)."""
    zeroed = {s.name for s in zero_secs}
    startup = []
    for sec in sorted(secs + list(nobits.values()), key=lambda s: s.addr):
        if sec.type == SHT_NOBITS:
            if sec.name not in zeroed:
                startup.append((sec.name, f"nobits {hexa(sec.addr)} .. "
                                f"{hexa(sec.addr + sec.size)}  {num(sec.size)} B   "
                                f"not zeroed by the stub"))
        elif sec.lma != sec.addr:
            startup.append((sec.name, f"copy {hexa(sec.lma)} -> {hexa(sec.addr)}  "
                            f"{num(sec.size)} B   (VMA != LMA)"))
    return startup


NOTHING_TO_LOAD = ("nothing to load: no stub attached; the app is written "
                   "unchanged")


@dataclass
class UnchangedLayout:
    """The result of planning an image with no rows: no stub, no header, no
    vector patch. The output is the input, byte for byte."""
    profile: Profile
    region_start: int
    region_limit: int
    app_vectors: int
    app_sp: int
    app_reset: int
    xip_runs: list
    image_end: int
    reserves: list
    host_lines: list
    startup: list
    warnings: list


def plan_unchanged(elf, config):
    """Plan an image whose row list is empty. Every check that applies to the
    app still runs: section ranges and region fit (in _plan_rows), the app
    vector, host acceptance rules on the unpatched vector, and reserves."""
    prof = config.profile
    secs, xip, nobits, zero_secs, rows = _plan_rows(elf, config)
    if rows:
        raise DaisypackError("plan_unchanged: the image has rows")
    app_vectors, app_sp, app_reset = _app_vector(elf, config, secs)
    rs = prof.region_start
    if app_vectors != rs or not any(s.lma <= rs < s.lma + s.size for s in xip):
        raise DaisypackError(
            f"nothing to load, so no stub is attached and the app's own vector "
            f"table must sit at the output region base {hexa(rs)}; "
            f"{config.vectors} is at {hexa(app_vectors)}")
    runs = []
    for sec in sorted(xip, key=lambda s: s.lma):
        if runs and runs[-1][1] == sec.lma:
            runs[-1][1] = sec.lma + sec.size
            runs[-1][2].append(sec.name)
        else:
            runs.append([sec.lma, sec.lma + sec.size, [sec.name]])
    image_end = max(r[1] for r in runs)
    if image_end > prof.region_limit:
        raise DaisypackError(
            f"image end {hexa(image_end)} exceeds region limit "
            f"{hexa(prof.region_limit)} by {num(image_end - prof.region_limit)} B")
    for r in config.reserves:
        if r.start < image_end and rs < r.end:
            raise DaisypackError(
                f"reserve '{r.name}' {hexa(r.start)} .. {hexa(r.end)} intersects "
                f"the image {hexa(rs)} .. {hexa(image_end)}")
    host = []
    if not prof.sp_reject and not prof.entry_accept:
        host.append("no acceptance rules in this profile")
    else:
        if prof.entry_accept:
            if not _in_ranges(app_reset & ~1, prof.entry_accept):
                raise DaisypackError(f"host rules: the app's reset entry "
                                     f"{hexa(app_reset)} is not in any accepted "
                                     f"range")
            host.append(f"entry {hexa(app_reset)} accepted")
        else:
            host.append("entry unchecked (no rule)")
        if prof.sp_reject:
            if _in_ranges(app_sp, prof.sp_reject):
                raise DaisypackError(f"host rules: initial SP {hexa(app_sp)} is in "
                                     f"a rejected range")
            host.append(f"sp {hexa(app_sp)} accepted")
        else:
            host.append("sp unchecked (no rule)")
    return UnchangedLayout(prof, rs, prof.region_limit, app_vectors, app_sp,
                           app_reset, [tuple(r) for r in runs], image_end,
                           config.reserves, host,
                           _startup_duties(secs, nobits, zero_secs), [])


def format_unchanged_report(lay):
    prof = lay.profile
    out = [f"region     {hexa(lay.region_start)} .. {hexa(lay.region_limit)}"
           f"   (profile {prof.name})",
           f"vector     {hexa(lay.app_vectors)} .. {hexa(lay.app_vectors + 8)}"
           f"   the app's own, unpatched: sp {hexa(lay.app_sp)}, "
           f"reset {hexa(lay.app_reset)}"]
    for start, end, names in lay.xip_runs:
        out.append(f"app XIP    {hexa(start)} .. {hexa(end)}   {' '.join(names)}")
    out.append(f"stub       none   {NOTHING_TO_LOAD}")
    comps = ", ".join(prof.components) or "none"
    out.append(f"note       an app that relies on the stub's hand-off side effects "
               f"(profile components: {comps}) must not expect them when no stub "
               f"is attached")
    size = lay.image_end - lay.region_start
    out.append(f"end        {hexa(lay.image_end)}   used {num(size)} / "
               f"{num(lay.region_limit - lay.region_start)}   slack "
               f"{num(lay.region_limit - lay.image_end)}")
    out.append(f"image      {hexa(lay.region_start)} .. {hexa(lay.image_end)}   "
               f"{num(size)} B, as linked; no header, no CRCs")
    for r in lay.reserves:
        out.append(f"reserved   {r.name} {hexa(r.start)} .. {hexa(r.end)}   clear")
    out.append("host       " + "; ".join(lay.host_lines))
    if lay.startup:
        w = max(len(n) for n, _ in lay.startup)
        for name, text in lay.startup:
            out.append(f"left to app {name:<{w}}  {text}")
    return "\n".join(out) + "\n"


def plan(elf, config, stub):
    prof = config.profile
    secs, xip, nobits, zero_secs, rows = _plan_rows(elf, config)

    # Every row's method must be one the stub decodes (design 6). Checked
    # before compressing, so a mismatch fails fast.
    if stub.info is not None:
        for r in rows:
            if _METHOD_IDS[r.method] not in stub.info.methods:
                have = ", ".join(sorted(k for k, v in _METHOD_IDS.items()
                                        if v in stub.info.methods))
                raise DaisypackError(
                    f"{' '.join(r.names)}: method {r.method} is not decoded by "
                    f"stub {stub.path.name} (it has: {have}); choose another "
                    f"method or a profile whose stub includes it")

    scratch = _place_scratch(prof, stub, rows, secs, nobits, zero_secs)

    # Entry vector (design 5.1).
    vsym = config.vectors
    app_vectors, app_sp, app_reset = _app_vector(elf, config, secs)

    rs = prof.region_start
    covers = any(s.lma <= rs < s.lma + s.size for s in xip)
    warnings = list(stub.warnings)
    stub_entry_rel = stub.entry_off
    if not covers:
        if any(s.lma < rs + 8 for s in xip):
            raise DaisypackError("app XIP content overlaps the synthesised "
                                 f"entry vector at {hexa(rs)}")
        kind, vend = "synthesised", rs + 8
        if scratch:
            word0 = scratch.end
            note = f"synthesised: sp {hexa(word0)} (scratch top), entry stub"
        else:
            word0 = None
            note = "synthesised: sp <unknown: profile declares no [scratch]>, entry stub"
    elif app_vectors == rs:
        kind, vend = "patched", rs + 8
        word0 = app_sp
        note = "patched: app vector table, word 1 -> stub"
    else:
        raise DaisypackError(
            f"output region base {hexa(rs)} holds app content, but it is not "
            f"the app vector table ({vsym} is at {hexa(app_vectors)})")

    # What the app's own startup still has to do: the stub only makes bytes
    # exist at LMAs (and zero-fills sections opted in), so any VMA != LMA
    # copy, and any NOBITS section not opted in, is left to the app.
    startup = _startup_duties(secs, nobits, zero_secs)

    # Compress last, so every cheap config/input check above fails first.
    # Row CRCs (design 5.3) come from the uncompressed bytes.
    for row in rows:
        if row.method == "zero":
            row.crc = _crc_zeros(row.size)
        if row.method in ("xip", "zero"):
            continue
        row.crc = zlib.crc32(row.payload)
        row.payload = COMPRESSORS[row.method][1](row.payload)
        row.src_size = len(row.payload)

    # XIP runs, for the report.
    runs = []
    for sec in sorted(xip, key=lambda s: s.lma):
        if runs and runs[-1][1] == sec.lma:
            runs[-1][1] = sec.lma + sec.size
            runs[-1][2].append(sec.name)
        else:
            runs.append([sec.lma, sec.lma + sec.size, [sec.name]])
    xip_end = max((r[1] for r in runs), default=rs)
    cursor = max(vend if kind == "synthesised" else rs, xip_end)

    stub_start = align(cursor, stub.align)
    stub_end = stub_start + stub.size
    header_addr = align(stub_end, 4)  # == stub_end for a real stub
    if stub.present and scratch is None and any(r.scratch for r in stub.relocs):
        raise DaisypackError(f"stub {stub.path.name} needs scratch RAM, but "
                             f"profile {prof.name} declares no [scratch]")
    table_addr = header_addr + HEADER_SIZE
    pos = table_addr + ROW_SIZE * len(rows)
    for row in rows:
        if row.method in ("xip", "zero"):
            continue
        pos = align(pos, 4)
        row.src = pos
        pos += row.src_size
    image_end = pos
    if image_end > prof.region_limit:
        raise DaisypackError(
            f"image end {hexa(image_end)} exceeds region limit "
            f"{hexa(prof.region_limit)} by {num(image_end - prof.region_limit)} B")

    for r in config.reserves:
        if r.start < image_end and rs < r.end:
            raise DaisypackError(
                f"reserve '{r.name}' {hexa(r.start)} .. {hexa(r.end)} intersects "
                f"the image {hexa(rs)} .. {hexa(image_end)}")

    # Host acceptance rules.
    entry = (stub_start + stub_entry_rel) | 1
    host = []
    if not prof.sp_reject and not prof.entry_accept:
        host.append("no acceptance rules in this profile")
    else:
        if prof.entry_accept:
            if not _in_ranges(entry & ~1, prof.entry_accept):
                raise DaisypackError(f"host rules: entry {hexa(entry)} is not in "
                                     f"any accepted range")
            host.append(f"entry {hexa(entry)} accepted")
        else:
            host.append("entry unchecked (no rule)")
        if word0 is None:
            host.append("sp unchecked (no stub scratch declared)")
        elif prof.sp_reject:
            if _in_ranges(word0, prof.sp_reject):
                raise DaisypackError(f"host rules: initial SP {hexa(word0)} is in a "
                                     f"rejected range")
            host.append(f"sp {hexa(word0)} accepted")
        else:
            host.append("sp unchecked (no rule)")

    lay = Layout(prof, rs, prof.region_limit, kind, rs, (word0, entry), note,
                 app_vectors, app_reset, [tuple(r) for r in runs], stub,
                 stub_start, stub_end, header_addr, table_addr, rows, image_end,
                 config.reserves, host, warnings, startup, scratch,
                 sorted(xip, key=lambda s: s.lma), vectors_symbol=vsym,
                 method_note=f"{config.default_method} ({config.method_source})")
    # Assemble now (dry run too): CRCs and fill go in the report, and a dry
    # run must fail exactly where a real one would.
    lay.packed = assemble(elf, lay)
    return lay


# ---------------------------------------------------------------------------
# Image assembly (design 5, 5.3)

FILL_BYTE = 0xFF
VECTOR_SECTION = ".daisypack.vector"
FILL_SECTION = ".daisypack.fill"
MAIN_SECTION = ".daisypack"
SHF_EXECINSTR = 4
PF_X, PF_W, PF_R = 1, 2, 4


def _crc_zeros(n):
    crc = 0
    z = bytes(min(n, 1 << 16))
    while n:
        k = min(n, len(z))
        crc = zlib.crc32(memoryview(z)[:k], crc)
        n -= k
    return crc


@dataclass
class Piece:
    """A run of the image span, for the output's sections and segments."""
    start: int
    end: int
    kind: str          # "xip", "vector", "fill", "daisypack"
    sec: Section = None
    pflags: int = PF_R

    @property
    def delta(self):   # VMA - LMA (nonzero only for XIP sections linked AT>)
        return self.sec.addr - self.sec.lma if self.sec is not None else 0


@dataclass
class Packed:
    """The assembled image: the bytes of [region base, image end)."""
    base: int
    data: bytes
    pieces: list       # Piece, tiling the span in address order
    fill: int          # 0xFF bytes in no input section and none of ours
    image_crc: int
    table_crc: int

    @property
    def size(self):
        return len(self.data)


def _pflags(sec):
    return (PF_R | (PF_X if sec.flags & SHF_EXECINSTR else 0)
            | (PF_W if sec.flags & SHF_WRITE else 0))


def assemble(elf, lay):
    """Lay out the image bytes, fill the gaps with 0xFF, and compute the
    row, image and table CRCs. None if the stub is not built (dry run)."""
    st = lay.stub
    if not st.present:
        return None
    rs = lay.region_start
    n = lay.image_end - rs
    img = bytearray([FILL_BYTE]) * n
    owned = []        # (start, end, what): bytes something put there

    def put(addr, data, what):
        o = addr - rs
        if o < 0 or o + len(data) > n:
            raise DaisypackError(f"{what} {hexa(addr)} .. "
                                 f"{hexa(addr + len(data))} lies outside the "
                                 f"image {hexa(rs)} .. {hexa(lay.image_end)}")
        img[o:o + len(data)] = data
        if data:
            owned.append((addr, addr + len(data), what))

    word0, word1 = lay.vector_words
    pieces = []
    if lay.vector_kind == "synthesised":
        if word0 is None:
            raise DaisypackError(f"synthesised vector needs an initial SP, but "
                                 f"profile {lay.profile.name} declares no "
                                 f"[scratch]")
        put(rs, struct.pack("<II", word0, word1), "entry vector")
        pieces.append(Piece(rs, rs + 8, "vector"))
    for sec in lay.xip_secs:
        put(sec.lma, elf.section_bytes(sec), f"section {sec.name}")
        pieces.append(Piece(sec.lma, sec.lma + sec.size, "xip", sec, _pflags(sec)))
    if lay.vector_kind == "patched":
        struct.pack_into("<I", img, lay.vector_addr - rs + 4, word1)

    sc = lay.scratch
    scratch = ({} if sc is None else
               {"daisypack_stack_top": sc.end, "daisypack_work": sc.start})
    put(lay.stub_start, rebase_stub(st, lay.stub_start, scratch), "stub")
    for r in lay.rows:
        if r.method == "xip":
            o = r.lma - rs
            r.crc = zlib.crc32(img[o:o + r.size])
    table = b"".join(struct.pack(ROW_FMT, r.lma, r.size, r.src, r.src_size,
                                 r.method_id, ROW_FLAG_VERIFY if r.verify else 0,
                                 0, r.crc) for r in lay.rows)

    def header(image_crc, table_crc):
        return struct.pack(HEADER_FMT, MAGIC, FORMAT_VERSION, HEADER_SIZE,
                           lay.app_vectors, lay.app_reset, 0, len(lay.rows),
                           ROW_SIZE, n, image_crc, table_crc)

    put(lay.header_addr, header(0, 0), "header")
    put(lay.table_addr, table, "segment table")
    for r in lay.rows:
        if r.method not in ("xip", "zero"):
            put(r.src, r.payload, f"payload {' '.join(r.names)}")
    pieces.append(Piece(lay.stub_start, lay.image_end, "daisypack",
                        pflags=PF_R | PF_X))

    owned.sort()
    for (a0, a1, w0), (b0, _b1, w1) in zip(owned, owned[1:]):
        if b0 < a1:
            raise DaisypackError(f"{w1} at {hexa(b0)} overlaps {w0} "
                                 f"({hexa(a0)} .. {hexa(a1)})")
    fill = n - sum(e - s for s, e, _ in owned)

    # Gaps outside .daisypack become fill pieces (pads inside it are its own).
    pieces.sort(key=lambda p: p.start)
    tiled = []
    pos = rs
    for p in pieces:
        if p.start > pos:
            tiled.append(Piece(pos, p.start, "fill"))
        tiled.append(p)
        pos = p.end
    assert pos == lay.image_end

    # CRCs in the order of design 5.3: image (both fields 0), then table.
    image_crc = zlib.crc32(img)
    table_crc = zlib.crc32(table, zlib.crc32(header(image_crc, 0)))
    o = lay.header_addr - rs
    img[o:o + HEADER_SIZE] = header(image_crc, table_crc)
    return Packed(rs, bytes(img), tiled, fill, image_crc, table_crc)


# ---------------------------------------------------------------------------
# Output ELF (design 4.4)

def _segments(pk):
    """PT_LOADs from the image pieces: contiguous runs with one VMA - LMA."""
    segs = []
    for p in pk.pieces:
        if p.end == p.start:
            continue
        last = segs[-1] if segs else None
        if last and last[1] == p.start and last[2] == p.delta:
            last[1] = p.end
            last[3] |= p.pflags
        else:
            segs.append([p.start, p.end, p.delta, p.pflags])
    return segs


SRC_SECTION = ".daisypack.src"
SRC_VERSION = 1
FILE_PHASE = 0x10000     # the loadable area's file offset is kept modulo this
# Record values are printable ASCII with no space, '%', '=' or ',': any other
# byte (of a section or symbol name, which ELF allows to be any bytes but NUL)
# is written %XX, upper-case hex. esc/unesc round-trip every byte string.
_ESC_KEEP = frozenset(range(0x21, 0x7F)) - frozenset(b"%=,")
_HEX = "0123456789ABCDEFabcdef"


def esc(b):
    return "".join(chr(c) if c in _ESC_KEEP else f"%{c:02X}" for c in bytes(b))


def unesc(s):
    out = bytearray()
    i = 0
    while i < len(s):
        c = s[i]
        if c == "%":
            h = s[i + 1:i + 3]
            if len(h) != 2 or not all(ch in _HEX for ch in h):
                raise DaisypackError(f"bad escape in {s!r} at {i}")
            out.append(int(h, 16))
            i += 3
        elif ord(c) in _ESC_KEEP:
            out.append(ord(c))
            i += 1
        else:
            raise DaisypackError(f"unescaped character {c!r} in {s!r}")
    return bytes(out)


def _name_bytes(shstr, off):
    end = shstr.find(b"\0", off)
    return bytes(shstr[off:end if end >= 0 else len(shstr)])


def _src_record(elf, lay, raw, rawph, shstr, e_shstrndx):
    """The key=value text of .daisypack.src: what unpack needs to rebuild an
    input that packs to the same bytes, and nothing the packer does not read.
    `raw` and `rawph` are the input's section and program headers, unmodified;
    `shstr` its section name table."""
    secs = loadable_sections(elf)
    offs = [s.offset for s in secs] + [ph[1] for ph in rawph if ph[4]]
    base = min(offs) if offs else 0
    lines = [f"src_version={SRC_VERSION}",
             f"entry=0x{elf.entry:X}",
             f"shnum={len(raw)}",
             f"shstrtab_size={raw[e_shstrndx][5]}",
             f"file_phase=0x{base % FILE_PHASE:X}",
             f"vectors={esc(lay.vectors_symbol.encode())} "
             f"value=0x{lay.app_vectors:X}"]
    if lay.vector_kind == "patched":
        lines.append(f"vector_patch=0x{lay.vector_addr + 4:X} "
                     f"orig=0x{lay.app_reset:X}")
    for k, (t, off, va, pa, fsz, msz, fl, al) in enumerate(rawph):
        lines.append(f"phdr={k} type=0x{t:X} off=0x{off - base if fsz else 0:X} "
                     f"vaddr=0x{va:X} paddr=0x{pa:X} filesz=0x{fsz:X} "
                     f"memsz=0x{msz:X} flags=0x{fl:X} align=0x{al:X}")
    src = {s.index: "xip" for s in lay.xip_secs}
    for k, r in enumerate(lay.rows):
        if r.method != "xip":
            for i in r.indices:
                src[i] = f"row.{k}"
    for s in sorted(secs + nobits_sections(elf), key=lambda s: s.index):
        r = raw[s.index]
        ln = (f"section={s.index} name={esc(_name_bytes(shstr, r[0]))} "
              f"type=0x{r[1]:X} flags=0x{r[2]:X} vma=0x{r[3]:X} size=0x{r[5]:X} "
              f"align=0x{r[8]:X}")
        if r[1] == SHT_NOBITS:
            ln += f" from={src.get(s.index, 'app')}"
        else:
            ln += f" lma=0x{s.lma:X} off=0x{s.offset - base:X} from={src[s.index]}"
        lines.append(ln)
    return "\n".join(lines) + "\n"


def build_output(elf, lay):
    """The output ELF's bytes: a fresh header, program headers and file
    layout. Input sections keep their order and indices; .daisypack (and the
    vector and fill sections, if any) are appended, then the non-loaded
    .daisypack.stub (a linked stub's record) and .daisypack.src (provenance,
    for unpack)."""
    pk = lay.packed
    d = elf.data
    (e_type, e_machine, e_version, _entry, e_phoff, e_shoff, e_flags, _ehsize,
     e_phentsize, e_phnum, e_shentsize, e_shnum, e_shstrndx) = struct.unpack_from(
        "<HHIIIIIHHHHHH", d, 16)
    if not 0 < e_shstrndx < e_shnum:
        raise DaisypackError(f"{elf.path}: no section name table")
    raw = [list(struct.unpack_from("<10I", d, e_shoff + i * e_shentsize))
           for i in range(e_shnum)]
    rawph = [struct.unpack_from("<8I", d, e_phoff + i * e_phentsize)
             for i in range(e_phnum)]
    rs = pk.base
    provenance = _src_record(elf, lay, raw, rawph,
                             elf.section_bytes(elf.sections[e_shstrndx]),
                             e_shstrndx).encode("ascii")

    # New sections, in address order; .daisypack last.
    shstr = bytearray(elf.section_bytes(elf.sections[e_shstrndx]))
    if not shstr.endswith(b"\0"):
        shstr += b"\0"
    name_off = {}

    def add_name(nm):
        if nm not in name_off:
            name_off[nm] = len(shstr)
            shstr.extend(nm.encode() + b"\0")
        return name_off[nm]

    new = []   # (raw header, piece)
    n_fill = 0  # fill sections are numbered in address order: .daisypack.fill.0, ...
    for p in pk.pieces:
        if p.kind == "vector":
            new.append(([add_name(VECTOR_SECTION), SHT_PROGBITS, SHF_ALLOC,
                         p.start, 0, p.end - p.start, 0, 0, 4, 0], p))
        elif p.kind == "fill":
            new.append(([add_name(f"{FILL_SECTION}.{n_fill}"), SHT_PROGBITS,
                         SHF_ALLOC, p.start, 0, p.end - p.start, 0, 0, 1, 0], p))
            n_fill += 1
    dp_piece = next(p for p in pk.pieces if p.kind == "daisypack")
    new.append(([add_name(MAIN_SECTION), SHT_PROGBITS, SHF_ALLOC | SHF_EXECINSTR,
                 dp_piece.start, 0, dp_piece.end - dp_piece.start, 0, 0,
                 lay.stub.align, 0], dp_piece))
    # A stub linked from a library: its record, in a non-loaded section.
    record = (lay.stub.linked.record.encode()
              if lay.stub.linked is not None else None)
    rec_name = add_name(STUB_RECORD_SECTION) if record is not None else 0
    src_name = add_name(SRC_SECTION)

    # RAM-LMA sections now carried as payloads: NOBITS, same addr/size/flags.
    to_nobits = {i for r in lay.rows if r.method in COMPRESSORS for i in r.indices}
    for i in to_nobits:
        raw[i][1] = SHT_NOBITS
    in_image = {s.index for s in lay.xip_secs}

    # Program headers: PT_LOADs rebuilt from the image; other kinds carried
    # over while every section they cover still has bytes in the output.
    segs = _segments(pk)
    carried = []
    for ph in rawph:
        if ph[0] == PT_LOAD:
            continue
        if ph[4] == 0:
            carried.append((ph, None))
            continue
        cov = [s for s in elf.sections if s.type not in (SHT_NULL, SHT_NOBITS)
               and s.size and ph[1] <= s.offset and s.offset + s.size <= ph[1] + ph[4]]
        if cov and not any(s.index in to_nobits for s in cov):
            carried.append((ph, cov))
    phnum = len(segs) + len(carried)

    # File layout: headers, the image, then the other sections in index order.
    # (offset == address modulo 16, so every segment can claim 16-byte p_align)
    blob_off = align(52 + 32 * phnum, 16) + rs % 16
    out = bytearray(blob_off)
    out += pk.data
    pos = len(out)
    newoff = {}
    for i, r in enumerate(raw):
        if i == 0:
            continue
        if i in in_image:
            sec = elf.sections[i]
            newoff[i] = blob_off + (sec.lma - rs)
            continue
        if i == e_shstrndx:
            content = bytes(shstr)
        elif r[1] == SHT_NOBITS or r[1] == SHT_NULL:
            content = None
        else:
            content = d[r[4]:r[4] + r[5]]
        if content is None:
            newoff[i] = pos
            continue
        pos = align(pos, max(r[8], 1))
        out += bytes(pos - len(out))
        newoff[i] = pos
        out += content
        pos = len(out)
    for i, r in enumerate(raw):
        if i:
            r[4] = newoff[i]
            if i == e_shstrndx:
                r[5] = len(shstr)
    for r, p in new:
        r[4] = blob_off + (p.start - rs)
    extra = []
    if record is not None:
        extra.append([rec_name, SHT_PROGBITS, 0, 0, pos, len(record), 0, 0, 1, 0])
        out += record
        pos = len(out)
    extra.append([src_name, SHT_PROGBITS, 0, 0, pos, len(provenance), 0, 0, 1, 0])
    out += provenance
    pos = len(out)
    shoff = align(pos, 4)
    out += bytes(shoff - len(out))
    for r in raw + [r for r, _ in new] + extra:
        out += struct.pack("<10I", *r)

    # Program headers.
    phdrs = []
    for lo, hi, delta, fl in segs:
        off = blob_off + (lo - rs)
        va = (lo + delta) & 0xFFFFFFFF
        a = 16
        while (off - va) % a:
            a //= 2
        phdrs.append(struct.pack("<8I", PT_LOAD, off, va, lo, hi - lo, hi - lo,
                                 fl, a))
    for ph, cov in carried:
        ph = list(ph)
        if cov is None:
            ph[1] = 0
        else:
            moved = {newoff[s.index] - s.offset for s in cov}
            if len(moved) != 1:
                continue
            ph[1] += moved.pop()
        phdrs.append(struct.pack("<8I", *ph))
    phnum = len(phdrs)

    ehdr = d[:16] + struct.pack("<HHIIIIIHHHHHH", e_type, e_machine, e_version,
                                lay.vector_words[1], 52, shoff, e_flags, 52, 32,
                                phnum, 40, len(raw) + len(new) + len(extra),
                                e_shstrndx)
    out[0:52] = ehdr
    out[52:52 + 32 * phnum] = b"".join(phdrs)
    return bytes(out)


def write_output(path, data):
    path = str(path)
    tmp = path + ".tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except OSError as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise DaisypackError(f"cannot write {path}: {e.strerror or e}") from None


# ---------------------------------------------------------------------------
# Report

def format_handoff(lk):
    """Report lines for the state the app inherits (design 13.6a): what the
    stub sets for any app, how it differs from the launcher, what comes from
    the launcher, and where each need is met."""
    def items(tags, by, also=False):
        parts = []
        for t in tags:
            ns = by.get(t, [])
            if not ns:
                parts.append(t)
            elif also:
                parts.append(f"{t} (also {', '.join(ns)})")
            else:
                parts.append(f"{t} ({', '.join(ns)})")
        return ", ".join(parts) or "none"
    always = state_providers([(n, ts) for n, ts in lk.state
                              if n in ALWAYS_COMPONENTS])
    other = state_providers([(n, ts) for n, ts in lk.state
                             if n not in ALWAYS_COMPONENTS])
    differs = {t: ns for t, ns in other.items() if t not in lk.launcher_leaves}
    every = state_providers(lk.state)
    out = [f"  state    set for the app: {items(always, always)}",
           f"  state    differs from launcher: {items(differs, differs)}",
           f"  state    from launcher: "
           f"{items(lk.launcher_leaves, every, also=True)}"]
    for t in lk.needs:
        who = "launcher" if t in lk.launcher_leaves else \
            ", ".join(every.get(t, [])) or "none"
        out.append(f"  needs    {t}: {who}")
    if not lk.needs:
        out.append("  needs    none")
    return out


def format_irq(lk):
    """The report line for the interrupt policy (design 13.6): the policy,
    and what the stub does about the launcher's interrupt sources."""
    if IRQ_QUIESCE_COMP not in lk.order:
        return ["  irq      restore: PRIMASK as the launcher left it; "
                "interrupt sources untouched"]
    who = (f"quiesce ({IRQ_QUIESCE_COMP})" if lk.irq == "quiesce" else
           f"{lk.irq}, but {IRQ_QUIESCE_COMP} added")
    return [f"  irq      {who}: SysTick stopped, NVIC lines disabled and "
            f"cleared; PRIMASK as the launcher left it"]


def format_link(st):
    """Report lines for a stub linked from a library: what is in it and why,
    sizes, parameters, hook order and dispatch, and loud warnings."""
    lk = st.linked
    out = [f"  linked   {lk.library.name}: {lk.options.describe()}"]
    w = max(len(n) for n in lk.order + [GLUE, TABLES])
    for n in lk.order:
        out.append(f"  comp     {n:<{w}} v{lk.versions[n]:<3}"
                   f"{num(lk.sizes.get(n, 0)):>6} B  {lk.why[n]}")
    for k in (GLUE, TABLES):
        if lk.sizes.get(k):
            out.append(f"  comp     {k:<{w}}     {num(lk.sizes[k]):>6} B  "
                       + ("dispatch code made by the linker" if k == GLUE
                          else "table terminators"))
    for n, why in lk.dropped:
        out.append(f"  dropped  {n}: {why}")
    for n, t in lk.leaves:
        # a fail component's "does not return: ..." is the failure path,
        # where the app never runs; label it so it is not read as app state
        tag = ("on fail" if t.lower().startswith("does not return")
               else "leaves")
        out.append(f"  {tag:<8} {n:<{w}}  {t}")
    out += format_handoff(lk)
    out += format_irq(lk)
    for ph in HOOK_PHASES:
        hs = ", ".join(f"{f} ({n} {o})" for f, n, o in lk.hooks[ph]) or "none"
        out.append(f"  {ph:<8} {hs}; {lk.dispatch[ph]}")
    ds = ", ".join(f"{m} {f} ({n})" for m, n, f in lk.decoders) or "none"
    out.append(f"  decoders {ds}; {lk.dispatch['decoders']}")
    for p, v, src, n in lk.params:
        out.append(f"  param    {p} = 0x{v:X} ({v})  {src}, {n}")
    out.append(f"  stack    {lk.stack_rule}")
    for u in lk.unsafe:
        out.append(f"  WARNING  {u}")
    return out


def format_report(lay):
    prof = lay.profile
    out = []
    out.append(f"region     {hexa(lay.region_start)} .. {hexa(lay.region_limit)}"
               f"   (profile {prof.name})")
    if prof.origin:
        out.append(f"profile    {prof.name} from {prof.origin}")
    if lay.method_note:
        out.append(f"method     {lay.method_note}")
    out.append(f"vector    {hexa(lay.vector_addr)} .. {hexa(lay.vector_addr + 8)}"
               f"   {lay.vector_note}")
    for start, end, names in lay.xip_runs:
        out.append(f"app XIP    {hexa(start)} .. {hexa(end)}   {' '.join(names)}")
    st = lay.stub
    if st.present and st.info is not None:
        meth = ", ".join(sorted(k for k, v in _METHOD_IDS.items()
                                if v in st.info.methods))
        sdesc = (f"{st.path.name} ({num(st.size)} B, '{st.info.id}', "
                 f"ABI {st.info.abi}; decodes {meth})")
    elif st.present:
        sdesc = f"{st.path.name} ({num(st.size)} B)"
    else:
        sdesc = (f"(not built: {st.path}; assumed {num(st.size)} B; "
                 f"methods unchecked)")
    out.append(f"stub       {hexa(lay.stub_start)} .. {hexa(lay.stub_end)}   {sdesc}")
    if st.cpu_note:
        out.append("  " + st.cpu_note)
    if st.linked is not None:
        out += format_link(st)
    elif prof.needs:
        out.append("  needs    not checked: stub not linked from a component "
                   "library")
    nverify = sum(1 for r in lay.rows if r.method == "xip")
    extra = f" ({nverify} verify-only)" if nverify else ""
    sc = lay.scratch
    if sc is None:
        out.append("scratch    none declared by the profile; stub SP unknown")
    else:
        work = (f" + {sc.work_method} work {num(sc.work)} B" if sc.work_method
                else " (no decoder work area)")
        est = " (estimate; stub info not read yet)" if sc.estimated else ""
        out.append(f"scratch    {hexa(sc.start)} .. {hexa(sc.end)}   top of "
                   f"{sc.memory}, {num(sc.size)} B: stack {num(sc.stack)} B"
                   f"{work}{est}")
        for name, why in sc.shares:
            out.append(f"           shares {name} ({why}; the stub is done first)")
    out.append(f"header     {hexa(lay.header_addr)} .. {hexa(lay.table_addr + ROW_SIZE * len(lay.rows))}"
               f"   {len(lay.rows)} row{'s' if len(lay.rows) != 1 else ''}{extra}")
    for r in lay.rows:
        if r.method in ("xip", "zero"):
            continue
        out.append(f"payload    {hexa(r.src)} .. {hexa(r.src + r.src_size)}   "
                   f"{' '.join(r.names)} -> {hexa(r.lma)} {r.method} "
                   f"{num(r.size)} -> {num(r.src_size)}")
    for r in lay.rows:
        if r.method == "zero":
            out.append(f"zero       {hexa(r.lma)} .. {hexa(r.lma + r.size)}   "
                       f"{' '.join(r.names)}  {num(r.size)} B (stub zero-fills)")
    total = lay.region_limit - lay.region_start
    out.append(f"end        {hexa(lay.image_end)}   used {num(lay.image_size)} / "
               f"{num(total)}   slack {num(lay.region_limit - lay.image_end)}")
    pk = lay.packed
    if pk is None:
        out.append(f"image      {hexa(lay.region_start)} .. {hexa(lay.image_end)}   "
                   f"{num(lay.image_size)} B; CRCs not computed (stub not built)")
    else:
        out.append(f"image      {hexa(pk.base)} .. {hexa(pk.base + pk.size)}   "
                   f"{num(pk.size)} B  image_crc 0x{pk.image_crc:08X}  "
                   f"table_crc 0x{pk.table_crc:08X}  fill 0xFF {num(pk.fill)} B")
    for r in lay.reserves:
        out.append(f"reserved   {r.name} {hexa(r.start)} .. {hexa(r.end)}   clear")
    out.append("host       " + "; ".join(lay.host_lines))
    if lay.startup:
        w = max(len(n) for n, _ in lay.startup)
        for name, text in lay.startup:
            out.append(f"left to app {name:<{w}}  {text}")
    for w in lay.warnings:
        out.append(f"warning    {w}")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# CLI

def _cli_params(items):
    out = {}
    for it in items or []:
        k, eq, v = it.partition("=")
        if not eq or not k:
            raise DaisypackError(f"--stub-param {it!r}: want NAME=VALUE")
        try:
            out[k] = int(v, 0)
        except ValueError:
            raise DaisypackError(f"--stub-param {it!r}: {v!r} is not an "
                                 f"integer") from None
    return out


def library_methods(lib):
    """The method ids the library's components decode."""
    return {d.method for c in lib.comps.values() for d in c.decoders}


def method_names(ids):
    """The storage methods among `ids`, by name, as a list of text. An id this
    tool has no encoder for is said so (xip and zero are row kinds, not
    methods a user picks)."""
    return [_METHOD_NAMES.get(m, f"method {m} (this tool cannot encode it)")
            for m in sorted(ids) if m not in (METHOD_IN_PLACE, METHOD_ZERO)]


def check_methods_decodable(config, elf, decodable, label):
    """Every method the rows will use must be one the stub can decode
    (`decodable`: method ids, from the library or bundle being linked) as well
    as one this tool can encode (COMPRESSORS: _check_method refuses any other
    name). Fails before anything is compressed."""
    used = {r.method for r in _plan_rows(elf, config)[4]
            if r.method not in ("xip", "zero")}
    missing = sorted(m for m in used if _METHOD_IDS[m] not in decodable)
    if missing:
        have = ", ".join(method_names(decodable)) or "none"
        which = ", ".join(missing)
        verb = "is not one of them" if len(missing) == 1 else "are not among them"
        raise DaisypackError(f"{label}: decodes {have}; {which} {verb}")


def stub_request(config, elf, args):
    """The StubRequest of a pack: the profile's components, the app config's
    and the command line's adds, removes and parameters (later wins), and the
    methods the image's rows use."""
    prof = config.profile
    params = {}
    for src, d in (("profile", prof.stub_params), ("app config", config.stub_params),
                   ("--stub-param", _cli_params(getattr(args, "stub_param", None)))):
        for k, v in d.items():
            params[k] = (v, src)
    add = list(config.stub_add) + list(getattr(args, "stub_add", None) or [])
    remove = list(config.stub_remove) + list(getattr(args, "stub_remove", None) or [])
    return StubRequest(list(prof.components), add, remove, params,
                       methods_used(elf, config), prof.name,
                       stub_needs(elf, config), list(prof.launcher_leaves),
                       list(prof.needs), prof.irq)


def link_options(args):
    return LinkOptions(glue=not getattr(args, "stub_table", False),
                       prune=not getattr(args, "stub_all_decoders", False),
                       pack=not getattr(args, "stub_ld_order", False),
                       unsafe_no_cache_maintenance=getattr(
                           args, "unsafe_no_cache_maintenance", False))


def resolve_stub(config, elf, args=None, dry_run=False):
    """The stub a pack uses. An explicit --stub (a prebuilt ld stub) wins,
    then --stub-library, then the profile's stub_library, then the profile's
    prebuilt `stub`. A library stub is linked for this image (its decoders
    follow the rows' methods). `args` is the pack namespace, or None for the
    profile's choice with default link options. In a dry run a missing
    profile stub or library gives a placeholder."""
    stub_arg = getattr(args, "stub", None)
    lib_arg = getattr(args, "stub_library", None)
    if stub_arg and lib_arg:
        raise DaisypackError("--stub and --stub-library are exclusive")
    lib_path = None
    bundle = None
    if stub_arg:
        # Override the profile's stub (stub development, in-tree builds).
        # Relative to the cwd; an explicit stub must exist, even for a dry run.
        stub_path = Path(stub_arg).resolve()
        if not stub_path.is_file():
            raise DaisypackError(f"--stub {stub_arg}: not found")
        config.profile.stub = stub_path
    elif lib_arg:
        lib_path = Path(lib_arg).resolve()
        if not lib_path.exists():
            raise DaisypackError(f"--stub-library {lib_arg}: not found")
    elif config.profile.stub_library is not None:
        lib_path = config.profile.stub_library   # wins over a profile's `stub`
        bundle = config.profile.bundle           # a bundle's profile: its objects
    if lib_path is None:
        for opt in ("stub_add", "stub_remove", "stub_param"):
            if getattr(args, opt, None):
                raise DaisypackError(f"--{opt.replace('_', '-')} needs a stub "
                                     f"linked from a library (--stub-library, "
                                     f"or the profile's stub_library)")
        if config.stub_add or config.stub_remove or config.stub_params:
            raise DaisypackError(f"{config.path} [stub]: needs a stub linked from "
                                 f"a library (--stub-library, or the profile's "
                                 f"stub_library)")
        if config.profile.irq == "quiesce":
            raise DaisypackError("irq = quiesce needs a stub linked from a "
                                 "component library (--stub-library, or the "
                                 "profile's stub_library); a prebuilt stub "
                                 "cannot be given the irq_quiesce component")
        if config.profile.stub is None:
            raise DaisypackError(f"profile {config.profile.name}: no stub")
        st = load_stub(config.profile, dry_run)
        # A prebuilt stub's component list is not recorded in it, so what the
        # rows' destinations require cannot be checked: say so, loudly.
        for n, why in stub_needs(elf, config).items():
            st.warnings.append(f"the rows need stub component {n} ({why}); "
                               f"a prebuilt stub cannot be checked for it")
        st.cpu_note = "cpu      not checked: prebuilt stub"
        return st
    if bundle is not None:
        lib = load_bundle_library(bundle)
    else:
        if not lib_path.exists():
            if not dry_run:
                raise DaisypackError(f"stub library {lib_path} not found "
                                     f"(not built?)")
            return StubInfo(lib_path, False, PLACEHOLDER_STUB_SIZE)
        lib = load_library(lib_path)
    check_methods_decodable(config, elf, library_methods(lib),
                            str(bundle.source if bundle else lib_path))
    note = cpu_check(lib, elf)
    st = link_stub(lib, stub_request(config, elf, args), link_options(args))
    st.cpu_note = note
    return st


def default_output(path):
    """app.elf -> app.packed.elf, beside the input."""
    p = Path(path)
    return p.with_name(p.stem + ".packed.elf")


def cmd_pack(args):
    profile = getattr(args, "profile", None)
    if args.config and profile:
        raise DaisypackError("-c and --profile are exclusive: the app config "
                             "names the profile")
    if not args.dry_run and not args.output:
        args.output = str(default_output(args.input))
        if Path(args.output).resolve() == Path(args.input).resolve():
            raise DaisypackError(f"the default output {args.output} is the "
                                 f"input; give -o")
    elf = None
    if not args.config and not profile:
        # nothing names a profile: it is chosen by what fits the ELF
        elf = read_elf(args.input)
        refuse_packed(elf, args.input)
    config = load_config(args.config, args.profile_dir,
                         getattr(args, "bundle", None) or [],
                         profile=profile, method=getattr(args, "method", None),
                         verify=getattr(args, "verify", False), elf=elf)
    if args.stub and args.stub_library:
        raise DaisypackError("--stub and --stub-library are exclusive")
    if elf is None:
        elf = read_elf(args.input)
        refuse_packed(elf, args.input)
    if not _plan_rows(elf, config)[4]:
        # Nothing for a stub to do: attach none, patch nothing, and write the
        # app as it is (every check that applies to the app still ran).
        if args.emit_stub:
            raise DaisypackError(f"--emit-stub: {NOTHING_TO_LOAD}; there is no "
                                 f"stub to write")
        report = format_unchanged_report(plan_unchanged(elf, config))
        sys.stdout.write(report)
        if args.map:
            try:
                with open(args.map, "w", newline="\n", encoding="utf-8") as f:
                    f.write(report)
            except OSError as e:
                raise DaisypackError(f"cannot write {args.map}: {e.strerror or e}")
        if not args.dry_run:
            write_output(args.output, bytes(elf.data))
        return 0
    stub = resolve_stub(config, elf, args, args.dry_run)
    if args.emit_stub:
        if stub.linked is None:
            raise DaisypackError("--emit-stub writes a stub linked from a library")
        write_stub_elf(args.emit_stub, stub)
    lay = plan(elf, config, stub)
    report = format_report(lay)
    sys.stdout.write(report)
    if args.map:
        try:
            with open(args.map, "w", newline="\n", encoding="utf-8") as f:
                f.write(report)
        except OSError as e:
            raise DaisypackError(f"cannot write {args.map}: {e.strerror or e}")
    if args.dry_run:
        return 0
    write_output(args.output, build_output(elf, lay))
    return 0


# ---------------------------------------------------------------------------
# info (design 4.4): a stub's self-description, or a packed image's checks

_METHOD_NAMES = {v: k for k, v in _METHOD_IDS.items()}


def _method_name(mid):
    return _METHOD_NAMES.get(mid, f"method {mid}")


def format_stub_info(st):
    """The report for a stub ELF (as read_stub returns it)."""
    i = st.info
    meth = ", ".join(_method_name(m) for m in sorted(i.methods))
    out = [f"stub       {st.path}",
           f"size       {num(st.size)} B (loadable image)",
           f"entry      offset {st.entry_off}",
           f"id         '{i.id}'",
           f"abi        {i.abi}",
           f"methods    {meth}",
           f"stack      {num(i.stack)} B"]
    work = [f"{_method_name(m)} {num(i.work[m])} B" for m in sorted(i.methods)
            if m < len(i.work) and i.work[m]]
    out.append("work area  " + (", ".join(work) if work else "none needed"))
    out.append(f"align      {st.align}")
    rc = ", ".join(f"{k} {v}" for k, v in sorted(st.rel_counts.items()))
    out.append("relocs     " + (rc or "none"))
    for w in st.warnings:
        out.append(f"warning    {w}")
    return "\n".join(out) + "\n"


class _Mem:
    """Address -> bytes, from the PT_LOAD segments only (what a flasher or
    an external reader sees). Addresses are the segments' paddr (LMA)."""

    def __init__(self, elf):
        segs = sorted((s.paddr, elf.data[s.offset:s.offset + s.filesz])
                      for s in elf.segments if s.type == PT_LOAD and s.filesz)
        self.runs = []          # merged [start, bytearray], address order
        for pa, data in segs:
            if self.runs and pa < self.runs[-1][0] + len(self.runs[-1][1]):
                raise DaisypackError(f"{elf.path}: PT_LOAD segments overlap "
                                     f"at {hexa(pa)}")
            if self.runs and pa == self.runs[-1][0] + len(self.runs[-1][1]):
                self.runs[-1][1] += data
            else:
                self.runs.append([pa, bytearray(data)])
        if not self.runs:
            raise DaisypackError(f"{elf.path}: no loadable segments with "
                                 f"file bytes")
        self.base = self.runs[0][0]

    def covered(self, addr, n):
        return any(s <= addr and addr + n <= s + len(d) for s, d in self.runs)

    def read(self, addr, n, what):
        for s, d in self.runs:
            if s <= addr and addr + n <= s + len(d):
                return bytes(d[addr - s:addr - s + n])
        raise DaisypackError(f"{what} at {hexa(addr)} .. {hexa(addr + n)} is "
                             f"not covered by the image's PT_LOAD segments")


@dataclass
class RowCheck:
    lma: int
    size: int
    method: int
    src: int
    src_size: int
    verify: bool
    crc: int
    ok: bool = True
    note: str = ""
    ratio: str = ""


@dataclass
class PackedInfo:
    path: str
    base: int
    entry: int
    word0: int
    stub_start: int
    hdr_addr: int
    hdr: dict
    rows: list
    table_crc_got: int
    table_ok: bool
    image_crc_got: int
    image_ok: bool
    image_note: str = ""


_HDR_KEYS = ("magic version header_size app_vectors app_reset flags seg_count "
             "seg_size image_size image_crc table_crc").split()


def inspect_packed(elf):
    """Parse and check a packed image the way an external reader would:
    from its PT_LOAD bytes alone. None if it has no stub head (not a packed
    image); DaisypackError if it has one but is structurally broken."""
    mem = _Mem(elf)
    base = mem.base
    if not mem.covered(base, 8):
        return None
    word0, entry = struct.unpack("<II", mem.read(base, 8, "vector"))
    head = entry & ~1
    if not entry & 1 or not mem.covered(head, 12):
        return None
    bn, _res, magic, hptr = struct.unpack("<HH4sI", mem.read(head, 12, "stub head"))
    if bn >> 11 != 0x1C or magic != b"DPAK":
        return None
    hdr_addr = hptr
    raw = mem.read(hdr_addr, HEADER_SIZE, "SLI header")
    h = dict(zip(_HDR_KEYS, struct.unpack(HEADER_FMT, raw)))
    if h["magic"] != MAGIC:
        raise DaisypackError(f"SLI header at {hexa(hdr_addr)}: bad magic "
                             f"{h['magic']!r}, expected {MAGIC!r}")
    if h["version"] != FORMAT_VERSION:
        raise DaisypackError(f"SLI header: format version {h['version']}, "
                             f"this daisypack reads {FORMAT_VERSION}")
    if h["header_size"] < HEADER_SIZE or h["seg_size"] < ROW_SIZE:
        raise DaisypackError(f"SLI header: header_size {h['header_size']} / "
                             f"seg_size {h['seg_size']} are smaller than "
                             f"version {FORMAT_VERSION} needs "
                             f"({HEADER_SIZE} / {ROW_SIZE})")
    t0 = hdr_addr + h["header_size"]
    hdr_bytes = mem.read(hdr_addr, h["header_size"], "SLI header")
    table = mem.read(t0, h["seg_count"] * h["seg_size"], "segment table")
    # table_crc: header with its table_crc field 0, then the table
    hz = bytearray(hdr_bytes)
    hz[32:36] = bytes(4)
    table_got = zlib.crc32(table, zlib.crc32(bytes(hz)))
    # image_crc: [base, base + image_size), both CRC fields 0
    size = h["image_size"]
    if size < hdr_addr - base + h["header_size"]:
        raise DaisypackError(f"SLI header: image_size {num(size)} ends before "
                             f"the header itself")
    image_got, image_ok, inote = 0, False, ""
    if mem.covered(base, size):
        img = bytearray(mem.read(base, size, "image"))
        o = hdr_addr - base
        img[o + 28:o + 36] = bytes(8)
        image_got = zlib.crc32(img)
        image_ok = image_got == h["image_crc"]
    else:
        gaps, pos = 0, base
        for s, d in mem.runs:
            if s > pos and pos < base + size:
                gaps += min(s, base + size) - pos
            pos = max(pos, s + len(d))
        gaps += max(0, base + size - pos)
        inote = (f"incomplete: {num(gaps)} B of [{hexa(base)}, "
                 f"{hexa(base + size)}) are not covered by any PT_LOAD")
    rows = []
    for k in range(h["seg_count"]):
        lma, rsize, src, src_size, mid, fl, _r, crc = struct.unpack_from(
            ROW_FMT, table, k * h["seg_size"])
        rc = RowCheck(lma, rsize, mid, src, src_size, bool(fl & ROW_FLAG_VERIFY),
                      crc)
        try:
            if mid == METHOD_IN_PLACE:
                data = mem.read(lma, rsize, "XIP row")
            elif mid == METHOD_ZERO:
                data = unpack_row(mid, b"", rsize)
            elif mid in DECOMPRESSORS:
                data = unpack_row(mid, mem.read(src, src_size, "payload"), rsize)
            else:
                raise DaisypackError(f"unknown method id {mid}")
            if len(data) != rsize:
                rc.ok, rc.note = False, f"decoded {num(len(data))} B, row says {num(rsize)}"
            else:
                got = zlib.crc32(data)
                if got != crc:
                    rc.ok = False
                    rc.note = f"crc expected 0x{crc:08X}, got 0x{got:08X}"
            if mid in (2, 3) and rsize:
                rc.ratio = f"{100.0 * src_size / rsize:.1f}%"
        except DaisypackError as e:
            rc.ok, rc.note = False, str(e)
        rows.append(rc)
    return PackedInfo(str(elf.path), base, entry, word0, head, hdr_addr, h, rows,
                      table_got, table_got == h["table_crc"], image_got,
                      image_ok, inote)


def format_packed_info(pi):
    """(report text, all_ok)."""
    h = pi.hdr
    out = [f"image      {pi.path}",
           f"region     base {hexa(pi.base)}",
           f"vector     initial SP {hexa(pi.word0)}  entry {hexa(pi.entry)} "
           f"(stub at {hexa(pi.stub_start)})",
           f"app        vectors {hexa(h['app_vectors'])}  reset {hexa(h['app_reset'])}",
           f"header     {hexa(pi.hdr_addr)}   format version {h['version']}, "
           f"{h['seg_count']} row{'s' if h['seg_count'] != 1 else ''}",
           f"span       {hexa(pi.base)} .. {hexa(pi.base + h['image_size'])}   "
           f"{num(h['image_size'])} B"]
    cols = ["row", "lma", "size", "method", "src", "src_size", "verify", "crc",
            "ratio", "status"]
    tab = [cols]
    for k, r in enumerate(pi.rows):
        tab.append([str(k), hexa(r.lma), num(r.size), _method_name(r.method),
                    hexa(r.src) if r.method not in (0, 4) else "-",
                    num(r.src_size) if r.method not in (0, 4) else "-",
                    "yes" if r.verify else "no", f"0x{r.crc:08X}",
                    r.ratio or "-", "OK" if r.ok else "MISMATCH"])
    w = [max(len(row[c]) for row in tab) for c in range(len(cols))]
    for row in tab:
        out.append("           " + "  ".join(
            v.ljust(w[c]) if c in (3, 9) else v.rjust(w[c])
            for c, v in enumerate(row)).rstrip())
    for k, r in enumerate(pi.rows):
        if not r.ok:
            out.append(f"           row {k}: {r.note}")
    bad = sum(1 for r in pi.rows if not r.ok)
    out.append(f"table_crc  {'OK' if pi.table_ok else 'MISMATCH'}   expected "
               f"0x{h['table_crc']:08X}  got 0x{pi.table_crc_got:08X}")
    if pi.image_note:
        out.append(f"image_crc  MISMATCH   {pi.image_note}")
    else:
        out.append(f"image_crc  {'OK' if pi.image_ok else 'MISMATCH'}   expected "
                   f"0x{h['image_crc']:08X}  got 0x{pi.image_crc_got:08X}")
    fails = bad + (not pi.table_ok) + (not pi.image_ok)
    if fails:
        out.append(f"result     FAILED: {fails} check{'s' if fails != 1 else ''} "
                   f"failed ({bad} of {len(pi.rows)} rows"
                   f"{', table_crc' if not pi.table_ok else ''}"
                   f"{', image_crc' if not pi.image_ok else ''})")
    else:
        out.append("result     all checks OK")
    return "\n".join(out) + "\n", not fails


def format_bundle_info(path):
    """The report for a bundle (a zip or a directory)."""
    lib = load_library(path)
    b = lib.bundle
    m = b.manifest
    errs = check_library(lib)
    out = [f"bundle     {b.source} ({lib.form})",
           f"platform   {m['platform']}",
           f"version    {m['version']}",
           f"format     bundle_format {m['bundle_format']}, tool_interface "
           f"{m['tool_interface']}",
           f"library    {m['library']}",
           f"cpu        {m['cpu']}",
           f"objects    {len(m['objects'])}",
           f"members    crc32 0x{lib.crc:08X}",
           f"methods    decodes " + (", ".join(method_names(
               library_methods(lib))) or "none"),
           f"profiles   {len(b.profiles)}: " + ", ".join(sorted(b.profiles)),
           "default    " + (f"profile {m['default_profile']}"
                           if "default_profile" in m else
                           "none (pack uses the only profile that fits "
                           "the ELF, else needs --profile or -c)"),
           "check      " + (f"{len(errs)} error{'s' if len(errs) != 1 else ''} "
                           f"(daisypack check-library lists them)" if errs
                           else "library OK")]
    return "\n".join(out) + "\n"


def cmd_info(args):
    if _is_bundle_path(args.file):
        sys.stdout.write(format_bundle_info(args.file))
        return 0
    try:
        elf = read_elf(args.file)
    except DaisypackError as e:
        if "not an ELF file" in str(e):
            raise DaisypackError(f"{args.file}: neither a stub nor a packed "
                                 f"image (not an ELF file)") from None
        raise
    if any(s.name == ".daisypack.info" for s in elf.sections):
        sys.stdout.write(format_stub_info(read_stub(args.file)))
        sys.stdout.write(format_stub_record(elf))
        return 0
    pi = inspect_packed(elf)
    if pi is None:
        raise DaisypackError(f"{args.file}: not a daisypacked image: neither a "
                             f"stub (no .daisypack.info section) nor a packed "
                             f"image (no stub head reached from the vector at "
                             f"the lowest PT_LOAD). An app packed with nothing "
                             f"to load is written unchanged, with no stub")
    text, ok = format_packed_info(pi)
    sys.stdout.write(text)
    sys.stdout.write(format_unpackable(elf, ok))
    sys.stdout.write(format_stub_record(elf))
    return 0 if ok else 1


def format_unpackable(elf, ok):
    """The `unpack` line of info: exact (provenance usable), best effort, or
    not at all (the checks failed)."""
    if not ok:
        return "unpack     no: the checks above failed\n"
    try:
        up = unpack_image(elf)
    except DaisypackError as e:
        return f"unpack     no: {e}\n"
    if up.exact:
        return (f"unpack     exact ({SRC_SECTION} present): `daisypack unpack` "
                f"rebuilds the input, and a repack gives this image\n")
    return (f"unpack     best effort only ({up.warnings[0]}); a repack may "
            f"differ\n")


def stub_record(elf):
    """The .daisypack.stub record (key=value text) of a stub or packed image
    whose stub was linked from a library, or None."""
    sec = next((s for s in elf.sections if s.name == STUB_RECORD_SECTION), None)
    if sec is None:
        return None
    return bytes(elf.section_bytes(sec)).decode("utf-8", "replace")


def format_stub_record(elf):
    text = stub_record(elf)
    if text is None:
        return ""
    out = [f"stub record ({STUB_RECORD_SECTION}):"]
    out += [f"  {ln}" for ln in text.splitlines() if ln]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# Already packed? (pack refuses such an input)

PACKED_SECTIONS = (MAIN_SECTION, SRC_SECTION, VECTOR_SECTION, STUB_RECORD_SECTION)


@dataclass
class PackedMark:
    stub_addr: int       # None if only a section says so
    stub_id: str         # "" if unknown
    why: list            # the signals found


def _valid_head(mem, entry):
    """The stub head's address if `entry` (a Thumb address) is a stub head
    whose header pointer leads to a valid SLI header (magic, version, sizes,
    a table CRC that checks); else None. Never raises."""
    try:
        head = entry & ~1
        if not entry & 1 or not mem.covered(head, 12):
            return None
        bn, _res, magic, hptr = struct.unpack("<HH4sI", mem.read(head, 12, "head"))
        if bn >> 11 != 0x1C or magic != b"DPAK" or not mem.covered(hptr, HEADER_SIZE):
            return None
        h = dict(zip(_HDR_KEYS, struct.unpack(HEADER_FMT,
                                              mem.read(hptr, HEADER_SIZE, "hdr"))))
        if (h["magic"] != MAGIC or h["version"] != FORMAT_VERSION
                or h["header_size"] < HEADER_SIZE or h["seg_size"] < ROW_SIZE):
            return None
        n = h["seg_count"] * h["seg_size"]
        if not mem.covered(hptr, h["header_size"] + n):
            return None
        hz = bytearray(mem.read(hptr, h["header_size"], "hdr"))
        hz[32:36] = bytes(4)
        table = mem.read(hptr + h["header_size"], n, "table")
        if zlib.crc32(table, zlib.crc32(bytes(hz))) != h["table_crc"]:
            return None
        return head
    except (DaisypackError, struct.error):
        return None


def is_packed(elf):
    """A PackedMark if `elf` is a daisypack output, else None. Signals: a
    section only the packer writes (.daisypack, .daisypack.src,
    .daisypack.vector; .daisypack.stub unless the file is a stub ELF, which
    has .daisypack.info), or, for a stripped image, e_entry or the reset word
    of the vector at the lowest PT_LOAD reaching a stub head (B.N, reserved
    u16, 'DPAK', header pointer) whose header is a valid SLI header with a
    table CRC that checks. An ordinary app has none of these. An app packed
    with nothing to load is the input unchanged, and is not packed."""
    names = {s.name for s in elf.sections}
    why = [f"section {n}" for n in PACKED_SECTIONS if n in names
           and not (n == STUB_RECORD_SECTION and ".daisypack.info" in names)]
    head = None
    try:
        mem = _Mem(elf)
    except DaisypackError:
        mem = None
    if mem is not None:
        cands = [elf.entry]
        if mem.covered(mem.base, 8):
            cands.append(struct.unpack("<I", mem.read(mem.base + 4, 4, "v"))[0])
        for c in cands:
            head = _valid_head(mem, c)
            if head is not None:
                why.append(f"stub head at {hexa(head)} with a valid SLI header")
                break
    if not why:
        return None
    if head is None:
        sec = next((s for s in elf.sections if s.name == MAIN_SECTION), None)
        head = sec.addr if sec is not None else None
    sid = ""
    for ln in (stub_record(elf) or "").splitlines():
        if ln.startswith("id="):
            sid = ln[3:]
    return PackedMark(head, sid, why)


def refuse_packed(elf, path):
    pm = is_packed(elf)
    if pm is None:
        return
    at = f"stub at {hexa(pm.stub_addr)}" if pm.stub_addr is not None else "stub"
    sid = f", '{pm.stub_id}'" if pm.stub_id else ""
    raise DaisypackError(f"{path} is already daisypacked ({at}{sid}; found: "
                         f"{'; '.join(pm.why)}); pack the original ELF, or "
                         f"`daisypack unpack` it first")


# ---------------------------------------------------------------------------
# Provenance record (.daisypack.src) and unpack

@dataclass
class SrcRecord:
    version: int
    entry: int
    shnum: int
    shstrtab_size: int
    file_phase: int
    vectors: bytes
    vectors_value: int
    patch: tuple         # (address, original word) or None
    phdrs: list          # [type, off, vaddr, paddr, filesz, memsz, flags, align]
    sections: dict       # index -> dict of the record's fields


def _src_fields(line, lineno):
    out = {}
    for tok in line.split(" "):
        k, eq, v = tok.partition("=")
        if not eq or not k:
            raise DaisypackError(f"{SRC_SECTION} line {lineno}: bad field {tok!r}")
        out[k] = v
    return out


def read_src_record(elf):
    """The parsed .daisypack.src record, or None if the image has none."""
    sec = next((s for s in elf.sections if s.name == SRC_SECTION), None)
    if sec is None:
        return None
    try:
        text = bytes(elf.section_bytes(sec)).decode("ascii")
    except UnicodeDecodeError:
        raise DaisypackError(f"{SRC_SECTION}: not ASCII text") from None
    scal, phdrs, secs = {}, [], {}
    vec = patch = None
    try:
        for n, line in enumerate(text.splitlines(), 1):
            if not line:
                continue
            f = _src_fields(line, n)
            key = line.split("=", 1)[0]
            if key == "phdr":
                phdrs.append([int(f[k], 0) for k in
                              ("type", "off", "vaddr", "paddr", "filesz", "memsz",
                               "flags", "align")])
            elif key == "section":
                d = {k: (unesc(v) if k == "name" else v if k == "from"
                         else int(v, 0)) for k, v in f.items()}
                secs[d["section"]] = d
            elif key == "vectors":
                vec = (unesc(f["vectors"]), int(f["value"], 0))
            elif key == "vector_patch":
                patch = (int(f["vector_patch"], 0), int(f["orig"], 0))
            else:
                scal[key] = int(f[key], 0)
        if scal.get("src_version") != SRC_VERSION:
            raise DaisypackError(f"{SRC_SECTION}: src_version "
                                 f"{scal.get('src_version')}, this daisypack "
                                 f"reads {SRC_VERSION}")
        return SrcRecord(scal["src_version"], scal["entry"], scal["shnum"],
                         scal["shstrtab_size"], scal["file_phase"], vec[0], vec[1],
                         patch, phdrs, secs)
    except (KeyError, ValueError, TypeError) as e:
        raise DaisypackError(f"{SRC_SECTION}: malformed record ({e})") from None


@dataclass
class Unpacked:
    data: bytes          # the rebuilt ELF
    exact: bool
    lines: list          # report lines
    warnings: list


def _check_failures(pi):
    bad = [f"row {k} ({hexa(r.lma)}): {r.note}" for k, r in enumerate(pi.rows)
           if not r.ok]
    if not pi.table_ok:
        bad.append(f"table_crc expected 0x{pi.hdr['table_crc']:08X}, got "
                   f"0x{pi.table_crc_got:08X}")
    if not pi.image_ok:
        bad.append(pi.image_note or f"image_crc expected 0x{pi.hdr['image_crc']:08X}"
                   f", got 0x{pi.image_crc_got:08X}")
    return bad


def _raw_tables(d):
    (e_type, e_machine, e_version, _e, e_phoff, e_shoff, e_flags, _eh, e_phentsize,
     e_phnum, e_shentsize, e_shnum, e_shstrndx) = struct.unpack_from(
        "<HHIIIIIHHHHHH", d, 16)
    raw = [list(struct.unpack_from("<10I", d, e_shoff + i * e_shentsize))
           for i in range(e_shnum)]
    return (e_type, e_machine, e_version, e_flags, e_shstrndx), raw


def _ehdr(d, ident, entry, phnum, shoff, shnum, shstrndx):
    e_type, e_machine, e_version, e_flags, _x = ident
    return d[:16] + struct.pack("<HHIIIIIHHHHHH", e_type, e_machine, e_version,
                                entry, 52, shoff, e_flags, 52, 32, phnum, 40,
                                shnum, shstrndx)


def _unpack_exact(elf, pi, img, rowdata, rec):
    """Rebuild the input from the record: the packed ELF's first `shnum`
    sections are the input's (indices kept), with their types, contents and
    the program headers restored. None if the section table no longer
    matches the record (stripped or edited after packing)."""
    d = elf.data
    ident, raw = _raw_tables(d)
    shstrndx = ident[4]
    if rec.shnum > len(raw) or not 0 < shstrndx < rec.shnum:
        return None
    shstr = d[raw[shstrndx][4]:raw[shstrndx][4] + raw[shstrndx][5]]
    raw = [list(r) for r in raw[:rec.shnum]]
    base = pi.base
    content = {}
    for i, s in rec.sections.items():
        if i >= rec.shnum or _name_bytes(shstr, raw[i][0]) != s["name"]:
            return None
        r = raw[i]
        if (r[2], r[3], r[5]) != (s["flags"], s["vma"], s["size"]):
            return None
        r[1], r[8] = s["type"], s["align"]
        if "lma" not in s:
            continue
        lo, n, src = s["lma"], s["size"], s["from"]
        if src == "xip":
            if not (base <= lo and lo + n <= base + len(img)):
                raise DaisypackError(f"section {i}: XIP {hexa(lo)} is outside the "
                                     f"image's in-place part")
            content[i] = bytes(img[lo - base:lo - base + n])
        else:
            k = int(src.split(".", 1)[1])
            if k >= len(rowdata) or rowdata[k][1] is None:
                raise DaisypackError(f"section {i}: row {k} has no payload")
            rl, data = rowdata[k]
            if not (rl <= lo and lo + n <= rl + len(data)):
                raise DaisypackError(f"section {i}: {hexa(lo)} is outside row {k}")
            content[i] = data[lo - rl:lo - rl + n]
    hdr_end = 52 + 32 * len(rec.phdrs)
    a0 = rec.file_phase
    while a0 < hdr_end:
        a0 += FILE_PHASE
    area = max([rec.sections[i]["off"] + len(c) for i, c in content.items()] +
               [p[1] + p[4] for p in rec.phdrs if p[4]] + [0])
    out = bytearray(a0 + area)
    for i, c in content.items():
        o = a0 + rec.sections[i]["off"]
        out[o:o + len(c)] = c
        raw[i][4] = o
    for i in range(1, rec.shnum):
        if i in content:
            continue
        r = raw[i]
        if i == shstrndx:
            data = shstr[:rec.shstrtab_size]
            r[5] = rec.shstrtab_size
        elif r[1] in (SHT_NOBITS, SHT_NULL) or i in rec.sections:
            r[4] = len(out)
            continue
        else:
            data = d[r[4]:r[4] + r[5]]
        pos = align(len(out), max(r[8], 1))
        out += bytes(pos - len(out))
        r[4] = pos
        out += data
    shoff = align(len(out), 4)
    out += bytes(shoff - len(out))
    for r in raw:
        out += struct.pack("<10I", *r)
    ph = b"".join(struct.pack("<8I", t, a0 + o if fsz else 0, va, pa, fsz, msz, fl, al)
                  for t, o, va, pa, fsz, msz, fl, al in rec.phdrs)
    out[0:hdr_end] = _ehdr(d, ident, rec.entry, len(rec.phdrs), shoff, rec.shnum,
                           shstrndx) + ph
    lines = []
    for i in sorted(rec.sections):
        s = rec.sections[i]
        nm = esc(s["name"])
        if "lma" in s:
            lines.append(f"section    {nm}  vma {hexa(s['vma'])}  lma {hexa(s['lma'])}"
                         f"  {num(s['size'])} B  from {s['from']}")
        else:
            lines.append(f"section    {nm}  vma {hexa(s['vma'])}  {num(s['size'])} B"
                         f"  nobits" + (f" (zero-filled by {s['from']})"
                                        if s["from"] != "app" else ""))
    return bytes(out), lines


def _unpack_best_effort(elf, pi, img, rowdata, why):
    """Rebuild an app from the SLI header and rows alone: one section per XIP
    span and per row, generic names, VMA = LMA, and one symbol."""
    warns = [why,
             "best effort: section names, flags, VMA != LMA placements, NOBITS "
             "sections the stub did not zero-fill, the program headers and the "
             "symbols (but one) are not recorded, so a repack may differ; a "
             "config that names sections will not match"]
    base, h = pi.base, pi.hdr
    patched = h["app_vectors"] == base
    lo = base if patched else base + 8
    hi = pi.stub_start
    holes = [(s.addr, s.addr + s.size) for s in elf.sections
             if s.name.startswith(FILL_SECTION + ".") or s.name == VECTOR_SECTION]
    if not holes and hi > lo:
        warns.append("no section table: the in-place part keeps its 0xFF fill")
    spans, pos = [], lo
    for a, b in sorted(holes) + [(hi, hi)]:
        a, b = max(a, lo), min(b, hi)
        if a > pos:
            spans.append((pos, a))
        pos = max(pos, b)
    secs = []    # (name, type, flags, addr, data, nobits size)
    for k, (a, b) in enumerate(spans):
        secs.append((f".xip.{k}", SHT_PROGBITS, SHF_ALLOC | SHF_EXECINSTR, a,
                     bytes(img[a - base:b - base]), 0))
    for k, (rc, (rl, data)) in enumerate(zip(pi.rows, rowdata)):
        if rc.method == METHOD_ZERO:
            secs.append((f".zero.{k}", SHT_NOBITS, SHF_ALLOC | SHF_WRITE, rc.lma,
                         None, rc.size))
        elif data is not None:
            secs.append((f".row.{k}", SHT_PROGBITS,
                         SHF_ALLOC | SHF_WRITE | SHF_EXECINSTR, rc.lma, data, 0))
    secs.sort(key=lambda s: s[3])
    av = h["app_vectors"]
    cands = sorted(n for n, v in elf.symbols.items() if v == av and n)
    vname = "g_pfnVectors" if "g_pfnVectors" in cands or not cands else cands[0]
    if not cands:
        warns.append(f"no symbol for the app vectors at {hexa(av)}: named "
                     f"'{vname}' (a guess; [app] vectors must match it)")
    warns.append(f"e_entry is not recorded: set to the app's reset handler "
                 f"{hexa(h['app_reset'])}")
    vidx = next((i + 1 for i, s in enumerate(secs) if s[4] is not None
                 and s[3] <= av < s[3] + len(s[4])), 0)
    shstr = bytearray(b"\0")
    names = []
    for s in secs:
        names.append(len(shstr))
        shstr += s[0].encode() + b"\0"
    n_sym, n_str, n_shs = (len(shstr), len(shstr) + 8, len(shstr) + 16)
    shstr += b".symtab\0.strtab\0.shstrtab\0"
    strtab = b"\0" + vname.encode() + b"\0"
    symtab = bytes(16) + struct.pack("<IIIBBH", 1, av, 0, 0x11, 0, vidx)
    loads = [s for s in secs if s[4] is not None]
    hdr_end = 52 + 32 * len(loads)
    out = bytearray(align(hdr_end, 16))
    raw = [[0] * 10]
    phs = []
    for nm, (name, t, fl, addr, data, nbs) in zip(names, secs):
        if data is None:
            raw.append([nm, t, fl, addr, len(out), nbs, 0, 0, 4, 0])
            continue
        pos = align(len(out), 16) + addr % 16
        out += bytes(pos - len(out))
        raw.append([nm, t, fl, addr, pos, len(data), 0, 0, 4, 0])
        phs.append(struct.pack("<8I", PT_LOAD, pos, addr, addr, len(data), len(data),
                               PF_R | PF_X | (PF_W if fl & SHF_WRITE else 0), 16))
        out += data
    nsec = len(raw)
    for nm, t, data, link, info, al, es in (
            (n_sym, SHT_SYMTAB, symtab, nsec + 1, 1, 4, 16),
            (n_str, 3, strtab, 0, 0, 1, 0),
            (n_shs, 3, bytes(shstr), 0, 0, 1, 0)):
        pos = align(len(out), al)
        out += bytes(pos - len(out))
        raw.append([nm, t, 0, 0, pos, len(data), link, info, al, es])
        out += data
    shoff = align(len(out), 4)
    out += bytes(shoff - len(out))
    for r in raw:
        out += struct.pack("<10I", *r)
    ident = _raw_tables(elf.data)[0]
    out[0:hdr_end] = _ehdr(elf.data, ident, h["app_reset"], len(phs), shoff,
                           len(raw), len(raw) - 1) + b"".join(phs)
    lines = []
    for name, t, _fl, addr, data, nbs in secs:
        size = nbs if data is None else len(data)
        lines.append(f"section    {name}  vma {hexa(addr)}  {num(size)} B"
                     + ("  nobits (zero-filled by the stub)" if data is None else ""))
    lines.append(f"symbol     {vname} = {hexa(av)}")
    return bytes(out), lines, warns


def unpack_image(elf):
    """The app ELF a packed image was made from: exactly (from .daisypack.src),
    or best effort. Every CRC is checked first."""
    pi = inspect_packed(elf)
    if pi is None or is_packed(elf) is None:
        raise DaisypackError(f"{elf.path}: not a daisypacked image (an app packed "
                             f"with nothing to load is already the app)")
    bad = _check_failures(pi)
    if bad:
        raise DaisypackError(f"{elf.path}: the packed image fails its checks, so "
                             f"it cannot be unpacked faithfully: " + "; ".join(bad))
    base = pi.base
    mem = _Mem(elf)
    img = bytearray(mem.read(base, pi.stub_start - base, "in-place part"))
    rowdata = []
    for rc in pi.rows:
        if rc.method in DECOMPRESSORS and rc.method != METHOD_ZERO:
            rowdata.append((rc.lma, unpack_row(rc.method, mem.read(
                rc.src, rc.src_size, "payload"), rc.size)))
        else:
            rowdata.append((rc.lma, None))
    if pi.hdr["app_vectors"] == base:      # patched: restore the reset word
        struct.pack_into("<I", img, 4, pi.hdr["app_reset"])
    rec = read_src_record(elf)
    if rec is not None:
        if rec.patch is not None and (rec.patch[0] != base + 4
                                      or rec.patch[1] != pi.hdr["app_reset"]):
            raise DaisypackError(f"{SRC_SECTION}: vector_patch disagrees with the "
                                 f"SLI header")
        got = _unpack_exact(elf, pi, img, rowdata, rec)
        if got is not None:
            data, lines = got
            chk = parse_elf(data, "unpacked")
            if chk.symbols.get(rec.vectors.decode("utf-8", "replace")) != \
                    rec.vectors_value:
                raise DaisypackError(f"unpacked image lacks the vectors symbol "
                                     f"{esc(rec.vectors)} = {hexa(rec.vectors_value)}")
            head = [f"unpack     exact, from {SRC_SECTION} (src_version "
                    f"{rec.version}); entry {hexa(rec.entry)}; vectors "
                    f"{esc(rec.vectors)} = {hexa(rec.vectors_value)}"]
            if rec.patch:
                head.append(f"vector     reset word at {hexa(rec.patch[0])} restored "
                            f"to {hexa(rec.patch[1])}")
            return Unpacked(data, True, head + lines, [])
        why = (f"{SRC_SECTION} is present but the section table no longer matches "
               f"it (stripped or edited after packing)")
    else:
        why = f"no {SRC_SECTION} record (an older output, or stripped)"
    data, lines, warns = _unpack_best_effort(elf, pi, img, rowdata, why)
    return Unpacked(data, False, ["unpack     best effort, from the SLI header "
                                  "and rows"] + lines, warns)


# ---------------------------------------------------------------------------
# bundle (design 13.8)

def _toml_str(s):
    if any(ord(c) < 32 or ord(c) == 127 for c in s):
        raise DaisypackError(f"{s!r}: control characters are not allowed")
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def manifest_text(platform, version, library, cpu, objects,
                  default_profile=None):
    lines = ["# daisypack platform bundle (made by `daisypack bundle`)",
             f"bundle_format = {BUNDLE_FORMAT}",
             f"tool_interface = {TOOL_INTERFACE}",
             f"platform = {_toml_str(platform)}",
             f"version = {_toml_str(version)}",
             f"library = {_toml_str(library)}",
             f"cpu = {_toml_str(cpu)}"]
    if default_profile is not None:
        lines.append(f"default_profile = {_toml_str(default_profile)}")
    lines += ["objects = ["]
    lines += [f"  {_toml_str('objects/' + o)}," for o in objects]
    lines.append("]")
    return "\n".join(lines) + "\n"


def zip_bytes(entries):
    """A zip of [(name, bytes)] that is the same bytes every time: fixed
    timestamps, order, permissions and creator."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            zi = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o100644 << 16
            zi.create_system = 3
            z.writestr(zi, data, zipfile.ZIP_DEFLATED, 9)
    return buf.getvalue()


def cmd_bundle(args):
    libpath = Path(args.stub_library)
    out = Path(args.output)
    if out.suffix.lower() != BUNDLE_SUFFIX:
        raise DaisypackError(f"bundle: -o {out}: the output must be a "
                             f"{BUNDLE_SUFFIX} file")
    lib = load_library(libpath)
    if lib.form != "ar":
        raise DaisypackError(f"bundle: --stub-library {libpath} must be the "
                             f".a the build makes")
    errs = check_library(lib)
    if errs:
        for e in errs:
            print(f"{libpath}: error: {e}", file=sys.stderr)
        raise DaisypackError(f"bundle: {libpath} fails check-library "
                             f"({len(errs)} error{'s' if len(errs) != 1 else ''})"
                             f"; nothing written")
    names = [n for n, _d in lib.members]
    for n in names:
        if not n.endswith(".o") or len(n) < 3 or "/" in n or "\\" in n or \
                ":" in n or n.startswith("."):
            raise DaisypackError(f"bundle: object name {n!r} is not a plain "
                                 f"NAME.o")
    if len(set(names)) != len(names):
        raise DaisypackError("bundle: the library has two members of one name")
    pdir = Path(args.profile_dir)
    if not pdir.is_dir():
        raise DaisypackError(f"bundle: --profile-dir {pdir}: not a directory")
    tomls = sorted(pdir.glob("*.toml"), key=lambda p: p.name)
    if not tomls:
        raise DaisypackError(f"bundle: no *.toml profiles in {pdir}")
    stems = [p.stem for p in tomls]
    default = getattr(args, "default_profile", None)
    if default is None:
        if len(stems) > 1:
            raise DaisypackError(f"bundle: {pdir} has {len(stems)} profiles "
                                 f"({', '.join(stems)}); say which `pack` "
                                 f"uses by default with --default-profile NAME")
        default = stems[0]
    elif default not in stems:
        raise DaisypackError(f"bundle: --default-profile {default}: not a "
                             f"profile in {pdir} (it has: {', '.join(stems)})")
    entries = []
    for p in tomls:
        src = _FileProfile(p)
        d = _load_profile_dict(src, [pdir], [])
        if "stub" in d:
            raise DaisypackError(f"bundle: {p.name}: names a prebuilt stub "
                                 f"('stub'); a bundle's profiles link its "
                                 f"library")
        _build_profile(d, src.stem, src.path)       # the normal checks
        want = d.get("stub_library")
        if want is None or Path(want).name != lib.name:
            raise DaisypackError(
                f"bundle: {p.name}: stub_library "
                f"{Path(want).name if want else None!r} is not the library "
                f"being bundled ({lib.name!r})")
        entries.append((f"profiles/{p.name}", p.read_bytes()))
    cpu = lib.cpu.text if lib.cpu else "none"
    if lib.cpu is None:
        print("warning: no object carries ARM build attributes; the cpu check "
              "will be skipped for this bundle", file=sys.stderr)
    manifest = manifest_text(args.platform, args.version, lib.name, cpu, names,
                             default)
    files = [(MANIFEST, manifest.encode("utf-8"))]
    files += [(f"objects/{n}", d) for n, d in lib.members]
    files += entries
    data = zip_bytes(files)
    write_output(out, data)
    back = load_library(out)        # what was written reads back the same
    if back.crc != lib.crc or back.cpu != lib.cpu:
        raise DaisypackError(f"bundle: {out} does not read back as the library")
    print(f"bundle     {out}  {len(data):,} B")
    print(f"platform   {args.platform}  version {args.version}")
    print(f"library    {lib.name}: {len(names)} objects, cpu {cpu}, members "
          f"crc32 0x{lib.crc:08X}")
    print(f"profiles   {len(entries)}: " + ", ".join(stems)
          + f" (default {default})")
    return 0


def cmd_unpack(args):
    elf = read_elf(args.input)
    up = unpack_image(elf)
    out = list(up.lines) + [f"warning    {w}" for w in up.warnings]
    sys.stdout.write("\n".join(out) + "\n")
    write_output(args.output, up.data)
    return 0


def build_parser():
    ap = argparse.ArgumentParser(prog="daisypack", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pack", help="pack an ELF")
    p.add_argument("input", metavar="IN.elf")
    p.add_argument("-c", "--config", metavar="APP.toml",
                   help="app config, for fine control (default: none; the "
                        "profile's settings apply)")
    p.add_argument("--profile", metavar="NAME",
                   help="the profile to use, with no app config (default: the "
                        "default_profile of the bundle); exclusive with -c")
    p.add_argument("--method", choices=list(COMPRESSORS), metavar="NAME",
                   help="storage method for the sections that load into RAM "
                        f"({', '.join(COMPRESSORS)}); per-section settings in "
                        f"an app config still win (default: the profile's, "
                        f"else {DEFAULT_METHOD})")
    p.add_argument("--verify", action="store_true",
                   help="have the stub check every row's CRC after loading")
    p.add_argument("-o", "--output", metavar="OUT.elf",
                   help="the packed ELF (default: the input's name with "
                        ".packed.elf, beside it)")
    p.add_argument("--dry-run", action="store_true",
                   help="print the layout only; write nothing")
    p.add_argument("--map", metavar="FILE", help="also write the layout report")
    p.add_argument("--profile-dir", action="append", default=[], metavar="DIR",
                   help="extra profile search directory (repeatable)")
    p.add_argument("--bundle", action="append", default=[], metavar="PATH",
                   help="a platform bundle (a .dpb or a directory) to find "
                        "profiles in, and whose library a bundle profile "
                        "links (repeatable; also $DAISYPACK_BUNDLES). "
                        "Default: the *.dpb beside daisypack.py")
    p.add_argument("--stub-library", metavar="LIB",
                   help="link the stub from this component library: an .a, a "
                        "bundle directory or a bundle file (default: the "
                        "profile's stub_library)")
    p.add_argument("--stub-add", action="append", default=[], metavar="COMP",
                   help="add a component to the stub (repeatable)")
    p.add_argument("--stub-remove", action="append", default=[], metavar="COMP",
                   help="remove a component of the profile's list (repeatable)")
    p.add_argument("--stub-param", action="append", default=[],
                   metavar="NAME=VALUE", help="set a stub parameter (repeatable)")
    p.add_argument("--unsafe-no-cache-maintenance", action="store_true",
                   help="allow a linked stub with no hand-off cache maintenance "
                        "(negative-control tests only)")
    p.add_argument("--stub-table", action="store_true",
                   help="linked stub: dispatch through tables, as an ld-built "
                        "stub does, not generated code (for comparison)")
    p.add_argument("--stub-all-decoders", action="store_true",
                   help="linked stub: every decoder of the library, not only "
                        "the methods the rows use")
    p.add_argument("--stub-ld-order", action="store_true",
                   help="linked stub: sections in ld's input order, not packed "
                        "to minimise alignment padding")
    p.add_argument("--emit-stub", metavar="FILE",
                   help="also write the linked stub as its own stub ELF")
    p.add_argument("--stub", metavar="STUB.elf",
                   help="use this stub ELF instead of the profile's "
                        "(relative to the current directory)")
    p.set_defaults(func=cmd_pack)
    i = sub.add_parser("info", help="describe a stub, a packed image or a "
                                    "bundle")
    i.add_argument("file")
    i.set_defaults(func=cmd_info)
    u = sub.add_parser("unpack", help="rebuild the app ELF a packed image was "
                                      "made from")
    u.add_argument("input", metavar="PACKED.elf")
    u.add_argument("-o", "--output", required=True, metavar="APP.elf")
    u.set_defaults(func=cmd_unpack)
    c = sub.add_parser("check-library",
                       help="statically check a stub component library")
    c.add_argument("library", metavar="LIB",
                   help="an .a, a bundle directory or a bundle file")
    c.set_defaults(func=cmd_check_library)
    b = sub.add_parser("bundle", help="make a platform bundle (a .dpb, which "
                                      "is a zip) from a component library "
                                      "and its profiles")
    b.add_argument("--stub-library", required=True, metavar="LIB.a",
                   help="the component library (an .a; it is checked first)")
    b.add_argument("--profile-dir", required=True, metavar="DIR",
                   help="the directory of the platform's profile TOMLs")
    b.add_argument("--platform", required=True, metavar="NAME")
    b.add_argument("--version", required=True, metavar="V")
    b.add_argument("--default-profile", metavar="NAME",
                   help="the profile `pack` uses when none is named (required "
                        "if the directory has several profiles)")
    b.add_argument("-o", "--output", required=True, metavar="OUT.dpb")
    b.set_defaults(func=cmd_bundle)
    return ap


COMMANDS = ("pack", "info", "unpack", "check-library", "bundle")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # `daisypack.py app.elf` is `daisypack.py pack app.elf`
    if argv and argv[0] not in COMMANDS and argv[0] not in ("-h", "--help"):
        argv.insert(0, "pack")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except DaisypackError as e:
        print(f"daisypack: error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
