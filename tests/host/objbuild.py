"""Build tiny synthetic stub components (relocatable ELF32 ARM objects) and
ar archives of them, for testing the stub linker's selection rules and
check-library without an ARM toolchain.

A component is described by its metadata records and a few functions. Each
function is `bl` to each of its callees, then `bx lr`; it is not meant to
run, only to be linked. Hooks and decoders are registered the way
daisypack_comp.h does it (a section per hook or decoder, an R_ARM_ABS32 to
the function), and parameters are 4-byte .rodata words.
"""

import struct

SHT_PROGBITS, SHT_SYMTAB, SHT_STRTAB, SHT_REL = 1, 2, 3, 9
SHF_ALLOC, SHF_EXEC, SHF_WRITE = 2, 4, 1
STB_LOCAL, STB_GLOBAL = 0, 1
STT_NOTYPE, STT_OBJECT, STT_FUNC, STT_SECTION = 0, 1, 2, 3
R_ARM_ABS32, R_ARM_THM_CALL = 2, 10


def record(**kv):
    return "".join(f"{k}={v}\n" for k, v in kv.items())


SHT_ARM_ATTRIBUTES = 0x70000003


def _uleb(v):
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        out.append(b | (0x80 if v else 0))
        if not v:
            return bytes(out)


def arm_attrs(arch=13, profile=0x4D, fp=0, cpu_name="7E-M"):
    """The bytes of an .ARM.attributes section: the "aeabi" vendor subsection
    with one file-scope attributes block. Tag_CPU_arch is `arch` (10 v7-M, 13
    v7E-M), Tag_CPU_arch_profile `profile` (None: left out), Tag_FP_arch `fp`
    (0: left out). A Tag_compatibility (32) and a Tag_conformance (67) follow,
    so the reader's string and ULEB cases are exercised."""
    body = bytearray()
    body += _uleb(5) + cpu_name.encode() + b"\0"
    body += _uleb(6) + _uleb(arch)
    if profile is not None:
        body += _uleb(7) + _uleb(profile)
    body += _uleb(9) + _uleb(2)
    if fp:
        body += _uleb(10) + _uleb(fp)
    body += _uleb(32) + _uleb(1) + b"gnu\0"
    body += _uleb(67) + b"2.09\0"
    sub = bytes([1]) + struct.pack("<I", 5 + len(body)) + bytes(body)
    vendor = b"aeabi\0"
    return b"A" + struct.pack("<I", 4 + len(vendor) + len(sub)) + vendor + sub


