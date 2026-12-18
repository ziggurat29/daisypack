"""Build tiny synthetic stub ELFs (linked at 0, with -q style relocations)
for testing the packer's stub checks and rebase without an ARM toolchain.

The image is: the stub head (B.N, 0, 'DPAK', header word), some filler code,
then one literal per scratch symbol. Relocations: the header word is an
R_ARM_ABS32 against daisypack_end; each scratch literal is an R_ARM_ABS32
against its absolute (SHN_ABS, value 0) symbol; one R_ARM_THM_CALL inside.
"""

import struct

SHT_PROGBITS, SHT_SYMTAB, SHT_STRTAB, SHT_RELA, SHT_NOBITS, SHT_REL = 1, 2, 3, 4, 8, 9
SHF_WRITE, SHF_ALLOC, SHF_EXEC = 1, 2, 4
SHN_ABS = 0xFFF1
R_ARM_ABS32, R_ARM_THM_CALL = 2, 10

INFO_FMT = "<4sHHII8I32s"


def info_blob(methods=(0, 1, 2, 4), stack=200, work=None, ident="synthetic",
              abi=1, magic=b"DPKI", size=80):
    w = list(work or [0] * 8)
    bits = 0
    for m in methods:
        bits |= 1 << m
    return struct.pack(INFO_FMT, magic, abi, size, bits, stack, *w,
                       ident.encode())


