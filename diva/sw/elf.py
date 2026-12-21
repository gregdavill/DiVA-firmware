"""Just enough of an ELF32 reader for the console: section contents by name, and the bytes at
an address in the loaded sections."""

import struct

SHF_ALLOC = 2
SHT_NOBITS = 8


class Elf:
    def __init__(self, path):
        self.path = path
        data = open(path, "rb").read()
        assert data[:4] == b"\x7fELF" and data[4] == 1 and data[5] == 1, f"{path}: not ELF32 LE"
        shoff, = struct.unpack_from("<I", data, 0x20)
        shentsize, shnum, shstrndx = struct.unpack_from("<HHH", data, 0x2E)
        heads = [struct.unpack_from("<IIIIII", data, shoff + n * shentsize) for n in range(shnum)]
        strtab = heads[shstrndx]
        names = data[strtab[4]:strtab[4] + strtab[5]]
        self.sections = {}
        self.loaded = []                          # (address, bytes)
        for name, kind, flags, addr, offset, size in heads:
            name = names[name:names.index(b"\0", name)].decode()
            body = b"" if kind == SHT_NOBITS else data[offset:offset + size]
            self.sections[name] = body
            if flags & SHF_ALLOC and kind != SHT_NOBITS and size:
                self.loaded.append((addr, body))

    def string_at(self, addr, limit=256):
        """The NUL-terminated string at `addr` in a loaded section, or None."""
        for base, body in self.loaded:
            if base <= addr < base + len(body):
                tail = body[addr - base:addr - base + limit]
                return tail.split(b"\0", 1)[0].decode(errors="replace")
        return None
