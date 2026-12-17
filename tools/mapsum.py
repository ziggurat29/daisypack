#!/usr/bin/env python3
"""Flash bytes each object file contributes to a GNU ld link, from its map file.

Counts only input sections that survived --gc-sections (those listed under
"Linker script and memory map"), and only .text / .rodata, i.e. flash.

    mapsum.py MAP [OBJ ...]

With OBJ names (basenames, e.g. ff.o ffunicode.o), prints their sum; without,
prints every object.
"""
import re
import sys


def flash_by_object(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    text = text.split("Linker script and memory map", 1)[1]
    sizes = {}
    # " .text.f_open  0x08000000  0x1a4 build/x/ff.o"; long section names wrap
    # the address and size onto the next line.
    pattern = r"^ (\.[\w.$]+)\s*\n?\s+0x[0-9a-f]+\s+0x([0-9a-f]+)\s+(\S+\.o)\s*$"
    for m in re.finditer(pattern, text, re.M):
        section, size, obj = m.group(1), int(m.group(2), 16), m.group(3)
        if section.startswith((".text", ".rodata")):
            obj = obj.replace("\\", "/").rsplit("/", 1)[-1]
            sizes[obj] = sizes.get(obj, 0) + size
    return sizes


def main(argv):
    if len(argv) < 2:
        sys.exit(__doc__)
    sizes = flash_by_object(argv[1])
    wanted = argv[2:]
    if wanted:
        print(sum(sizes.get(o, 0) for o in wanted))
    else:
        for obj, n in sorted(sizes.items(), key=lambda kv: -kv[1]):
            print(f"{n:8d}  {obj}")


if __name__ == "__main__":
    main(sys.argv)
