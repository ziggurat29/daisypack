"""Tests for the template stub: rebasing, size, and end-to-end loading in an
emulator.

They need the stub built (see src/stubs/template/README.md) and the unicorn
package; they skip cleanly without either. The packed image is built here in
Python, since these tests cover the stub, not the packer's output writer.
"""

import random
import struct
from pathlib import Path

import pytest

pytest.importorskip("unicorn")

import daisypack  # noqa: E402
import stubemu  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_SP  # noqa: E402
from stubemu import (FILL, FLASH_BASE, STACK_TOP, VTOR, WORK, Emu,  # noqa: E402
                     crc32)

ROOT = Path(__file__).resolve().parents[2]
SCRATCH = {"daisypack_stack_top": STACK_TOP, "daisypack_work": WORK}

APP_VECTORS = 0x24000000
APP_RESET = 0x24000100          # the stop address; the Thumb bit is added
APP_SP = 0x20010000

# failure reasons (src/stubs/common/daisypack_stub.h)
F_MAGIC, F_VERSION, F_HDR_SIZE, F_SEG_SIZE = 1, 2, 3, 4
F_TABLE_CRC, F_METHOD, F_DECODE, F_ROW_CRC = 5, 6, 7, 8

LZ4 = daisypack.COMPRESSORS["lz4"][1]


@pytest.fixture(scope="module")
def built():
    elf, ref = stubemu.require_stub(ROOT)
    return elf, ref


@pytest.fixture(scope="module")
def stub(built):
    return daisypack.read_stub(built[0])


@pytest.fixture(scope="module")
def syms(built):
    return stubemu.read_elf_symbols(built[0])


# ---------------------------------------------------------------------------
# Static checks on the stub ELF

def test_rebase_matches_ld(built, stub):
    elf, ref = built
    rebased = daisypack.rebase_stub(stub, 0x90041234, SCRATCH)
    va, want = stubemu.read_elf_load(ref)
    assert va == 0x90041234
    assert len(rebased) == len(want)
    assert bytes(rebased) == want


def test_info_and_size(stub, capsys):
    info = stub.info
    assert info.abi == 1
    methods = info.methods
    if isinstance(methods, int):
        methods = {n for n in range(32) if methods >> n & 1}
    assert set(methods) == {0, 1, 2, 4}
    assert list(info.work) == [0] * 8
    assert info.id == "template"
    assert info.stack % 8 == 0 and info.stack >= 48
    with capsys.disabled():
        print(f"\n[stub] loadable size {stub.size} B, stack {info.stack} B")
    assert stub.size < 1024
    assert stub.entry_off == 0


# ---------------------------------------------------------------------------
# Image builder

class Image:
    """A packed image laid into an Emu's flash, ready to run."""

    def __init__(self, emu, stub, syms, rows, *, header=None, base=FLASH_BASE):
        self.emu = emu
        stub_base = base + 8
        assert stub_base % 4 == 0
        self.stub_base = stub_base
        # the work area sits below the stack's room, as the packer lays them out;
        # a stub whose decoders need more than the reference gap gets it moved down
        need = (sum(stub.info.work) + stub.info.stack + 7) & ~7
        scratch = dict(SCRATCH, daisypack_work=min(
            WORK, (STACK_TOP - need) & ~3))
        code = daisypack.rebase_stub(stub, stub_base, scratch)
        self.header_addr = stub_base + stub.size
        self.table_addr = self.header_addr + daisypack.HEADER_SIZE
        pos = (self.table_addr + daisypack.ROW_SIZE * len(rows) + 3) & ~3
        table = bytearray()
        payloads = bytearray()
        for r in rows:
            src, src_size = r.get("src", 0), 0
            if r.get("payload"):
                src, src_size = pos + len(payloads), len(r["payload"])
                payloads += r["payload"]
                payloads += bytes(-len(payloads) % 4)
            table += struct.pack(daisypack.ROW_FMT, r["lma"], r["size"], src,
                                 r.get("src_size", src_size), r["method"],
                                 r.get("flags", 0), 0, r.get("crc", 0))
        end = pos + len(payloads)
        h = dict(magic=daisypack.MAGIC, version=1, header_size=36,
                 app_vectors=APP_VECTORS, app_reset=APP_RESET | 1, flags=0,
                 seg_count=len(rows), seg_size=24, image_size=end - base,
                 image_crc=0, table_crc=0)
        h.update(header or {})

        def pack(h):
            return struct.pack(daisypack.HEADER_FMT, *h.values())

        if "table_crc" not in (header or {}):
            h["table_crc"] = crc32(bytes(table), crc32(pack(h)))
        self.table = bytes(table)
        flash = emu.uc.mem_write
        flash(base, struct.pack("<II", STACK_TOP, stub_base | 1))
        flash(stub_base, bytes(code))
        flash(self.header_addr, pack(h))
        flash(self.table_addr, self.table)
        flash(pos, bytes(payloads))
        self.syms = {k: stub_base + (v & ~1) for k, v in syms.items()}

    def run(self):
        """Run; returns ('app' | 'fail', reason or None)."""
        emu = self.emu
        base_word = emu.uc.mem_read(FLASH_BASE, 8)
        sp0, entry = struct.unpack("<II", bytes(base_word))
        stops = {"app": APP_RESET,
                 "fail": self.syms["daisypack_fail"]}
        got = emu.run(entry, stops, sp=sp0)
        assert got is not None, "stub did not finish (instruction cap)"
        if got == "fail":
            return got, emu.uc.reg_read(UC_ARM_REG_R0)
        return got, None

    def mem(self, addr, n):
        return bytes(self.emu.uc.mem_read(addr, n))


