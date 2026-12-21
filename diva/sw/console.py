"""Print the firmware's log over the USB bridge.

The firmware writes binary records into a ring in the boot RAM (diva/fw/common/console.h): a
header (the image, the offset of the format string in that image's `.logstr` section, the
argument count) and the arguments. The format strings live only in the ELFs, so this reads
them from there: by default the boot program's and the application's from the newest build.

    python -m diva.sw.console            # what is there now
    python -m diva.sw.console -f         # and keep following it
    python -m diva.sw.console --fw build/video/fw
"""

import argparse
import re
import struct
import time
from pathlib import Path

from diva.sw.elf import Elf

CONSOLE_ADDR = 0x1F00    # diva/fw/common/console.h
CONSOLE_MAGIC = 0x4C4F4731
WORDS = 62
IMAGES = ("boot", "app")       # LOG_IMAGE 0, 1

_SPEC = re.compile(r"%([-+ #0]*)(\d*)(?:\.(\d+))?(?:hh|h|ll|l|z)?([diuxXcsp%])")


def read_ring(wb):
    magic, head = wb.read(CONSOLE_ADDR), wb.read(CONSOLE_ADDR + 4)
    ring = [wb.read(CONSOLE_ADDR + 8 + 4 * i) for i in range(WORDS)]
    return magic, head, ring


def cformat(fmt, args, elf):
    """printf's conversions on 32-bit arguments (a `%s` reads the string from the ELF)."""
    args = list(args)

    def one(m):
        flags, width, prec, conv = m.groups()
        if conv == "%":
            return "%"
        v = args.pop(0) if args else 0
        if conv in "di":
            v = v - (1 << 32) if v & 0x80000000 else v
            conv = "d"
        elif conv == "u":
            conv = "d"
        elif conv == "p":
            return f"0x{v:08x}"
        elif conv == "s":
            s = elf.string_at(v)
            v = s if s is not None else f"<{v:#x}>"
        elif conv == "c":
            v = chr(v & 0xFF)
        return f"%{flags}{width}{'.' + prec if prec else ''}{conv}" % v
    return _SPEC.sub(one, fmt)


class Decoder:
    def __init__(self, elfs):
        self.elfs = elfs                  # LOG_IMAGE → Elf

    def record(self, words):
        """(text, words used) for the record starting at words[0], or (None, 1) to resync."""
        h = words[0]
        if h >> 28 != 0xA:
            return None, 1
        n, image, offset = (h >> 24) & 15, (h >> 20) & 15, h & 0xFFFFF
        if n >= len(words):
            return "", 0                  # not all there yet
        elf = self.elfs.get(image)
        if elf is None:
            return f"[image {image}: no ELF] {offset:#x} {words[1:n + 1]}\n", n + 1
        strings = elf.sections.get(".logstr", b"")
        if offset >= len(strings):
            return None, 1
        fmt = strings[offset:strings.index(b"\0", offset)].decode(errors="replace")
        return cformat(fmt, words[1:n + 1], elf), n + 1

    def decode(self, ring, head, since):
        """The text of the records from word `since` to `head`; returns (text, next since)."""
        lost = head - since > WORDS
        since = max(since, head - WORDS)
        words = [ring[n % WORDS] for n in range(since, head)]
        out = ["[... lost]\n"] if lost and since else []
        i = 0
        while i < len(words):
            text, used = self.record(words[i:])
            if used == 0:
                break
            if text is not None:
                out.append(text)
            i += used
        return "".join(out), since + i


def find_fw():
    root = Path(__file__).resolve().parents[2] / "build"
    found = sorted(root.glob("*/fw/app.elf"), key=lambda p: p.stat().st_mtime)
    return found[-1].parent if found else None


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-f", "--follow", action="store_true")
    ap.add_argument("--fw", type=Path, help="the firmware's build directory (boot.elf, app.elf)")
    args = ap.parse_args()
    fw = args.fw or find_fw()
    if fw is None:
        raise SystemExit("no firmware build found: give --fw")
    elfs = {n: Elf(fw / f"{name}.elf") for n, name in enumerate(IMAGES)
            if (fw / f"{name}.elf").exists()}
    dec = Decoder(elfs)

    from diva.sw.wb import Bridge
    wb = Bridge()
    magic, head, ring = read_ring(wb)
    if magic != CONSOLE_MAGIC:
        raise SystemExit(f"no log (magic {magic:#010x})")
    text, since = dec.decode(ring, head, 0)
    print(text, end="", flush=True)
    while args.follow:
        time.sleep(0.1)
        _, head, ring = read_ring(wb)
        text, since = dec.decode(ring, head, since)
        print(text, end="", flush=True)


if __name__ == "__main__":
    main()
