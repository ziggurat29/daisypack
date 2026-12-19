import os
import random
import struct
import time

import pytest

import daisypack as dp
from conftest import PROFILE_DIR

COMPRESS = {
    "stored": dp.COMPRESSORS["stored"],
    "lz4": dp.COMPRESSORS["lz4"],
    "deflate": dp.COMPRESSORS["deflate"],
}


def rnd(n, seed=1):
    return random.Random(seed).randbytes(n)


def thumb_like(n, seed=2):
    """Halfword-aligned mix of repeated opcodes, small immediates and literals."""
    r = random.Random(seed)
    ops = [r.randbytes(2) for _ in range(40)]
    out = bytearray()
    while len(out) < n:
        k = r.random()
        if k < 0.6:
            out += r.choice(ops)
        elif k < 0.8:
            out += bytes([r.randrange(256), 0x20 + r.randrange(8)])
        elif k < 0.9:
            out += struct.pack("<I", 0x24000000 + r.randrange(0x80000))
        else:
            out += r.randbytes(r.randrange(2, 12))
    return bytes(out[:n])


def window_edge(delta):
    """A 40-byte block recurring exactly 65535 + delta bytes later."""
    blk = rnd(40, 9)
    gap = 65535 + delta - 40
    return blk + rnd(gap, 10) + blk + rnd(20, 11)


CASES = {
    "empty": b"",
    **{f"len{n}": rnd(n, n) for n in range(1, 21)},
    **{f"rep{n}": b"A" * n for n in range(1, 21)},
    "zeros64k": bytes(65536),
    "zeros200k": bytes(200 * 1024),
    "random": rnd(30000),
    "pattern3": b"abc" * 10000,
    "pattern251": bytes(range(251)) * 200,
    "edge65535": window_edge(0),
    "edge65536": window_edge(1),
    "edge65534": window_edge(-1),
    "thumb": thumb_like(120000),
}


def parse_sequences(blk):
    """Return [(lit_start, lit_len, offset, match_len)]; last has offset 0."""
    seqs, i = [], 0
    while True:
        tok = blk[i]
        i += 1
        ll = tok >> 4
        if ll == 15:
            while True:
                b = blk[i]
                i += 1
                ll += b
                if b != 255:
                    break
        ls = i
        i += ll
        if i == len(blk):
            seqs.append((ls, ll, 0, 0))
            return seqs
        off = blk[i] | blk[i + 1] << 8
        i += 2
        ml = tok & 15
        if ml == 15:
            while True:
                b = blk[i]
                i += 1
                ml += b
                if b != 255:
                    break
        seqs.append((ls, ll, off, ml + 4))


def check_end_rules(blk, n):
    seqs = parse_sequences(blk)
    assert seqs[-1][2] == 0                       # last sequence: literals only
    pos = 0
    for k, (ls, ll, off, ml) in enumerate(seqs):
        pos += ll
        if ml:
            assert 1 <= off <= 65535 and off <= pos
            assert ml >= 4
            assert pos <= n - 12                  # MFLIMIT: match start
            assert pos + ml <= n - 5              # LASTLITERALS
            pos += ml
    assert pos == n
    assert n - pos == 0 and seqs[-1][1] >= (5 if n >= 5 else n)


@pytest.mark.parametrize("name", list(CASES))
@pytest.mark.parametrize("method", ["stored", "lz4", "deflate"])
def test_round_trip(name, method):
    data = CASES[name]
    mid, fn = COMPRESS[method]
    assert dp.unpack_row(mid, fn(data), len(data)) == data


@pytest.mark.parametrize("name", list(CASES))
def test_lz4_end_rules_and_determinism(name):
    data = CASES[name]
    blk = dp.COMPRESSORS["lz4"][1](data)
    check_end_rules(blk, len(data))
    assert blk == dp.COMPRESSORS["lz4"][1](bytearray(data))


def test_lz4_empty_and_ratio():
    assert dp.COMPRESSORS["lz4"][1](b"") == b"\x00"
    assert len(dp.COMPRESSORS["lz4"][1](bytes(200 * 1024))) < 1100
    assert len(dp.COMPRESSORS["lz4"][1](CASES["thumb"])) < 120000 * 0.95