def row_vectors():
    """Row 0: the app's vector table, with a little filler."""
    data = struct.pack("<II", APP_SP, APP_RESET | 1) + bytes(range(1, 249))
    return data


def stored(lma, data, **kw):
    return dict(lma=lma, size=len(data), method=1, payload=data, **kw), data


def lz4row(lma, data, **kw):
    return dict(lma=lma, size=len(data), method=2, payload=LZ4(data), **kw), data


def zero(lma, size, **kw):
    return dict(lma=lma, size=size, method=4, **kw), bytes(size)


def check_success(img, expect):
    got, reason = img.run()
    assert (got, reason) == ("app", None)
    for addr, data in expect:
        assert img.mem(addr, len(data)) == data, hex(addr)
    assert struct.unpack("<I", img.mem(VTOR, 4))[0] == APP_VECTORS
    assert img.emu.uc.reg_read(UC_ARM_REG_SP) == APP_SP


def make(rows_exp, stub, syms, **kw):
    emu = Emu.get()
    rows = [r for r, _ in rows_exp]
    img = Image(emu, stub, syms, rows, **kw)
    return img, [(r["lma"], d) for r, d in rows_exp]


# ---------------------------------------------------------------------------
# End to end

def test_mixed_methods(stub, syms):
    rnd = random.Random(1)
    vec = row_vectors()
    lz = (b"a" * 400 + b"abc" * 200 + b"0123456789" * 3
          + bytes(rnd.randrange(256) for _ in range(700))   # long literals
          + b"tail" * 50)
    rows = [
        stored(APP_VECTORS, vec),
        lz4row(0x24001000, lz),
        zero(0x24002000, 0x300),
        stored(0x20000000, bytes(range(17))),               # odd size
        stored(0x20000101, bytes(range(33))),               # unaligned lma
        lz4row(0x20000400, b"x" * 1000),
    ]
    img, exp = make(rows, stub, syms)
    check_success(img, exp)
    # zero-fill really wrote zeros over the fill pattern
    assert img.mem(0x24002000, 0x300) == bytes(0x300)
    # nothing written just past a stored/LZ4 row
    assert img.mem(0x24001000 + len(lz), 4) == bytes([FILL]) * 4
    assert img.mem(0x20000000 + 17, 4) == bytes([FILL]) * 4


def test_large_mix(stub, syms):
    rnd = random.Random(2)
    chunks = []
    while sum(map(len, chunks)) < 100_000:
        if rnd.random() < 0.5:
            chunks.append(bytes(rnd.randrange(256) for _ in range(rnd.randrange(50, 900))))
        else:
            chunks.append(bytes([rnd.randrange(256)]) * rnd.randrange(20, 700)
                          + rnd.choice([b"abcd", b"xy", b"hello world"]) * rnd.randrange(5, 80))
    big = b"".join(chunks)[:100_000]
    rows = [stored(APP_VECTORS, row_vectors()),
            lz4row(0x24010000, big),
            stored(0x24040000, big[:20_000])]
    img, exp = make(rows, stub, syms)
    check_success(img, exp)


