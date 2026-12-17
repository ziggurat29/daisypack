#!/usr/bin/env python3
"""Pack an ELF into a DfuSe (.dfu) file, one element per contiguous region.

  python tools/dfupack.py APP.elf OUT.dfu [--alt N] [--gap BYTES] [--list]

A raw .bin cannot carry an app that lives in two places (on-chip flash and
QSPI): objcopy would fill the 2 GB between them. A DfuSe file holds each
region as an element with its own address, and dfu-util sends each element
to its address, so the host never has to name one with -s.

The regions come from the ELF's PT_LOAD program headers, at their load
(physical) addresses, so initialised data is packed where it is stored, not
where it runs. Segments closer together than --gap (default 0: only exactly
adjacent ones) are merged, the hole filled with 0xFF, as erased flash reads.

--alt is the alternate setting the image is for (default 0). dfu-util skips
targets whose alternate setting is not the one it was told to use with -a,
so it has to match.

The file format is ST's UM0391 (DfuSe File Format Specification): a prefix,
one target prefix per alternate setting, each followed by its elements, and
the standard DFU suffix with a CRC over all of it. VID and PID in the suffix
are 0xFFFF, which dfu-util takes to mean "any device".
"""
import argparse
import struct
import sys
import zlib

PT_LOAD = 1


def load_segments(path):
    """[(load address, bytes)] for every PT_LOAD segment with file content."""
    with open(path, "rb") as f:
        elf = f.read()
    if elf[:4] != b"\x7fELF" or elf[4] != 1 or elf[5] != 1:
        raise ValueError(f"{path}: not a little-endian 32-bit ELF")
    phoff, = struct.unpack_from("<I", elf, 0x1C)
    phentsize, phnum = struct.unpack_from("<HH", elf, 0x2A)
    segments = []
    for i in range(phnum):
        (p_type, p_offset, _vaddr, p_paddr, p_filesz,
         _memsz, _flags, _align) = struct.unpack_from("<8I", elf, phoff + i * phentsize)
        if p_type == PT_LOAD and p_filesz:
            segments.append((p_paddr, elf[p_offset:p_offset + p_filesz]))
    return sorted(segments)


def merge(segments, gap):
    regions = []
    for address, data in segments:
        if regions:
            last_address, last_data = regions[-1]
            end = last_address + len(last_data)
            if address < end:
                raise ValueError(f"segments overlap at 0x{address:08x}")
            if address - end <= gap:
                regions[-1] = (last_address,
                               last_data + b"\xff" * (address - end) + data)
                continue
        regions.append((address, bytes(data)))
    return regions


def dfuse(regions, alt, name=b"daisypack"):
    elements = b"".join(struct.pack("<II", a, len(d)) + d for a, d in regions)
    target = (struct.pack("<6sBI255sII", b"Target", alt, 1, name, len(elements),
                          len(regions))
              + elements)
    # the prefix's image size counts the prefix (11 bytes) and the targets,
    # not the suffix
    image = struct.pack("<5sBIB", b"DfuSe", 0x01, 11 + len(target), 1) + target
    # bcdDevice, idProduct, idVendor, bcdDFU 1.1a, "UFD", length 16
    suffix = struct.pack("<HHHH3sB", 0xFFFF, 0xFFFF, 0xFFFF, 0x011A, b"UFD", 16)
    # DFU's CRC is CRC-32 without the final inversion that zlib applies
    crc = zlib.crc32(image + suffix) ^ 0xFFFFFFFF
    return image + suffix + struct.pack("<I", crc)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("elf")
    parser.add_argument("out", nargs="?")
    parser.add_argument("--alt", type=int, default=0)
    parser.add_argument("--gap", type=lambda s: int(s, 0), default=0)
    parser.add_argument("--list", action="store_true", help="print the regions")
    args = parser.parse_args()

    try:
        regions = merge(load_segments(args.elf), args.gap)
    except ValueError as e:
        print(f"dfupack: {e}", file=sys.stderr)
        return 1
    if args.list or not args.out:
        for address, data in regions:
            print(f"0x{address:08x} {len(data):>8} bytes")
    if args.out:
        with open(args.out, "wb") as f:
            f.write(dfuse(regions, args.alt))
    return 0


if __name__ == "__main__":
    sys.exit(main())
