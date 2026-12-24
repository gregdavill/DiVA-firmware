"""The board ID's record, the flash's commands, and choosing between boards."""

import json
from types import SimpleNamespace

import pytest

from diva.sw import board, wb


class FlashRegisters:
    """An SPI flash's security registers behind the SpiTx / SpiRx registers."""

    def __init__(self):
        r = wb.registers()
        self.tx, self.rx, self.cpu, self.reboot = (r[n] for n in
                                                   ("SpiTx", "SpiRx", "SysCpuCtrl", "SysReboot"))
        self.regs = {n: bytearray(b"\xff" * 256) for n in range(4)}
        self.sent, self.open, self.back, self.busy = b"", False, 0, 0
        self.wel, self.halted, self.rebooted = False, False, False

    def write(self, addr, v):
        if addr == self.cpu:
            self.halted = v == 1
        elif addr == self.reboot:
            assert not self.open
            self.rebooted = True
        elif addr == self.tx:
            assert self.halted and not self.busy
            assert bool(v >> 8 & 1) != self.open        # `start` with the first byte only
            if not self.open:
                self.sent = b""
            self.back = self.answer(len(self.sent))
            self.sent += bytes([v & 0xFF])
            self.open = not v >> 9 & 1
            self.busy = 2                               # for a read or two
            if not self.open:
                self.done(self.sent)

    def read(self, addr):
        assert addr == self.rx
        if self.busy:
            self.busy -= 1
            return 0x100 | 0xEE
        return self.back

    def answer(self, n):
        head, data = {0x48: (5, lambda: self.regs[self.sent[2]]), 0x05: (1, lambda: b"\0"),
                      0x9F: (1, lambda: b"\x1f\x85\x01")}.get(self.sent[0] if n else None, (n + 1, None))
        return data()[n - head] if n >= head else 0xEE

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
    p = FlashRegisters()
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
