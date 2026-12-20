"""The C deflate decoders (src/stubs/common/dec_deflate_tab.c, the default, and
dec_deflate.c) in the emulator, against zlib (raw deflate, wbits -15) and
hand-made streams.

It needs the experiment variants daisy-seed-no-bl-deflate and -deflate-bit built
(make -C src/stubs/daisy-seed experiments, in the docker image) and unicorn; it skips
without either. The decoder is called directly, as the stub's core would
call it: decode_deflate(row, work).

Memory safety is checked by the memory map itself. The source ends exactly at
the end of a mapped pool (a read past it faults); the destination is placed
either at the start of its pool (the page before is unmapped, so a read
before the row's start faults) or at its end (a write past the row faults).
Whichever end is not guarded by a fault is guarded by a sentinel fill that
must come back untouched.
"""

import random
import struct
import zlib

import pytest

pytest.importorskip("unicorn")

import daisypack  # noqa: E402
import stubemu  # noqa: E402
from conftest import ROOT  # noqa: E402
from stubemu import FILL, Emu  # noqa: E402
from test_lz4 import rnd, thumb_like  # noqa: E402
from unicorn import UcError  # noqa: E402

# the two decoders of method 3: the table-driven default dec_deflate_tab and
# the bit-at-a-time alternative dec_deflate, each in its experiment variant.
# Every test here runs against both.
VARIANTS = {
    "dec_deflate": "daisy-seed-no-bl-deflate-bit",
    "dec_deflate_tab": "daisy-seed-no-bl-deflate",
}
F_DECODE = 7

# the test arena (not part of the emulator's usual memory map)
STACK = (0x60000000, 0x4000)
ROWP = 0x60010000
WORKP = 0x60020000
WORK_SIZE = 2176                    # the larger of the two decoders' work areas
WORK = WORKP + 0x1000 - WORK_SIZE   # the work area ends at its page's end
SRC_POOL = (0x61000000, 0x40000)
SRC_END = SRC_POOL[0] + SRC_POOL[1]
DST_POOL = (0x62000000, 0x100000)
DST_BASE = DST_POOL[0]
DST_END = DST_POOL[0] + DST_POOL[1]
PAD = 64


@pytest.fixture(scope="module", params=sorted(VARIANTS))
def variant(request):
    name = VARIANTS[request.param]
    elf = ROOT / "build" / "stubs" / "daisy-seed" / name / f"{name}.elf"
    if not elf.exists():
        pytest.skip(f"{name} not built: run the docker build "
                    "(make -C src/stubs/daisy-seed experiments)")
    return elf


@pytest.fixture(scope="module")
def syms(variant):
    return stubemu.read_elf_symbols(variant)


@pytest.fixture
def inflate(syms, variant):
    emu = Emu.get()
    if not getattr(emu, "deflate_mapped", False):
        for base, size in (STACK, (ROWP, 0x1000), (WORKP, 0x1000), SRC_POOL,
                           DST_POOL):
            emu.uc.mem_map(base, size)
        emu.deflate_mapped = True
    va, code = stubemu.read_elf_load(variant)
    emu.uc.mem_write(va, code)
    fn = syms["decode_deflate"] & ~1

    def run(stream, size, place="start"):
        """Decode `stream` into a row of `size` bytes; returns (r0, output).
        place: start | end | odd (start + 1)."""
        stream = bytes(stream)
        if place == "end":
            dst = DST_END - size
        else:
            dst = DST_BASE + (place == "odd")
        src = SRC_END - len(stream)
        lo = max(dst - PAD, DST_BASE)
        hi = min(dst + size + PAD, DST_END)
        emu.uc.mem_write(lo, bytes([FILL]) * (hi - lo))
        if stream:
            emu.uc.mem_write(src, stream)
        emu.uc.mem_write(ROWP, struct.pack("<IIIIBBHI", dst, size, src,
                                           len(stream), 3, 0, 0, 0))
        try:
            r = emu.call(fn, [ROWP, WORK], sp=STACK[0] + STACK[1])
        except UcError as e:
            raise AssertionError(
                f"out-of-bounds access ({e}), place={place}, size={size}, "
                f"stream {len(stream)} B") from None
        before = bytes(emu.uc.mem_read(lo, dst - lo))
        after = bytes(emu.uc.mem_read(dst + size, hi - dst - size))
        assert before == bytes([FILL]) * len(before), "wrote before the row"
        assert after == bytes([FILL]) * len(after), "wrote past the row"
        return r, bytes(emu.uc.mem_read(dst, size))

    return run


