#!/usr/bin/env python3
"""daisypack: post-link packager for self-loading firmware images.

Reads a normally linked ELF32 image, classifies each loadable section by its
load address (LMA) against a target profile's memory map, chooses a storage
method for the sections that load into RAM, lays out the output (entry vector,
app XIP content, stub, header, segment table, payloads) and checks it.

Done: ELF reading, LMA derivation, profile/app config, compression (stored,
LZ4, deflate), layout, checks, stub contract checks and rebasing,
.daisypack.info, the layout report (--dry-run / --map), row/image/table
CRCs, writing the output ELF (0xFF gap fill as real bytes), and `info`
(stub self-description; packed-image checks). Not yet: nothing planned.

Stdlib only. See docs/self-loading-image.md (sections 3-5) for the design.
"""

import argparse
import os
import struct
import sys
import tomllib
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


@dataclass
class Elf:
    path: str
    data: bytes
    entry: int
    segments: list
    sections: list
    symbols: dict  # name -> value (defined symbols only)
    symtab: list = field(default_factory=list)  # Symbol, by index (relocs)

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
            nm, val, _sz, info, _oth, shndx = _unpack(
                "<IIIBBH", data, sec.offset + k * 16, "symbol")
            name = _cstr(data, strsec.offset + nm) if nm else ""
            symtab.append(Symbol(name, val, info & 0xF, shndx))
            if shndx == 0 or nm == 0:
                continue
            symbols.setdefault(name, val)
        break  # one SHT_SYMTAB per file; relocations index into it
    return Elf(path, data, e_entry, segments, sections, symbols, symtab)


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


def default_profile_dirs(extra=()):
    """Search order: explicit dirs, $DAISYPACK_PROFILES, <tool dir>/profiles."""
    dirs = [Path(d) for d in extra]
    env = os.environ.get("DAISYPACK_PROFILES", "")
    dirs += [Path(d) for d in env.split(os.pathsep) if d]
    dirs.append(Path(__file__).resolve().parent / "profiles")
    return dirs


def _find_profile(name, dirs):
    for d in dirs:
        p = Path(d) / (name + ".toml")
        if p.is_file():
            return p
    searched = ", ".join(str(d) for d in dirs) or "(none)"
    raise DaisypackError(f"profile '{name}' not found; searched: {searched}")


_PROFILE_KEYS = {"description", "stub", "vectors", "extends", "memory",
                 "region", "host", "scratch"}
_MEMORY_KEYS = {"kind", "start", "size", "limit", "available", "why"}


def _load_profile_dict(path, dirs, stack):
    path = Path(path).resolve()
    if path in stack:
        chain = " -> ".join(p.stem for p in stack + [path])
        raise DaisypackError(f"profile extends cycle: {chain}")
    d = _read_toml(path)
    where = str(path)
    _check_keys(d, _PROFILE_KEYS, where)
    for tbl, keys in (("region", {"start", "limit"}),
                      ("host", {"sp_reject", "entry_accept"}),
                      ("scratch", {"memory", "place"})):
        if tbl in d:
            _check_keys(d[tbl], keys, f"{where} [{tbl}]")
    for mname, m in d.get("memory", {}).items():
        _check_keys(m, _MEMORY_KEYS, f"{where} [memory.{mname}]")
    if "stub" in d:
        d["stub"] = str((path.parent / d["stub"]).resolve())
    parent_name = d.pop("extends", None)
    if parent_name is None:
        return d
    parent_path = _find_profile(parent_name, [path.parent] + list(dirs))
    parent = _load_profile_dict(parent_path, dirs, stack + [path])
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


def _build_profile(d, name, path):
    where = f"profile {name}"
    for req in ("stub", "memory", "region"):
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
        memory[mname] = Memory(mname, m["kind"], m["start"], m["size"], limit,
                               bool(m.get("available", True)), m.get("why", ""))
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
    return Profile(name, path, d.get("description", ""), Path(d["stub"]),
                   d.get("vectors"), memory, r["start"], r["limit"],
                   _ranges(host.get("sp_reject", []), f"{where} host.sp_reject"),
                   _ranges(host.get("entry_accept", []), f"{where} host.entry_accept"),
                   scratch_mem)


_APP_KEYS = {"profile", "defaults", "sections", "app", "reserve", "region",
             "memory"}


def _check_method(m, where):
    if not isinstance(m, str) or m not in COMPRESSORS:
        raise DaisypackError(
            f"{where}: unknown method {m!r} (known: {', '.join(COMPRESSORS)})")


def _check_bool(v, where):
    if not isinstance(v, bool):
        raise DaisypackError(f"{where}: expected true or false")


