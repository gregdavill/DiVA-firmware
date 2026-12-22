"""The host's side of FwCmd, against a firmware of a few lines."""

import struct

import pytest

from diva.sw.settings import CommandFailed, ITEMS, Settings
from diva.sw.wb import registers

NAMES = {6: [b"Auto: 720p 60", b"720p 60", b"720p 50"], 7: [b"Camera", b"At 0.5\x06C"]}


class Board:
    def __init__(self):
        r = registers()
        self.cmd, self.reply, self.mem = r["FwCmd"], r["FwReply"], {}
        self.regs, self.values, self.busy = {self.cmd: 0, self.reply: 0}, [0] * len(ITEMS), 0

    def write(self, addr, v):
        assert addr == self.cmd and not self.regs[self.cmd] >> 24
        self.regs[addr], self.busy = v, 3

    def read(self, addr):
        if addr == self.cmd and self.regs[addr] >> 24:
            self.busy -= 1
            if not self.busy:
                self.run()
        if addr in self.regs:
            return self.regs[addr]
        return struct.unpack("<I", self.flash()[addr - 0x20000000:][:4])[0]

    def flash(self):
        return b"".join(n.ljust(17, b"\0") for k in NAMES for n in NAMES[k]) + bytes(64)

    def run(self):
        v = self.regs[self.cmd]
        op, item, value, bad = v >> 24, v >> 8 & 255, v & 255, 0
        names = NAMES.get(item, [])
        if op == 1:
            self.regs[self.reply] = len(names)
        elif op == 2:
            self.regs[self.reply] = self.values[item]
        elif op == 3:
            bad = value >= len(names)
            if not bad:
                self.values[item] = value
        elif op == 5:
            n = (item == 7) * len(NAMES[6]) + value
            self.regs[self.reply] = 0x20000000 + 17 * n
        self.regs[self.cmd] = bad << 16


def test_settings():
    s = Settings(Board())
    assert s.names("output") == ["Auto: 720p 60", "720p 60", "720p 50"]   # at any alignment
    assert s.names("ffc") == ["Camera", "At 0.5°C"]
    for given, want in (("720p50", 2), ("720p 60", 1), ("auto", 0), ("2", 2), (1, 1)):
        s.set("output", given)
        assert s.get("output") == want
    s.set("ffc", "at 0.5C")
    assert s.get("ffc") == 1
    with pytest.raises(ValueError):
        s.set("output", "720p")             # which?
    with pytest.raises(CommandFailed):
        s.set("output", 9)
    assert s.get("output") == 1


def test_older_firmware():
    class Old(Board):                       # no such registers: they read 0
        def write(self, addr, v):
            pass

    with pytest.raises(CommandFailed):
        Settings(Old()).board()


def test_not_running():
    class Dead(Board):
        def run(self):
            self.busy = 3

    with pytest.raises(TimeoutError):
        Settings(Dead()).command("GET", 0, timeout=0.05)