# ---------------------------------------------------------------------------
# Streams

def deflate(data, level=9, strategy=zlib.Z_DEFAULT_STRATEGY, flush_at=(),
            flush=zlib.Z_FULL_FLUSH):
    c = zlib.compressobj(level, zlib.DEFLATED, -15, 9, strategy)
    out, pos = b"", 0
    for f in sorted(flush_at):
        out += c.compress(data[pos:f]) + c.flush(flush)
        pos = f
    return out + c.compress(data[pos:]) + c.flush()


def text(n, seed=5):
    r = random.Random(seed)
    words = [r.randbytes(r.randrange(2, 9)).hex().encode() for _ in range(60)]
    out = bytearray()
    while len(out) < n:
        out += r.choice(words) + b" "
    return bytes(out[:n])


def check(inflate, data, stream, place="start"):
    r, out = inflate(stream, len(data), place)
    assert r == 0, "decoder refused a valid stream"
    assert out == data


# ---------------------------------------------------------------------------
# Round trips against zlib

@pytest.mark.parametrize("level", range(10))
def test_levels(inflate, level):
    for data in (b"", b"x", b"xy", rnd(300, level), text(5000),
                 thumb_like(20000), bytes(3000), b"abc" * 1000):
        check(inflate, data, deflate(data, level))


@pytest.mark.parametrize("strategy", [zlib.Z_DEFAULT_STRATEGY, zlib.Z_FILTERED,
                                      zlib.Z_HUFFMAN_ONLY, zlib.Z_RLE,
                                      zlib.Z_FIXED])
@pytest.mark.parametrize("level", [1, 6, 9])
def test_strategies(inflate, strategy, level):
    for data in (rnd(2000), text(8000), thumb_like(30000), bytes(5000)):
        check(inflate, data, deflate(data, level, strategy))


def test_level0_is_stored_blocks(inflate):
    data = rnd(150000, 3)           # more than one stored block (max 65535)
    s = deflate(data, 0)
    assert s[0] & 6 == 0 and len(s) > len(data)
    check(inflate, data, s)
    check(inflate, data, s, "end")


@pytest.mark.parametrize("size", [0, 1, 2, 3, 7, 255, 256, 257])
def test_small_sizes(inflate, size):
    for level in (0, 1, 9):
        data = rnd(size, size)
        check(inflate, data, deflate(data, level))
        check(inflate, data, deflate(data, level, zlib.Z_FIXED))


def test_large_beyond_the_window(inflate):
    data = thumb_like(150000) + text(60000) + bytes(40000) + thumb_like(10000, 7)
    for place in ("start", "end"):
        check(inflate, data, deflate(data), place)


def test_random_data(inflate):
    data = rnd(70000, 11)           # incompressible: zlib stores it
    check(inflate, data, deflate(data))


def test_long_runs(inflate):
    data = b"\0" * 100000 + b"a" * 70000 + b"ab" * 50000
    check(inflate, data, deflate(data))
    check(inflate, data, deflate(data, 9, zlib.Z_RLE))


@pytest.mark.parametrize("flush", [zlib.Z_FULL_FLUSH, zlib.Z_SYNC_FLUSH])
def test_flush_makes_empty_stored_block(inflate, flush):
    data = text(6000) + thumb_like(5000) + text(3000, 9)
    s = deflate(data, 6, flush_at=(6000, 11000, 11000), flush=flush)
    assert b"\x00\x00\xff\xff" in s
    check(inflate, data, s)


