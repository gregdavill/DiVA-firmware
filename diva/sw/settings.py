"""The firmware's settings, from the host: straight to its model (FwCmd), so it does not matter
what the menu shows or who is pressing the buttons; the menu shows the changes.

    python -m diva.sw.settings                      # them all
    python -m diva.sw.settings output               # one, and what it may be
    python -m diva.sw.settings output=720p50 smoothing=off     # by name or by number
    python -m diva.sw.settings --save palette=2     # and keep them over a restart
    python -m diva.sw.settings --defaults
    python -m diva.sw.settings --ffc                # run a flat field correction

Changes are applied at once, and lost at a restart unless saved (here or from the menu).
"""

import argparse
import re
import struct
import time

from .wb import Bridge, registers
from diva.soc.memory_map import memory_map

# Short names for the items, in the firmware's numbering (fw/app/model.h, M_).
ITEMS = ("palette", "contrast", "scaling", "averager", "status", "smoothing", "output", "ffc",
         "histogram")


class CommandFailed(RuntimeError):
    pass


def _plain(s):
    return re.sub(r"[^a-z0-9.:]", "", s.lower())


class Settings:
    def __init__(self, wb=None):
        self.wb = wb or Bridge()
        self.r = registers()
        self.ops = memory_map().registers["FwCmd"].fields["op"].enum

    def command(self, op, item=0, value=0, timeout=5):
        """One command to the firmware; its reply. (Setting the output or the averager talks to
        the camera, which can take a second or two.)"""
        self._wait(timeout)                     # another tool's, perhaps
        self.wb.write(self.r["FwCmd"], self.ops[op] << 24 | item << 8 | value)
        if self._wait(timeout) >> 16 & 1:
            raise CommandFailed(f"the firmware refused {op} item {item} value {value}")
        return self.wb.read(self.r["FwReply"])

    def _wait(self, timeout):
        t = time.monotonic()
        while (v := self.wb.read(self.r["FwCmd"])) >> 24:
            if time.monotonic() - t > timeout:
                raise TimeoutError("the firmware is not taking commands (is it running?)")
            time.sleep(0.002)
        return v

    def _string(self, addr):
        if not addr:
            raise CommandFailed("no answer: the firmware is from before these commands")
        out = b""
        for a in range(addr & ~3, (addr & ~3) + 64, 4):
            out += struct.pack("<I", self.wb.read(a))
            s = out[addr & 3:]
            if b"\0" in s:
                return s[:s.index(b"\0")].replace(b"\x06", "°".encode()).decode()
        raise ValueError(f"no string at {addr:#x}")

    def item(self, name):
        return name if isinstance(name, int) else ITEMS.index(name)

    def get(self, item):
        return self.command("GET", self.item(item))

    def set(self, item, value):
        """`value`: a number or a name."""
        i = self.item(item)
        return self.command("SET", i, self.value(i, value))

    def names(self, item):
        i = self.item(item)
        return [self._string(self.command("NAME", i, v)) for v in range(self.command("COUNT", i))]

    def value(self, item, value):
        if isinstance(value, int):
            return value
        names = [_plain(n) for n in self.names(item)]
        hits = [i for i, n in enumerate(names) if n == _plain(value)]
        hits = hits or [i for i, n in enumerate(names) if n.startswith(_plain(value))]
        if len(hits) == 1:
            return hits[0]
        if value.isdecimal():
            return int(value)
        raise ValueError(f"{value!r}: one of {', '.join(self.names(item))}")

    def all(self):
        return [self.get(i) for i in range(len(ITEMS))]

    def save(self):
        self.command("SAVE")

    def defaults(self):
        self.command("DEFAULTS")

    def board(self):
        return self._string(self.command("BOARD", timeout=1))

    def ffc(self):
        self.command("FFC")


def main():
    ap = argparse.ArgumentParser(prog="python -m diva.sw.settings", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("items", nargs="*", metavar="item[=value]", help=", ".join(ITEMS))
    ap.add_argument("--defaults", action="store_true", help="first set them all to the defaults")
    ap.add_argument("--save", action="store_true", help="keep the settings over a restart")
    ap.add_argument("--ffc", action="store_true", help="run a flat field correction")
    args = ap.parse_args()
    for a in args.items:
        if a.partition("=")[0] not in ITEMS:
            ap.error(f"{a}: no such setting (there are {', '.join(ITEMS)})")
    s = Settings()
    try:
        if not s.command("COUNT", 0):
            raise CommandFailed("the firmware is from before these commands")
        if args.defaults:
            s.defaults()
        for a in args.items:
            name, eq, value = a.partition("=")
            if eq:
                s.set(name, value)
            now, names = s.get(name), s.names(name)
            print(f"{name}: {names[now]}" + ("" if eq else
                  "".join(f"\n  {'*' if i == now else ' '} {i} {n}" for i, n in enumerate(names))))
        if args.ffc:
            s.ffc()
        if args.save:
            s.save()
        if not args.items:
            for i, name in enumerate(ITEMS):
                print(f"{name:10} {s.names(i)[s.get(i)]}")
    except (CommandFailed, TimeoutError, ValueError) as e:
        raise SystemExit(f"{e}")


if __name__ == "__main__":
    main()