def load_config(app_toml, profile_dirs=()):
    app_toml = Path(app_toml)
    d = _read_toml(app_toml)
    where = str(app_toml)
    _check_keys(d, _APP_KEYS, where)
    if "profile" not in d:
        raise DaisypackError(f"{where}: missing 'profile'")

    dirs = default_profile_dirs(profile_dirs)
    pname = d["profile"]
    if pname.endswith(".toml"):
        ppath = (app_toml.parent / pname).resolve()
        if not ppath.is_file():
            raise DaisypackError(f"profile file {ppath} not found")
    else:
        ppath = _find_profile(pname, dirs)
    prof = _build_profile(_load_profile_dict(ppath, dirs, []), ppath.stem, ppath)

    _check_keys(d.get("defaults", {}), {"method", "verify"}, f"{where} [defaults]")
    defaults = d.get("defaults", {})
    method = defaults.get("method", DEFAULT_METHOD)
    _check_method(method, f"{where} [defaults] method")
    verify = defaults.get("verify", False)
    _check_bool(verify, f"{where} [defaults] verify")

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

    return Config(app_toml, prof, method, verify, sections, vectors, reserves)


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


def _reloc_name(t):
    if t == R_ARM_ABS32:
        return "R_ARM_ABS32"
    return R_ARM_PCREL.get(t, f"type {t}")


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


def plan(elf, config, stub):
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
                 sorted(xip, key=lambda s: s.lma))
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


def build_output(elf, lay):
    """The output ELF's bytes: a fresh header, program headers and file
    layout. Input sections keep their order and indices; .daisypack (and the
    vector and fill sections, if any) are appended."""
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
    shoff = align(pos, 4)
    out += bytes(shoff - len(out))
    for r in raw + [r for r, _ in new]:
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
                                phnum, 40, len(raw) + len(new), e_shstrndx)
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

def format_report(lay):
    prof = lay.profile
    out = []
    out.append(f"region     {hexa(lay.region_start)} .. {hexa(lay.region_limit)}"
               f"   (profile {prof.name})")
    out.append(f"vector     {hexa(lay.vector_addr)} .. {hexa(lay.vector_addr + 8)}"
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

def cmd_pack(args):
    if not args.dry_run and not args.output:
        raise DaisypackError("pack: -o OUT.elf is required (or use --dry-run)")
    config = load_config(args.config, args.profile_dir)
    if args.stub:
        # Override the profile's stub (stub development, in-tree builds).
        # Relative to the cwd; an explicit stub must exist, even for a dry run.
        stub_path = Path(args.stub).resolve()
        if not stub_path.is_file():
            raise DaisypackError(f"--stub {args.stub}: not found")
        config.profile.stub = stub_path
    elf = read_elf(args.input)
    stub = load_stub(config.profile, args.dry_run)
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


def cmd_info(args):
    try:
        elf = read_elf(args.file)
    except DaisypackError as e:
        if "not an ELF file" in str(e):
            raise DaisypackError(f"{args.file}: neither a stub nor a packed "
                                 f"image (not an ELF file)") from None
        raise
    if any(s.name == ".daisypack.info" for s in elf.sections):
        sys.stdout.write(format_stub_info(read_stub(args.file)))
        return 0
    pi = inspect_packed(elf)
    if pi is None:
        raise DaisypackError(f"{args.file}: neither a stub (no .daisypack.info "
                             f"section) nor a packed image (no stub head "
                             f"reached from the vector at the lowest PT_LOAD)")
    text, ok = format_packed_info(pi)
    sys.stdout.write(text)
    return 0 if ok else 1


def build_parser():
    ap = argparse.ArgumentParser(prog="daisypack", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pack", help="pack an ELF")
    p.add_argument("input", metavar="IN.elf")
    p.add_argument("-c", "--config", required=True, metavar="APP.toml")
    p.add_argument("-o", "--output", metavar="OUT.elf")
    p.add_argument("--dry-run", action="store_true",
                   help="print the layout only; write nothing")
    p.add_argument("--map", metavar="FILE", help="also write the layout report")
    p.add_argument("--profile-dir", action="append", default=[], metavar="DIR",
                   help="extra profile search directory (repeatable)")
    p.add_argument("--stub", metavar="STUB.elf",
                   help="use this stub ELF instead of the profile's "
                        "(relative to the current directory)")
    p.set_defaults(func=cmd_pack)
    i = sub.add_parser("info", help="describe a stub or packed image")
    i.add_argument("file")
    i.set_defaults(func=cmd_info)
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except DaisypackError as e:
        print(f"daisypack: error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