def test_multi_block_large(inflate):
    data = b"".join(text(30000, k) + rnd(2000, k) for k in range(6))
    s = deflate(data, 9, flush_at=range(20000, len(data), 20000))
    check(inflate, data, s)


@pytest.mark.parametrize("place", ["start", "end", "odd"])
def test_destination_alignment(inflate, place):
    for data in (text(3001), thumb_like(40001), rnd(777)):
        for level in (0, 6):
            check(inflate, data, deflate(data, level), place)


# ---------------------------------------------------------------------------
# Hand-made streams

class BW:
    """A deflate bit writer."""

    def __init__(self):
        self.out, self.acc, self.n = bytearray(), 0, 0

    def bits(self, val, n):
        self.acc |= (val & ((1 << n) - 1)) << self.n
        self.n += n
        while self.n >= 8:
            self.out.append(self.acc & 255)
            self.acc >>= 8
            self.n -= 8
        return self

    def code(self, code, n):            # a Huffman code goes MSB first
        for i in range(n - 1, -1, -1):
            self.bits(code >> i & 1, 1)
        return self

    def raw(self, b):
        if self.n:
            self.bits(0, 8 - self.n)
        self.out += b
        return self

    def done(self):
        if self.n:
            self.bits(0, 8 - self.n)
        return bytes(self.out)


# RFC 1951 3.2.5, as printed
LBASE = [3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51,
         59, 67, 83, 99, 115, 131, 163, 195, 227, 258]
LEXTRA = [0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4,
          4, 5, 5, 5, 5, 0]
DBASE = [1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385,
         513, 769, 1025, 1537, 2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577]
DEXTRA = [0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10,
          10, 11, 11, 12, 12, 13, 13]
CL_ORDER = [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15]


def fixed_lit(sym):
    if sym < 144:
        return 0x30 + sym, 8
    if sym < 256:
        return 0x190 + sym - 144, 9
    if sym < 280:
        return sym - 256, 7
    return 0xC0 + sym - 280, 8


def canon(lens):
    """[(code, length)] per symbol (None for length 0), canonical order."""
    count = [0] * 16
    for n in lens:
        count[n] += 1
    count[0] = 0
    nxt, code = [0] * 16, 0
    for b in range(1, 16):
        code = (code + count[b - 1]) << 1
        nxt[b] = code
    out = []
    for n in lens:
        out.append((nxt[n], n) if n else None)
        if n:
            nxt[n] += 1
    return out


def lcode(n):
    if n == 258:
        return 28
    return max(i for i in range(28) if LBASE[i] <= n)


def dcode(d):
    return max(i for i in range(30) if DBASE[i] <= d)


def emit(w, items, litc, distc):
    """items: ('lit', byte) | ('match', len, dist) | ('eob',)"""
    for it in items:
        if it[0] == "lit":
            w.code(*litc(it[1]))
        elif it[0] == "eob":
            w.code(*litc(256))
        else:
            _, n, d = it
            lc, dc = lcode(n), dcode(d)
            w.code(*litc(257 + lc))
            w.bits(n - LBASE[lc], LEXTRA[lc])
            w.code(*distc(dc))
            w.bits(d - DBASE[dc], DEXTRA[dc])


def fixed_block(w, last, items):
    w.bits(last, 1).bits(1, 2)
    emit(w, items, fixed_lit, lambda d: (d, 5))


def dyn_block(w, last, lit_lens, dist_lens, items, hlit=None, hdist=None):
    """A dynamic block whose code-length code is the flat 4-bit one (symbols
    0..15), so every length is written as itself."""
    lit_lens = list(lit_lens) + [0] * (257 - len(lit_lens))
    dist_lens = list(dist_lens) or [0]
    nlit = hlit or len(lit_lens)
    ndist = hdist or len(dist_lens)
    w.bits(last, 1).bits(2, 2).bits(nlit - 257, 5).bits(ndist - 1, 5).bits(15, 4)
    for s in CL_ORDER:
        w.bits(4 if s < 16 else 0, 3)
    for n in (lit_lens + [0] * (nlit - len(lit_lens)) +
              dist_lens + [0] * (ndist - len(dist_lens))):
        w.code(n, 4)
    lc, dc = canon(lit_lens), canon(dist_lens)
    emit(w, items, lambda s: lc[s], lambda d: dc[d])