def test_verify_pass(stub, syms):
    vec = row_vectors()
    data = bytes(range(256)) * 4
    rows = [stored(APP_VECTORS, vec),
            lz4row(0x24001000, data, flags=1, crc=crc32(data)),
            (dict(lma=0x24002000, size=0, method=0, flags=1, crc=0), b""),
            ]
    img, exp = make(rows, stub, syms)
    check_success(img, exp)


def test_verify_fail(stub, syms):
    data = bytes(range(256)) * 4
    rows = [stored(APP_VECTORS, row_vectors()),
            lz4row(0x24001000, data, flags=1, crc=crc32(data) ^ 1)]
    img, _ = make(rows, stub, syms)
    assert img.run() == ("fail", F_ROW_CRC)


def test_corrupted_table(stub, syms):
    rows = [stored(APP_VECTORS, row_vectors()),
            lz4row(0x24001000, b"hello" * 40)]
    img, _ = make(rows, stub, syms)
    img.emu.uc.mem_write(img.table_addr + 30, b"\x55")   # a row's reserved byte
    assert img.run() == ("fail", F_TABLE_CRC)


def test_corrupted_header_field_caught_by_table_crc(stub, syms):
    rows = [stored(APP_VECTORS, row_vectors())]
    img, _ = make(rows, stub, syms)
    img.emu.uc.mem_write(img.header_addr + 14, b"\x77")  # app_reset, byte 2
    assert img.run() == ("fail", F_TABLE_CRC)


@pytest.mark.parametrize("method", [3, 5, 9, 255])
def test_bad_method(stub, syms, method):
    rows = [stored(APP_VECTORS, row_vectors())[0],
            dict(lma=0x24001000, size=8, method=method, payload=b"12345678")]
    img, _ = make([(rows[0], b""), (rows[1], b"")], stub, syms)
    assert img.run() == ("fail", F_METHOD)


@pytest.mark.parametrize("hdr,reason", [
    (dict(magic=b"SLI2"), F_MAGIC),
    (dict(version=2), F_VERSION),
    (dict(header_size=32), F_HDR_SIZE),
    (dict(seg_size=20), F_SEG_SIZE),
])
def test_bad_header(stub, syms, hdr, reason):
    rows = [stored(APP_VECTORS, row_vectors())]
    img, _ = make(rows, stub, syms, header=hdr)
    assert img.run() == ("fail", reason)


def test_stored_size_mismatch(stub, syms):
    rows = [(dict(lma=APP_VECTORS, size=100, method=1, payload=b"x" * 99), b"")]
    img, _ = make(rows, stub, syms)
    assert img.run() == ("fail", F_DECODE)


@pytest.mark.parametrize("kind", ["match", "literal", "short"])
def test_lz4_size_mismatch_never_overruns(stub, syms, kind):
    rnd = random.Random(3)
    lma = 0x24001000
    if kind == "match":
        full, size = b"abcdefgh" * 40, 50       # a long match crosses `size`
    elif kind == "literal":
        full, size = bytes(rnd.randrange(256) for _ in range(100)), 50
    else:
        full, size = b"abcdefgh" * 40, 400      # decodes short
    rows = [stored(APP_VECTORS, row_vectors())[0],
            dict(lma=lma, size=size, method=2, payload=LZ4(full))]
    img, _ = make([(rows[0], b""), (rows[1], b"")], stub, syms)
    assert img.run() == ("fail", F_DECODE)
    assert img.mem(lma + size, 64) == bytes([FILL]) * 64


# ---------------------------------------------------------------------------
# The LZ4 decoder on its own, against the packer's reference decoder

@pytest.fixture
def lz4env(stub, syms):
    emu = Emu.get()
    base = FLASH_BASE
    emu.uc.mem_write(base, bytes(daisypack.rebase_stub(stub, base, SCRATCH)))
    fn = base + (syms["dp_lz4"] & ~1)
    src, dst = 0x24000000, 0x24010000

    def run(block, size, dst_pad=64):
        emu.uc.mem_write(dst - 16, bytes([FILL]) * (size + dst_pad + 32))
        emu.uc.mem_write(src, bytes(block) + b"\xEE" * 8)
        r = emu.call(fn, [src, len(block), dst, size])
        out = bytes(emu.uc.mem_read(dst, size))
        past = bytes(emu.uc.mem_read(dst + size, dst_pad))
        assert past == bytes([FILL]) * dst_pad, "wrote past dst_size"
        assert bytes(emu.uc.mem_read(dst - 16, 16)) == bytes([FILL]) * 16
        return r, out

    return run


