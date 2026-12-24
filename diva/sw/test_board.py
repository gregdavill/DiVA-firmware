"""The board ID's record, the flash's commands on the pins, and choosing between boards."""

import json
from types import SimpleNamespace

import pytest

from diva.sw import board, wb


class Pins:
    """An SPI flash's security registers behind the SpiOut / SpiIn registers."""

    def __init__(self):
        r = wb.registers()
        self.out, self.inp, self.cpu, self.reboot = (r[n] for n in
                                                     ("SpiOut", "SpiIn", "SysCpuCtrl", "SysReboot"))
        self.regs = {n: bytearray(b"\xff" * 256) for n in range(4)}
        self.pins, self.bits, self.wel, self.halted, self.rebooted = 0, [], False, False, False

    def write(self, addr, v):
        if addr == self.cpu:
            self.halted = v == 1
        elif addr == self.reboot:
            self.rebooted = True
        elif addr == self.out:
            assert self.halted
            if v & 4 and not self.pins & 4 and v & 2:
                self.bits.append(v >> 3 & 1)
            if self.pins & 2 and not v & 2:
                self.done(self.bytes())
                self.bits = []
            self.pins = v

    def bytes(self):
        b = self.bits
        return bytes(int("".join(map(str, b[i:i + 8])), 2) for i in range(0, len(b) // 8 * 8, 8))

    def read(self, addr):
        assert addr == self.inp
        n = len(self.bits) - 1
        d = self.bytes()
        cmd = int("".join(map(str, self.bits[:8])), 2)
        head = {0x48: 5, 0x05: 1, 0x9F: 1}[cmd]
        data = {0x48: lambda: self.regs[self.bits_int(16, 24)], 0x05: lambda: b"\0",
                0x9F: lambda: b"\x1f\x85\x01"}[cmd]()
        k = n - 8 * head
        return data[k // 8] >> (7 - k % 8) & 1

    def bits_int(self, a, b):
        return int("".join(map(str, self.bits[a:b])), 2)

    def done(self, d):
        if d[0] == 0x06:
            self.wel = True
        elif d[0] in (0x44, 0x42):
            assert self.wel
            self.wel = False
            if d[0] == 0x44:
                self.regs[d[2]][:] = b"\xff" * 256
            else:
                for i, b in enumerate(d[4:]):
                    self.regs[d[2]][i] &= b


def test_program(monkeypatch, capsys):
    p = Pins()
    monkeypatch.setattr(board, "Bridge", lambda: p)
    monkeypatch.setattr(board, "reboot", lambda b: b.write(b.reboot, 0xAC))
    monkeypatch.setattr("sys.argv", ["board", "--program"])
    board.main()
    stored = json.loads(bytes(p.regs[1]).rstrip(b"\xff"))["boardmeta"]
    assert stored["name"] == "DiVA" and stored["uuid"] in capsys.readouterr().out
    assert board.uuid.UUID(stored["uuid"]).version == 7 and p.rebooted
    was = bytes(p.regs[1])
    with pytest.raises(SystemExit):         # not over the one it has
        board.main()
    assert bytes(p.regs[1]) == was
    monkeypatch.setattr("sys.argv", ["board", "--program", "--replace", "--uuid", "1" * 32])
    board.main()
    assert board.find_uuid(bytes(p.regs[1])) == "11111111-1111-1111-1111-111111111111"
    assert all(p.regs[n] == b"\xff" * 256 for n in (0, 2, 3))


def test_choosing_a_board():
    a, b = (SimpleNamespace(bus=n, port_numbers=p) for n, p in ((2, (1,)), (0, (1, 3))))
    assert wb.find_board([a]) is a
    assert wb.find_board([a, b], "0-1.3") is b
    for devices, want in (([], None), ([a, b], None), ([a], "0-1.3")):
        with pytest.raises(SystemExit):
            wb.find_board(devices, want)


def test_choosing_by_id(monkeypatch):
    ids = {"a": "01a2-52993c", "b": "01a2-b65486", "old": None}
    monkeypatch.setattr(wb, "board_id", lambda d: ids[d.name])
    devs = [SimpleNamespace(name=n, bus=i, port_numbers=(1,)) for i, n in enumerate(ids)]
    assert wb.find_by_id(devs, "B65486").name == "b"
    for devices, want in ((devs, "ffff"), (devs, "") , (devs[:1], "b65486"), ([], "b65486")):
        with pytest.raises(SystemExit):     # none, more than one, the wrong one, nothing there
            wb.find_by_id(devices, want)