def component(name, version=1, stack=0, work=0, funcs=(), hooks=(), decoders=(),
              params=(), extra="", records=None, writable=0, main=True,
              attrs=None):
    """A component object's bytes.

    funcs:    (symbol, callees, global) -- callees: symbols to `bl`
    hooks:    (phase, order5, function)
    decoders: (method, function)
    params:   (symbol, default)
    extra:    more key=value lines for the main record
    records:  replace the generated records entirely (list of strings)
    writable: add a .data section of this many bytes
    attrs:    kwargs of arm_attrs() to add an .ARM.attributes section
    """
    if records is None:
        recs = []
        if main:
            recs.append(f"name={name}\n" + record(version=version, stack=stack,
                                                  work=work, leaves="nothing",
                                                  desc=f"test {name}") + extra)
        for ph, order, _fn in hooks:
            recs.append(f"name={name}\nphase={ph}\norder={order}\n")
        for m, _fn in decoders:
            recs.append(f"name={name}\nmethod={m:02d}\n")
    else:
        recs = records
    secs = []   # [name, type, flags, data, align, link, info, entsize]

    def add(nm, ty, fl, data, al=1, link=0, info=0, es=0):
        secs.append([nm, ty, fl, bytearray(data), al, link, info, es])
        return len(secs)        # section index (null is 0)

    syms = [(0, 0, 0, 0, 0)]    # (name, value, size, info, shndx)
    relsec = {}                 # target section index -> [(off, type, sym)]
    names = []
    defined = {}
    fsec = {}
    for fn, callees, glob in funcs:
        code = b"".join(b"\x00\xf0\x00\xf8" for _ in callees) + b"\x70\x47"
        si = add(f".text.{fn}", SHT_PROGBITS, SHF_ALLOC | SHF_EXEC, code, 2)
        fsec[fn] = si
        defined[fn] = (si, glob)
        relsec[si] = [(4 * k, R_ARM_THM_CALL, c) for k, c in enumerate(callees)]
    for p, dflt in params:
        si = add(f".rodata.{p}", SHT_PROGBITS, SHF_ALLOC, struct.pack("<I", dflt), 4)
        defined[p] = (si, True)
    for ph, order, fn in hooks:
        si = add(f".daisypack.fn.{ph}.{order}.{name}", SHT_PROGBITS, SHF_ALLOC,
                 bytes(4), 4)
        relsec[si] = [(0, R_ARM_ABS32, fn)]
    for m, fn in decoders:
        si = add(f".daisypack.dec.{m:02d}", SHT_PROGBITS, SHF_ALLOC,
                 struct.pack("<II", m, 0), 4)
        relsec[si] = [(4, R_ARM_ABS32, fn)]
    if writable:
        add(".data", SHT_PROGBITS, SHF_ALLOC | SHF_WRITE, bytes(writable), 4)
    blob = b"".join(r.encode() + b"\0" for r in recs)
    if blob:
        add(".daisypack.comp", SHT_PROGBITS, SHF_ALLOC, blob, 1)
    if attrs is not None:
        add(".ARM.attributes", SHT_ARM_ATTRIBUTES, 0, arm_attrs(**attrs), 1)

    # symbols: section symbols, local definitions, then globals (defined and
    # undefined)
    strtab = bytearray(b"\0")

    def sname(s):
        o = len(strtab)
        strtab.extend(s.encode() + b"\0")
        return o
    symidx = {}
    for i in range(1, len(secs) + 1):
        syms.append((0, 0, 0, STT_SECTION, i))
    for nm, (si, glob) in defined.items():
        if not glob:
            symidx[nm] = len(syms)
            syms.append((sname(nm), 1 if nm in fsec else 0, 2 if nm in fsec else 4,
                         (STB_LOCAL << 4) | (STT_FUNC if nm in fsec else STT_OBJECT), si))
    nlocal = len(syms)
    for nm, (si, glob) in defined.items():
        if glob:
            symidx[nm] = len(syms)
            syms.append((sname(nm), 1 if nm in fsec else 0, 2 if nm in fsec else 4,
                         (STB_GLOBAL << 4) | (STT_FUNC if nm in fsec else STT_OBJECT), si))
    for lst in relsec.values():
        for _o, _t, s in lst:
            if s not in symidx:
                symidx[s] = len(syms)
                syms.append((sname(s), 0, 0, (STB_GLOBAL << 4) | STT_NOTYPE, 0))
    nsecs_before = len(secs)
    symtab_index = nsecs_before + len(relsec) + 1
    for tgt, lst in relsec.items():
        if not lst:
            continue
        data = b"".join(struct.pack("<II", o, symidx[s] << 8 | t) for o, t, s in lst)
        add(".rel" + secs[tgt - 1][0], SHT_REL, 0, data, 4, 0, tgt, 8)
    symtab_index = len(secs) + 1
    for s in secs:
        if s[1] == SHT_REL:
            s[5] = symtab_index
    symdata = b"".join(struct.pack("<IIIBBH", n, v, sz, info, 0, sh)
                       for n, v, sz, info, sh in syms)
    add(".symtab", SHT_SYMTAB, 0, symdata, 4, symtab_index + 1, nlocal, 16)
    add(".strtab", SHT_STRTAB, 0, strtab, 1)
    shstr = bytearray(b"\0")
    offs = []
    for s in secs:
        offs.append(len(shstr))
        shstr.extend(s[0].encode() + b"\0")
    offs.append(len(shstr))
    shstr.extend(b".shstrtab\0")
    secs.append([".shstrtab", SHT_STRTAB, 0, shstr, 1, 0, 0, 0])

    out = bytearray(52)
    hdrs = [bytes(40)]
    for (nm, ty, fl, data, al, link, info, es), no in zip(secs, offs):
        pos = (len(out) + al - 1) // al * al
        out += bytes(pos - len(out))
        out += data
        hdrs.append(struct.pack("<10I", no, ty, fl, 0, pos, len(data), link,
                                info, al, es))
    shoff = (len(out) + 3) & ~3
    out += bytes(shoff - len(out))
    out += b"".join(hdrs)
    out[0:52] = (b"\x7fELF\x01\x01\x01" + bytes(9) +
                 struct.pack("<HHIIIIIHHHHHH", 1, 40, 1, 0, 0, shoff, 0x05000000,
                             52, 0, 0, 40, len(hdrs), len(hdrs) - 1))
    return bytes(out)


def archive(members, symtab=True):
    """A GNU ar archive of [(name, bytes)]: names longer than 15 characters
    go in the "//" table; an (empty) "/" symbol index first if `symtab`."""
    out = bytearray(b"!<arch>\n")

    def member(name, body):
        hdr = (name.ljust(16) + "0".ljust(12) + "0".ljust(6) + "0".ljust(6) +
               "644".ljust(8) + str(len(body)).ljust(10) + "`\n").encode()
        assert len(hdr) == 60
        out.extend(hdr + body)
        if len(body) & 1:
            out.extend(b"\n")
    if symtab:
        member("/", struct.pack(">I", 0))
    longs = bytearray()
    names = []
    for n, _b in members:
        if len(n) + 1 > 16:
            names.append(f"/{len(longs)}")
            longs.extend(n.encode() + b"/\n")
        else:
            names.append(n + "/")
    if longs:
        member("//", bytes(longs))
    for nm, (_n, body) in zip(names, members):
        member(nm, body)
    return bytes(out)


