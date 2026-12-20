"""Build tiny synthetic ELF32 little-endian ARM files for tests."""

import struct
from dataclasses import dataclass

SHT_PROGBITS, SHT_SYMTAB, SHT_STRTAB, SHT_NOBITS = 1, 2, 3, 8
SHF_WRITE, SHF_ALLOC, SHF_EXEC = 1, 2, 4


@dataclass
class Sec:
    name: str
    vaddr: int
    data: bytes = b""
    lma: int = None          # default: == vaddr
    nobits: int = None       # size, for a NOBITS section
    flags: int = SHF_ALLOC
    group: object = None     # sections with the same group share one PT_LOAD
    shtype: int = SHT_PROGBITS
    noload: bool = False     # bytes in the file, in no PT_LOAD (e.g. attributes)


def _strtab(names):
    blob = b"\0"
    offs = {}
    for n in names:
        offs[n] = len(blob)
        # surrogateescape: a test may spell a non-UTF-8 byte as "\udcXX"
        blob += n.encode("utf-8", "surrogateescape") + b"\0"
    return blob, offs


def build_elf(secs, symbols=(), entry=0):
    """secs: list of Sec. symbols: list of (name, value, section_name)."""
    # File layout: ehdr, phdrs, section data, shstrtab, strtab, symtab, shdrs.
    loadable = [s for s in secs if s.nobits is None and not s.noload]
    groups = []  # list of lists of Sec, in order of first appearance
    keyed = {}
    for s in loadable:
        if s.group is None:
            groups.append([s])
        elif s.group in keyed:
            keyed[s.group].append(s)
        else:
            keyed[s.group] = [s]
            groups.append(keyed[s.group])
    phoff = 52
    off = phoff + 32 * len(groups)
    offsets = {}
    phdrs = []
    for g in groups:
        off = (off + 3) & ~3
        first = g[0]
        start = off
        for s in g:
            offsets[s.name] = off
            off += len(s.data)
        lma0 = first.lma if first.lma is not None else first.vaddr
        phdrs.append(struct.pack("<8I", 1, start, first.vaddr, lma0,
                                 off - start, off - start, 5, 4))
    for s in secs:
        if s.noload:
            off = (off + 3) & ~3
            offsets[s.name] = off
            off += len(s.data)
    for s in secs:
        if s.nobits is not None:
            offsets[s.name] = off
    data = bytearray()
    shstr, shoffs = _strtab([s.name for s in secs] + [".shstrtab", ".strtab", ".symtab"])
    names = [n for n, _v, _s in symbols]
    strtab, stroffs = _strtab(names)
    sec_index = {s.name: i + 1 for i, s in enumerate(secs)}
    symtab = b"\0" * 16
    for n, v, sn in symbols:
        symtab += struct.pack("<IIIBBH", stroffs[n], v, 0, 0x11, 0, sec_index[sn])

    off_shstr = (off + 3) & ~3
    off_str = off_shstr + len(shstr)
    off_sym = (off_str + len(strtab) + 3) & ~3
    off_sh = (off_sym + len(symtab) + 3) & ~3
    nsh = len(secs) + 4
    shdrs = struct.pack("<10I", *([0] * 10))
    for s in secs:
        if s.nobits is not None:
            shdrs += struct.pack("<10I", shoffs[s.name], SHT_NOBITS, s.flags | SHF_WRITE,
                                 s.vaddr, offsets[s.name], s.nobits, 0, 0, 4, 0)
        else:
            shdrs += struct.pack("<10I", shoffs[s.name], s.shtype, s.flags,
                                 s.vaddr, offsets[s.name], len(s.data), 0, 0, 4, 0)
    shstrndx = len(secs) + 1
    shdrs += struct.pack("<10I", shoffs[".shstrtab"], SHT_STRTAB, 0, 0, off_shstr,
                         len(shstr), 0, 0, 1, 0)
    shdrs += struct.pack("<10I", shoffs[".strtab"], SHT_STRTAB, 0, 0, off_str,
                         len(strtab), 0, 0, 1, 0)
    shdrs += struct.pack("<10I", shoffs[".symtab"], SHT_SYMTAB, 0, 0, off_sym,
                         len(symtab), shstrndx + 1, 1, 4, 16)

    ehdr = b"\x7fELF" + bytes([1, 1, 1, 0]) + b"\0" * 8
    ehdr += struct.pack("<HHIIIIIHHHHHH", 2, 40, 1, entry, phoff, off_sh, 0x05000000,
                        52, 32, len(groups), 40, nsh, shstrndx)
    data += ehdr + b"".join(phdrs)
    for g in groups:
        for s in g:
            data += b"\0" * (offsets[s.name] - len(data))
            data += s.data
    for s in secs:
        if s.noload:
            data += b"\0" * (offsets[s.name] - len(data))
            data += s.data
    data += b"\0" * (off_shstr - len(data)) + shstr + strtab
    data += b"\0" * (off_sym - len(data)) + symtab
    data += b"\0" * (off_sh - len(data)) + shdrs
    return bytes(data)


def write_elf(path, secs, symbols=(), entry=0):
    path.write_bytes(build_elf(secs, symbols, entry))
    return path
