"""Restarting a board (wb.reboot) against ones that do and do not come back."""

import subprocess
import sys
from types import SimpleNamespace

import pytest

from diva.sw import wb

A, B = {wb.APP}, {wb.BOOTLOADER}


def run(monkeypatch, seen, bootloader, *, hangs=False):
    """`seen`: what is on the port at each look, the last for good. Returns the request's process."""
    code = "import time; time.sleep(60)" if hangs else "pass"
    asked = []

    def ask(at, addr, value):
        asked.append((at, addr, value, subprocess.Popen([sys.executable, "-c", code])))
        return asked[-1][3]
    looks = iter(seen)
    last = [None]

    def on_port(at):
        last[0] = next(looks, last[0])
        return last[0]
    monkeypatch.setattr(wb, "_ask", ask)
    monkeypatch.setattr(wb, "_on_port", on_port)
    monkeypatch.setattr(wb.usb.util, "dispose_resources", lambda d: None)
    dev = SimpleNamespace(bus=3, port_numbers=(1, 4))
    try:
        wb.reboot(SimpleNamespace(dev=dev), bootloader, ask_s=0.3, back_s=1)
    finally:
        (at, addr, value, process), = asked
        assert (at, addr, value) == ("3-1.4", wb.registers()["SysReboot"],
                                     0xB0 if bootloader else 0xAC)
        assert process.poll() is not None           # nothing left running


@pytest.mark.parametrize("hangs", (False, True))
@pytest.mark.parametrize("seen, bootloader", (([A, A, set(), B], True), ([A, B], True),
                                              ([A, set(), set(), A], False)))
def test_back(monkeypatch, seen, bootloader, hangs):
    run(monkeypatch, seen, bootloader, hangs=hangs)


@pytest.mark.parametrize("seen, bootloader, says", (
    ([A], True, "did not restart"), ([A], False, "did not restart"),
    ([A, set()], True, "was not back"), ([A, set(), A], True, "started the application"),
    ([A, set(), B], False, "stayed in the bootloader")))
def test_not_back(monkeypatch, seen, bootloader, says):
    with pytest.raises(SystemExit, match=says):
        run(monkeypatch, seen, bootloader, hangs=True)