def ref(block, size):
    try:
        return daisypack._decompress_lz4(block, size)
    except daisypack.DaisypackError:
        return None


def lit_block(data):
    n = len(data)
    if n < 15:
        return bytes([n << 4]) + data
    n -= 15
    ext = bytearray()
    while n >= 255:
        ext.append(255)
        n -= 255
    ext.append(n)
    return bytes([0xF0]) + bytes(ext) + data


@pytest.mark.parametrize("data", [
    b"",
    b"a",
    b"hello",
    bytes(range(14)),
    bytes(range(15)),                 # literal length exactly 15
    bytes(range(254)) + b"\x00",      # 15 + 239
    bytes(range(256)) * 1 + b"\x01",  # extension crosses 255
    bytes(270),                       # 15 + 255: extension byte 255 then 0
    b"ab" * 300,
    b"z" * 1000,
])
def test_lz4_tool_compressor_roundtrip(lz4env, data):
    r, out = lz4env(LZ4(data), len(data))
    assert r == 0 and out == data


def test_lz4_handbuilt_edges(lz4env):
    assert lz4env(b"\x00", 0) == (0, b"")                    # empty block
    for n in (1, 14, 15, 16, 269, 270, 271, 525):
        data = bytes((i * 7 + 1) & 255 for i in range(n))
        r, out = lz4env(lit_block(data), n)
        assert r == 0 and out == data, n
    # match length 15 + 4 boundary, offset 1 (overlap, run-length)
    blk = bytes([0x1F]) + b"A" + b"\x01\x00" + b"\x00" + bytes([0x10]) + b"B"
    assert ref(blk, 1 + 19 + 1) is not None
    r, out = lz4env(blk, 21)
    assert r == 0 and out == ref(blk, 21)
    # match length 15 + 255 + 4: two extension bytes
    blk = bytes([0x1F]) + b"A" + b"\x01\x00" + bytes([255, 0]) + bytes([0x10]) + b"B"
    r, out = lz4env(blk, 1 + 274 + 1)
    assert r == 0 and out == ref(blk, 276)


def test_lz4_rejects_like_reference(lz4env):
    # empty source, offset 0, offset beyond output, block ending after a match
    for blk, size in [(b"", 0), (b"\x11A\x00\x00\x10B", 7),
                      (b"\x11A\x05\x00\x10B", 7), (b"\x11A\x01\x00", 6),
                      (b"\xF0", 15), (b"\xF0\xFF", 270), (b"\x10A\x01", 1)]:
        assert ref(blk, size) is None
        assert lz4env(blk, size)[0] != 0, blk


def test_lz4_fuzz_matches_reference(lz4env):
    rnd = random.Random(4)
    seeds = [LZ4(d) for d in (
        b"abcabcabcabc" * 20 + bytes(range(256)),
        b"q" * 600 + bytes(rnd.randrange(256) for _ in range(300)),
        bytes(rnd.randrange(256) for _ in range(400)) + b"end" * 30)]
    # recover each block's true decoded size with the reference decoder
    sizes = []
    for b in seeds:
        n = 0
        for guess in range(0, 3000):
            if ref(b, guess) is not None:
                n = guess
                break
        sizes.append(n)
    assert all(sizes)
    agree = 0
    for i in range(300):
        k = i % 3
        blk, size = bytearray(seeds[k]), sizes[k]
        mode = rnd.randrange(4)
        if mode == 0:
            blk[rnd.randrange(len(blk))] = rnd.randrange(256)
        elif mode == 1:
            del blk[rnd.randrange(len(blk)):]
        elif mode == 2:
            size += rnd.choice([-5, -1, 1, 7])
        else:
            for _ in range(3):
                blk[rnd.randrange(len(blk))] ^= 1 << rnd.randrange(8)
        size = max(size, 0)
        want = ref(bytes(blk), size)
        r, out = lz4env(bytes(blk), size)
        if want is None:
            assert r != 0, (i, mode)
        else:
            assert r == 0 and out == want, (i, mode)
            agree += 1
    assert agree > 10