def test_lz4_window_edge_used():
    # 65535 is a legal offset; 65536 is not (must fall back to literals)
    offs = {k: [s[2] for s in parse_sequences(dp.COMPRESSORS["lz4"][1](CASES[k]))]
            for k in ("edge65535", "edge65536")}
    assert 65535 in offs["edge65535"]
    assert max(offs["edge65536"]) < 65535 or 65535 not in offs["edge65536"]


def test_zero_method():
    assert dp.unpack_row(4, b"", 77) == bytes(77)
    with pytest.raises(dp.DaisypackError):
        dp.unpack_row(4, b"x", 77)


def test_unpack_errors():
    with pytest.raises(dp.DaisypackError):
        dp.unpack_row(0, b"", 4)
    with pytest.raises(dp.DaisypackError):
        dp.unpack_row(1, b"abc", 4)
    with pytest.raises(dp.DaisypackError):
        dp.unpack_row(3, b"\x03\x00", 4)


@pytest.mark.parametrize("blk,size", [
    (b"", 0),                                  # no token
    (b"\x40abc", 4),                           # literals overrun
    (b"\x10a\x01\x00", 5),                     # match then no final sequence ... offset ok but ends
    (b"\x10a\x00\x00\x00", 5),                 # offset 0
    (b"\x10a\x02\x00\x00", 5),                 # offset beyond output
    (b"\x1fa\x01\x00", 5),                     # truncated match-length ext
    (b"\x10a\x01", 5),                         # truncated offset
    (b"\x50abcde", 4),                         # output exceeds size
    (b"\x50abcde", 9),                         # output short
    (b"\x10a\x01\x00\x10b", 100),              # wrong size
])
def test_lz4_malformed(blk, size):
    with pytest.raises(dp.DaisypackError):
        dp.unpack_row(2, blk, size)


def test_lz4_decoder_overlap():
    # literal 'a', then match len 9 at offset 1, then 5 final literals
    blk = b"\x15a\x01\x00" + b"\x50" + b"bcdef"   # 1 literal, match 9 @1, 5 literals
    assert dp.unpack_row(2, blk, 1 + 9 + 5) == b"a" * 10 + b"bcdef"


def test_lz4_speed():
    data = CASES["thumb"] + CASES["random"]
    t = time.time()
    dp.COMPRESSORS["lz4"][1](data)
    assert time.time() - t < 20


def test_against_lz4_package():
    lz4b = pytest.importorskip("lz4.block")
    for name, data in CASES.items():
        ours = dp.COMPRESSORS["lz4"][1](data)
        assert lz4b.decompress(ours, uncompressed_size=max(len(data), 1)) == data, name
        hc = lz4b.compress(data, store_size=False, mode="high_compression",
                           compression=12)
        assert dp.unpack_row(2, hc, len(data)) == data, name
    assert dp.COMPRESSORS["lz4"][1](b"") == lz4b.compress(b"", store_size=False)


@pytest.mark.skipif(not os.environ.get("DAISYPACK_TEST_ELF"), reason="DAISYPACK_TEST_ELF unset")
def test_lz4_external_elf(tmp_path):
    cfg = tmp_path / "app.toml"
    cfg.write_text('profile = "daisy-seed-stock-bl"\n[defaults]\nmethod = "stored"\n',
                   encoding="utf-8")
    config = dp.load_config(cfg, [PROFILE_DIR])
    elf = dp.read_elf(os.environ["DAISYPACK_TEST_ELF"])
    lay = dp.plan(elf, config, dp.resolve_stub(config, elf, None, True))
    rows = [r for r in lay.rows if r.method == "stored"]
    assert rows
    for r in rows:
        blk = dp.COMPRESSORS["lz4"][1](r.payload)
        check_end_rules(blk, len(r.payload))
        assert dp.unpack_row(2, blk, len(r.payload)) == r.payload
        assert len(blk) < len(r.payload)