def lits(b):
    return [("lit", c) for c in b]


def test_hand_fixed_only(inflate):
    w = BW()
    fixed_block(w, 1, lits(b"hello, ") + [("match", 5, 7), ("match", 258, 1),
                                          ("lit", 200), ("lit", 255), ("eob",)])
    data = b"hello, hello" + b"o" * 258 + bytes([200, 255])
    check(inflate, data, w.done())


def test_hand_fixed_every_length_and_distance_code(inflate):
    base = rnd(40000, 4)
    w = BW()
    w.bits(0, 1).bits(0, 2).raw(struct.pack("<HH", len(base), len(base) ^ 0xFFFF))
    w.raw(base)
    data = bytearray(base)
    items = []
    for lc in range(29):
        n = min(LBASE[lc] + (1 << LEXTRA[lc]) - 1, 257) if lc < 28 else 258
        items.append(("match", n, 30000))
        data += data[-30000:][:n]
    for dc in range(30):
        d = DBASE[dc] + (1 << DEXTRA[dc]) - 1
        d = min(d, len(data))
        n = 6
        items.append(("match", n, d))
        for _ in range(n):
            data.append(data[-d])
    items.append(("eob",))
    fixed_block(w, 1, items)
    check(inflate, bytes(data), w.done())


def test_hand_distance_32768(inflate):
    base = rnd(32768, 8)
    w = BW()
    w.bits(0, 1).bits(0, 2).raw(struct.pack("<HH", 32768, 32768 ^ 0xFFFF))
    w.raw(base)
    fixed_block(w, 1, [("match", 258, 32768), ("match", 3, 32768), ("eob",)])
    data = base + base[:258] + base[258:261]
    check(inflate, data, w.done())
    check(inflate, data, w.done(), "end")
    # one more than the window is before the row's start, so refused only if
    # fewer bytes than that have been written: here exactly 32768 have
    w = BW()
    w.bits(0, 1).bits(0, 2).raw(struct.pack("<HH", 32767, 32767 ^ 0xFFFF))
    w.raw(base[:32767])
    fixed_block(w, 1, [("match", 3, 32768), ("eob",)])
    assert inflate(w.done(), 32770)[0] == F_DECODE


def test_hand_distance_1_overlap(inflate):
    w = BW()
    fixed_block(w, 1, lits(b"ab") + [("match", 258, 1), ("match", 100, 2),
                                     ("eob",)])
    data = b"abb" + b"b" * 257 + (b"bb" * 50)
    check(inflate, data, w.done())


def test_hand_dynamic_single_distance_code(inflate):
    # literals 'a', 'b', the end of block and length code 257 (3), 2 bits each
    # (a complete code); the distance code is a single code of length 1
    ll = [0] * 258
    for s in (97, 98, 256, 257):
        ll[s] = 2
    w = BW()
    dyn_block(w, 1, ll, [1], lits(b"ab") + [("match", 3, 1), ("match", 3, 1),
                                           ("eob",)])
    check(inflate, b"abbbbbbb", w.done())
    # the same with the one code being a different symbol (5: distance 7..8)
    w = BW()
    dyn_block(w, 1, ll, [0, 0, 0, 0, 0, 1], lits(b"abbbbbb") + [("match", 3, 7),
                                                              ("eob",)])
    check(inflate, b"abbbbbb" + b"abb", w.done())