def build_stub(code_words=4, info=None, extra_relocs=(), head=None,
               rel_type=SHT_REL, entry_value=1, end_delta=0, bss=0,
               info_flags=0, scratch=("daisypack_stack_top", "daisypack_work"),
               scratch_values=None, emit_relocs=True):
    """Return (elf_bytes, layout) where layout maps names to image offsets.

    extra_relocs: (offset, type, symbol_name) added to .rel.text; symbol_name
    may be one of the defined names, or "undef" (an undefined symbol).
    """
    img = bytearray(head if head is not None else
                    struct.pack("<HH4sI", 0xE004, 0, b"DPAK", 0))
    lay = {"header_word": 8, "code": len(img)}
    img += struct.pack("<H", 0xBF00) * (2 * code_words)   # NOPs
    call_at = len(img)
    img += struct.pack("<HH", 0xF7FF, 0xFFFE)             # bl . (in-stub)
    for s in scratch:
        lay[s] = len(img)
        img += struct.pack("<I", 0)
    size = len(img)
    assert size % 4 == 0
    if head is None:
        struct.pack_into("<I", img, 8, size)   # header word = daisypack_end at 0

    # Symbols: 0 null, 1 section(.text), 2 entry, 3 end, 4.. scratch, undef.
    names = ["daisypack_entry", "daisypack_end"] + list(scratch) + ["undef_sym"]
    strtab = b"\0"
    stroff = {}
    for n in names:
        stroff[n] = len(strtab)
        strtab += n.encode() + b"\0"
    sv = scratch_values or {}
    syms = [struct.pack("<IIIBBH", 0, 0, 0, 0, 0, 0),
            struct.pack("<IIIBBH", 0, 0, 0, 3, 0, 1),                 # STT_SECTION
            struct.pack("<IIIBBH", stroff["daisypack_entry"], entry_value, 0,
                        0x12, 0, 1),
            struct.pack("<IIIBBH", stroff["daisypack_end"], size + end_delta, 0,
                        0x10, 0, 1)]
    symidx = {"daisypack_entry": 2, "daisypack_end": 3, "section": 1}
    for s in scratch:
        symidx[s] = len(syms)
        syms.append(struct.pack("<IIIBBH", stroff[s], sv.get(s, 0), 0, 0x10, 0,
                                SHN_ABS))
    symidx["undef"] = len(syms)
    syms.append(struct.pack("<IIIBBH", stroff["undef_sym"], 0, 0, 0x10, 0, 0))
    symtab = b"".join(syms)

    rels = []
    if emit_relocs:
        rels.append((8, R_ARM_ABS32, symidx["daisypack_end"]))
        rels.append((call_at, R_ARM_THM_CALL, symidx["daisypack_entry"]))
        for s in scratch:
            rels.append((lay[s], R_ARM_ABS32, symidx[s]))
    for off, t, sname in extra_relocs:
        rels.append((off, t, symidx[sname]))
    entsz = 12 if rel_type == SHT_RELA else 8
    rel = b"".join(struct.pack("<II", o, (i << 8) | t) +
                   (b"\0\0\0\0" if rel_type == SHT_RELA else b"")
                   for o, t, i in rels)

    info = info_blob() if info is None else info
    # Sections: 0 null, 1 .text, 2 .rel.text, 3 .daisypack.info, 4 .bss?,
    # then .shstrtab, .strtab, .symtab.
    secnames = [".text", ".rel.text", ".daisypack.info", ".bss",
                ".shstrtab", ".strtab", ".symtab"]
    shstr = b"\0"
    shoff = {}
    for n in secnames:
        shoff[n] = len(shstr)
        shstr += n.encode() + b"\0"

    ehsize, phsize = 52, 32
    off_text = 0x100
    off_rel = off_text + size
    off_info = (off_rel + len(rel) + 3) & ~3
    off_shstr = off_info + len(info)
    off_str = off_shstr + len(shstr)
    off_sym = (off_str + len(strtab) + 3) & ~3
    off_sh = (off_sym + len(symtab) + 3) & ~3

    i_text, i_rel, i_info, i_bss, i_shstr, i_str, i_sym = range(1, 8)
    sh = [struct.pack("<10I", *([0] * 10)),
          struct.pack("<10I", shoff[".text"], SHT_PROGBITS, SHF_ALLOC | SHF_EXEC,
                      0, off_text, size, 0, 0, 4, 0),
          struct.pack("<10I", shoff[".rel.text"], rel_type, 0x40, 0, off_rel,
                      len(rel), i_sym, i_text, 4, entsz),
          struct.pack("<10I", shoff[".daisypack.info"], SHT_PROGBITS, info_flags,
                      0, off_info, len(info), 0, 0, 4, 0),
          struct.pack("<10I", shoff[".bss"], SHT_NOBITS, SHF_ALLOC | SHF_WRITE,
                      size, off_info, bss, 0, 0, 4, 0),
          struct.pack("<10I", shoff[".shstrtab"], SHT_STRTAB, 0, 0, off_shstr,
                      len(shstr), 0, 0, 1, 0),
          struct.pack("<10I", shoff[".strtab"], SHT_STRTAB, 0, 0, off_str,
                      len(strtab), 0, 0, 1, 0),
          struct.pack("<10I", shoff[".symtab"], SHT_SYMTAB, 0, 0, off_sym,
                      len(symtab), i_str, 2, 4, 16)]
    phdr = struct.pack("<8I", 1, off_text, 0, 0, size, size + bss, 5, 4)
    ehdr = (b"\x7fELF" + bytes([1, 1, 1, 0]) + b"\0" * 8 +
            struct.pack("<HHIIIIIHHHHHH", 2, 40, 1, entry_value, ehsize,
                        off_sh, 0x05000000, ehsize, phsize, 1, 40, len(sh),
                        i_shstr))
    out = bytearray(ehdr + phdr)
    out += b"\0" * (off_text - len(out)) + img
    out += rel
    out += b"\0" * (off_info - len(out)) + info + shstr + strtab
    out += b"\0" * (off_sym - len(out)) + symtab
    out += b"\0" * (off_sh - len(out)) + b"".join(sh)
    lay["size"] = size
    lay["call"] = call_at
    return bytes(out), lay


def write_stub(path, **kw):
    data, lay = build_stub(**kw)
    path.write_bytes(data)
    return path, lay