def head_obj(attrs=None):
    """A minimal head: daisypack_entry, `b.n` over 'DPAK' and the header
    word (an R_ARM_ABS32 against daisypack_end), `bl daisypack_core`, and a
    literal against the scratch symbol daisypack_stack_top."""
    code = bytearray(struct.pack("<HH4sI", 0xE004, 0, b"DPAK", 0))
    code += b"\x00\xf0\x00\xf8"           # bl daisypack_core
    code += b"\x00\xbf\x00\xbf"           # nops: pad to 4
    code += struct.pack("<I", 0)          # .word daisypack_stack_top
    rels = [(8, R_ARM_ABS32, "daisypack_end"), (12, R_ARM_THM_CALL, "daisypack_core"),
            (20, R_ARM_ABS32, "daisypack_stack_top")]
    return _raw_obj("head", ".daisypack.head", bytes(code), rels,
                    "name=head\nversion=1\nstack=0\nwork=0\nleaves=x\ndesc=head\n",
                    "daisypack_entry", attrs)


def _raw_obj(comp, secname, code, rels, rec, fsym, attrs=None):
    strtab = bytearray(b"\0")

    def sname(s):
        o = len(strtab)
        strtab.extend(s.encode() + b"\0")
        return o
    syms = [(0, 0, 0, 0, 0), (0, 0, 0, STT_SECTION, 1)]
    nlocal = 2
    syms.append((sname(fsym), 1, len(code), (STB_GLOBAL << 4) | STT_FUNC, 1))
    idx = {fsym: 2}
    for _o, _t, s in rels:
        if s not in idx:
            idx[s] = len(syms)
            syms.append((sname(s), 0, 0, (STB_GLOBAL << 4) | STT_NOTYPE, 0))
    reldata = b"".join(struct.pack("<II", o, idx[s] << 8 | t) for o, t, s in rels)
    symdata = b"".join(struct.pack("<IIIBBH", n, v, sz, info, 0, sh)
                       for n, v, sz, info, sh in syms)
    blob = rec.encode() + b"\0"
    secs = [(secname, SHT_PROGBITS, SHF_ALLOC | SHF_EXEC, code, 4, 0, 0, 0),
            (".rel" + secname, SHT_REL, 0, reldata, 4, 4, 1, 8),
            (".daisypack.comp", SHT_PROGBITS, SHF_ALLOC, blob, 1, 0, 0, 0),
            (".symtab", SHT_SYMTAB, 0, symdata, 4, 5, nlocal, 16),
            (".strtab", SHT_STRTAB, 0, bytes(strtab), 1, 0, 0, 0)]
    if attrs is not None:
        secs.append((".ARM.attributes", SHT_ARM_ATTRIBUTES, 0,
                     arm_attrs(**attrs), 1, 0, 0, 0))
    shstr = bytearray(b"\0")
    offs = []
    for s in secs:
        offs.append(len(shstr))
        shstr.extend(s[0].encode() + b"\0")
    offs.append(len(shstr))
    shstr.extend(b".shstrtab\0")
    secs.append((".shstrtab", SHT_STRTAB, 0, bytes(shstr), 1, 0, 0, 0))
    out = bytearray(52)
    hdrs = [bytes(40)]
    for (nm, ty, fl, data, al, link, info, es), no in zip(secs, offs):
        pos = (len(out) + al - 1) // al * al
        out += bytes(pos - len(out))
        out += data
        hdrs.append(struct.pack("<10I", no, ty, fl, 0, pos, len(data), link,
                                info, al, es))
    shoff = (len(out) + 3) & ~3
    out += bytes(shoff - len(out))
    out += b"".join(hdrs)
    out[0:52] = (b"\x7fELF\x01\x01\x01" + bytes(9) +
                 struct.pack("<HHIIIIIHHHHHH", 1, 40, 1, 0, 0, shoff, 0x05000000,
                             52, 0, 0, 40, len(hdrs), len(hdrs) - 1))
    return bytes(out)


def core(callees=("daisypack_fail", "dp_run_entry", "dp_decode"), attrs=None):
    return component("core", stack=16, attrs=attrs,
                     funcs=[("daisypack_core", list(callees), True)])


def basic_library(*extra, attrs=None):
    """head, core, a failure component and a decoder, plus `extra`
    [(member name, bytes)]. `attrs` (kwargs of arm_attrs()) gives every
    member of the basic set build attributes."""
    members = [("head.o", head_obj(attrs)), ("core.o", core(attrs=attrs)),
               ("fail.o", component("fail", extra="provides=daisypack_fail\n",
                                    funcs=[("daisypack_fail", [], True)],
                                    attrs=attrs)),
               ("dispatch.o", component("dispatch", extra="role=dispatch\n",
                                        funcs=[("dp_run_entry", [], True),
                                               ("dp_decode", [], True)],
                                        attrs=attrs)),
               ("dec_one.o", component("dec_one", funcs=[("dec1", [], False)],
                                       decoders=[(1, "dec1")], attrs=attrs))]
    return members + list(extra)