def test_hand_dynamic_distance_tree_of_one_code_of_length_1(inflate):
    # an incomplete code: bit 0 is distance code 0, bit 1 is nothing
    ll = [0] * 258
    for s in (97, 256, 257):
        ll[s] = 1 if s == 97 else 2
    ll[97] = 1
    w = BW()
    dyn_block(w, 1, ll, [1], lits(b"a") + [("match", 3, 1), ("eob",)])
    check(inflate, b"aaaa", w.done())
    # the unassigned code (a 1 bit where the distance code is) must fail
    w = BW()
    w.bits(1, 1).bits(2, 2).bits(1, 5).bits(0, 5).bits(15, 4)
    for s in CL_ORDER:
        w.bits(4 if s < 16 else 0, 3)
    for n in ll + [1]:
        w.code(n, 4)
    lc = canon(ll)
    w.code(*lc[97]).code(*lc[257]).bits(0, 0).bits(1, 1)    # distance bit 1
    assert inflate(w.done(), 5)[0] == F_DECODE


def test_hand_dynamic_no_distance_codes(inflate):
    ll = [0] * 257
    ll[ord("x")] = ll[ord("y")] = ll[256] = 0
    ll[ord("x")], ll[ord("y")], ll[256] = 1, 2, 2
    w = BW()
    dyn_block(w, 1, ll, [0], lits(b"xyxxy") + [("eob",)])
    check(inflate, b"xyxxy", w.done())


def expand(items):
    """What a list of lit/match items decodes to."""
    out = bytearray()
    for it in items:
        if it[0] == "lit":
            out.append(it[1])
        elif it[0] == "match":
            for _ in range(it[1]):
                out.append(out[-it[2]])
    return bytes(out)


def long_code_block(w, last=1):
    """A dynamic block with codes of every length 1..15: literals 97..109 are
    1..13 bits, the end of block 14, length codes 257 and 258 are 15 bits. The
    distance codes 0..13 are 1..14 bits, codes 14 and 15 are 15 bits. Both
    codes are complete. Returns the items."""
    ll = [0] * 259
    for i, s in enumerate(range(97, 110)):
        ll[s] = i + 1
    ll[256], ll[257], ll[258] = 14, 15, 15
    dl = [min(i + 1, 15) for i in range(16)]
    dl[15] = 15
    for lens in (ll, dl):
        assert sum(2.0 ** -n for n in lens if n) == 1.0
    body = [97 + (i * 7 + i // 13) % 13 for i in range(300)]
    items = lits(bytes(body))
    for k, d in enumerate((1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129,
                           193)):
        items.append(("match", 3 + k % 2, d))
    items.append(("eob",))
    dyn_block(w, last, ll, dl, items)
    return items[:-1]


def test_codes_longer_than_the_lookup_table(inflate):
    # literal/length codes of 10..15 bits and distance codes of 7..15 bits are
    # beyond any table the decoders may use, and must still decode
    w = BW()
    items = long_code_block(w)
    s = w.done()
    check(inflate, expand(items), s)
    check(inflate, expand(items), s, "end")
    # the same, in a stream with other blocks around it
    w = BW()
    fixed_block(w, 0, lits(b"fix") + [("eob",)])
    items2 = long_code_block(w, 0)
    fixed_block(w, 1, [("match", 5, 3), ("eob",)])
    data = b"fix" + expand(items2)
    check(inflate, data + (data[-3:] * 2)[:5], w.done())
    # every truncation, including inside a long code, is refused
    for n in range(len(s)):
        fail(inflate, s[:n], len(expand(items)))


def test_unassigned_long_code_is_refused(inflate):
    # literal/length lengths 1..14 for 13 literals and the end of block: the
    # codes of 15 bits are not assigned, and the all-ones 15 bits is one
    ll = [0] * 257
    for i, s in enumerate(range(97, 110)):
        ll[s] = i + 1
    ll[256] = 14
    w = BW()
    dyn_block(w, 1, ll, [1], lits(b"ab") + [("eob",)])
    check(inflate, b"ab", w.done())
    w = BW()
    dyn_block(w, 1, ll, [1], lits(b"ab"))
    w.bits(0xFFFF, 16).bits(0, 32)      # (padded, so it is not just truncated)
    fail(inflate, w.done(), 10)
    # a distance code of 15 bits that is not assigned, reached through a match
    dl = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]
    lens = [0] * 259
    lens[97], lens[256], lens[257] = 1, 2, 2
    w = BW()
    dyn_block(w, 1, lens, dl, lits(b"a") + [("match", 3, 1)])
    w.bits(0xFFFF, 16).bits(0, 32)  # 1111...: no such distance code
    fail(inflate, w.done(), 10)


def test_hand_dynamic_two_blocks_and_a_fixed_one(inflate):
    ll = [0] * 257
    ll[ord("q")], ll[256] = 1, 1
    w = BW()
    dyn_block(w, 0, ll, [0], lits(b"qqq") + [("eob",)])
    fixed_block(w, 0, lits(b"fix") + [("match", 4, 6), ("eob",)])
    dyn_block(w, 1, ll, [0], lits(b"q") + [("eob",)])
    check(inflate, b"qqqfix" + b"qqqf" + b"q", w.done())


# ---------------------------------------------------------------------------
# Bad input

def fail(inflate, stream, size, place="start"):
    r, _ = inflate(stream, size, place)
    assert r == F_DECODE


def test_empty_source(inflate):
    fail(inflate, b"", 0)
    fail(inflate, b"", 5)


@pytest.mark.parametrize("data,level,strategy", [
    (b"", 9, 0), (b"a", 9, 0), (text(300), 9, 0), (text(300), 9, zlib.Z_FIXED),
    (rnd(100), 0, 0), (thumb_like(900), 6, 0), (bytes(500), 1, zlib.Z_RLE)])
def test_every_truncation_fails(inflate, data, level, strategy):
    s = deflate(data, level, strategy)
    assert inflate(s, len(data))[0] == 0
    for n in range(len(s)):
        fail(inflate, s[:n], len(data))
        fail(inflate, s[:n], len(data), "end")


def test_trailing_bytes_fail(inflate):
    data = text(400)
    s = deflate(data)
    fail(inflate, s + b"\0", len(data))
    fail(inflate, s + s, len(data))


@pytest.mark.parametrize("delta", [-1, 1, -100, 7, 100000])
def test_wrong_row_size(inflate, delta):
    for data in (text(2000), rnd(500), b"a" * 3000):
        for level in (0, 9):
            s = deflate(data, level)
            size = len(data) + delta
            if size >= 0:
                fail(inflate, s, size)
                fail(inflate, s, size, "end")


def test_bad_block_type(inflate):
    fail(inflate, BW().bits(1, 1).bits(3, 2).bits(0, 20).done(), 4)
    fail(inflate, BW().bits(0, 1).bits(3, 2).bits(0, 20).done(), 4)
    # a bad block after a good one
    w = BW()
    fixed_block(w, 0, lits(b"ab") + [("eob",)])
    w.bits(1, 1).bits(3, 2)
    fail(inflate, w.done(), 2)


def test_stored_block_checks(inflate):
    def stored(length, nlen, payload, last=1):
        return BW().bits(last, 1).bits(0, 2).raw(
            struct.pack("<HH", length, nlen) + payload).done()
    assert inflate(stored(3, 0xFFFC, b"abc"), 3) == (0, b"abc")
    assert inflate(stored(0, 0xFFFF, b""), 0) == (0, b"")
    fail(inflate, stored(3, 0xFFFD, b"abc"), 3)         # NLEN is not ~LEN
    fail(inflate, stored(3, 3, b"abc"), 3)
    fail(inflate, stored(4, 0xFFFB, b"abc"), 4)         # longer than the source
    fail(inflate, stored(3, 0xFFFC, b"abc"), 2)         # longer than the row
    fail(inflate, stored(3, 0xFFFC, b"abc"), 4)         # shorter than the row
    fail(inflate, stored(3, 0xFFFC, b"abc", last=0), 3) # never ends
    fail(inflate, stored(3, 0xFFFC, b"abcd"), 3)        # trailing byte


def test_match_before_the_row_start(inflate):
    for d in (2, 3, 100):
        w = BW()
        fixed_block(w, 1, lits(b"a") + [("match", 3, d), ("eob",)])
        fail(inflate, w.done(), 4)
        fail(inflate, w.done(), 4, "end")
    w = BW()
    fixed_block(w, 1, [("match", 3, 1), ("eob",)])      # nothing written yet
    fail(inflate, w.done(), 3)
    fail(inflate, w.done(), 3, "end")


def test_match_or_literal_past_the_row_end(inflate):
    w = BW()
    fixed_block(w, 1, lits(b"ab") + [("match", 10, 2), ("eob",)])
    assert inflate(w.done(), 12) == (0, b"ab" * 6)
    fail(inflate, w.done(), 11)
    fail(inflate, w.done(), 11, "end")
    w = BW()
    fixed_block(w, 1, lits(b"abcd") + [("eob",)])
    fail(inflate, w.done(), 3)
    fail(inflate, w.done(), 3, "end")


def test_invalid_symbols(inflate):
    for sym in (286, 287):                  # length codes that do not exist
        w = BW()
        w.bits(1, 1).bits(1, 2).code(*fixed_lit(97)).code(*fixed_lit(sym))
        w.code(*fixed_lit(256))
        fail(inflate, w.done(), 100)
    for dsym in (30, 31):                   # distance codes that do not exist
        w = BW()
        w.bits(1, 1).bits(1, 2).code(*fixed_lit(97)).code(*fixed_lit(257))
        w.code(dsym, 5).bits(0, 13).code(*fixed_lit(256))
        fail(inflate, w.done(), 100)


def test_bad_dynamic_headers(inflate):
    ll = [0] * 258
    for s in (97, 256, 257):
        ll[s] = 2 if s != 97 else 1
    good = BW()
    dyn_block(good, 1, ll, [1], lits(b"a") + [("match", 3, 1), ("eob",)])
    check(inflate, b"aaaa", good.done())
    # HLIT 287 and 288 (beyond 286), HDIST 31 and 32 (beyond 30)
    for kw in (dict(hlit=287), dict(hlit=288), dict(hdist=31), dict(hdist=32)):
        w = BW()
        dyn_block(w, 1, ll, [1], lits(b"a") + [("eob",)], **kw)
        fail(inflate, w.done(), 1)
    # over-subscribed literal/length code: three codes of length 1
    over = [0] * 257
    over[97] = over[98] = over[256] = 1
    w = BW()
    dyn_block(w, 1, over, [0], lits(b"a") + [("eob",)])
    fail(inflate, w.done(), 1)
    # over-subscribed distance code
    w = BW()
    dyn_block(w, 1, ll, [1, 1, 1], lits(b"a") + [("eob",)])
    fail(inflate, w.done(), 1)
    # no literal/length codes at all
    w = BW()
    dyn_block(w, 1, [0] * 257, [1], [])
    fail(inflate, w.done(), 0)
    # the code-length code over-subscribed: 3 symbols of length 1
    w = BW()
    w.bits(1, 1).bits(2, 2).bits(0, 5).bits(0, 5).bits(15, 4)
    for s in CL_ORDER:
        w.bits(1 if s in (0, 1, 2) else 0, 3)
    w.bits(0, 40)
    fail(inflate, w.done(), 1)


def cl_stream(cl_lens, symbols, nlit=257, ndist=1, tail=b""):
    """A dynamic header whose code-length code has the given lengths
    ({symbol: length}), then `symbols` coded with it as (symbol, extra bits,
    extra width) tuples."""
    lens = [cl_lens.get(i, 0) for i in range(19)]
    codes = canon(lens)
    w = BW()
    w.bits(1, 1).bits(2, 2).bits(nlit - 257, 5).bits(ndist - 1, 5).bits(15, 4)
    for s in CL_ORDER:
        w.bits(lens[s], 3)
    for s, extra, width in symbols:
        w.code(*codes[s])
        w.bits(extra, width)
    return w


def test_code_length_repeats(inflate):
    # 16 as the very first length has no previous length to repeat
    w = cl_stream({0: 1, 16: 1}, [(16, 0, 2)] + [(0, 0, 0)] * 300)
    fail(inflate, w.done(), 1)
    # a run that goes past the 258 lengths of the header
    w = cl_stream({0: 1, 18: 1}, [(18, 127, 7)] * 3)
    fail(inflate, w.done(), 1)


def test_valid_run_length_codes_via_zlib(inflate):
    # zlib's dynamic headers use 16, 17 and 18; text data makes sure of it
    data = text(20000, 3) + thumb_like(5000)
    s = deflate(data, 9)
    assert s[0] >> 1 & 3 == 2
    check(inflate, data, s)


# ---------------------------------------------------------------------------
# Random corruption: nothing may fault, whatever the decoder says

def test_seeded_corruptions(inflate):
    r = random.Random(20261219)
    bases = []
    for data, level, strategy in (
            (text(900, 1), 9, 0), (thumb_like(1500), 6, 0), (bytes(700), 9, 0),
            (text(500, 2), 9, zlib.Z_FIXED), (rnd(300), 0, 0),
            (text(2500, 3), 9, zlib.Z_FILTERED), (b"ab" * 600, 9, zlib.Z_RLE)):
        bases.append((data, deflate(data, level, strategy)))
    bases.append((text(800, 4) + thumb_like(800),
                  deflate(text(800, 4) + thumb_like(800), 6, flush_at=(800,))))
    ok = refused = agreed = 0
    for i in range(4000):
        data, s = bases[i % len(bases)]
        s = bytearray(s)
        for _ in range(r.choice((1, 1, 2, 3, 8))):
            k = r.randrange(len(s))
            if r.random() < 0.5:
                s[k] ^= 1 << r.randrange(8)
            else:
                s[k] = r.randrange(256)
        if r.random() < 0.1:
            del s[r.randrange(len(s)):]
        if r.random() < 0.05:
            s += r.randbytes(r.randrange(1, 5))
        size = len(data) if r.random() < 0.8 else r.randrange(len(data) * 2 + 1)
        place = ("start", "end", "odd")[i % 3]
        rc, out = inflate(s, size, place)
        try:
            want = daisypack._decompress_deflate(bytes(s), size)
        except daisypack.DaisypackError:
            want = None
        if want is not None:
            # zlib accepts it, so it is a valid stream and the C must agree
            assert rc == 0 and out == want, (i, place)
            agreed += 1
        if rc == 0:
            ok += 1
        else:
            assert rc == F_DECODE
            refused += 1
    assert refused > 2500 and ok >= agreed


def test_random_garbage_streams(inflate):
    r = random.Random(77)
    for i in range(1500):
        s = r.randbytes(r.randrange(0, 200))
        # bias the block header to dynamic or fixed so the deeper paths run
        if s and i % 3:
            s = bytes([(s[0] & 0xF8) | (1 + i % 2) << 1 | (i & 1)]) + s[1:]
        rc, _ = inflate(s, r.randrange(0, 600), ("start", "end")[i % 2])
        assert rc in (0, F_DECODE)


def test_stale_work_area_is_harmless(inflate):
    # the work area keeps what the previous row left in it
    emu = Emu._shared               # the one `inflate` just reset (Emu.get() would wipe the code)
    data = text(5000, 6) + thumb_like(5000)
    s = deflate(data, 9)
    for fill in (0x00, 0xFF, 0x5A):
        emu.uc.mem_write(WORK, bytes([fill]) * WORK_SIZE)
        check(inflate, data, s)
    emu.uc.mem_write(WORK, rnd(WORK_SIZE, 5))
    check(inflate, data, s)
