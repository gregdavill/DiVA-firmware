"""Peek and poke the DiVA's Wishbone bus over USB (the LiteX-eptri control requests).

    python -m diva.sw.wb                      # the system registers, by name
    python -m diva.sw.wb read  0xF0000008
    python -m diva.sw.wb write 0xF0000008 0x1234
    python -m diva.sw.wb reboot [--bootloader]     # and wait for it to be back
    python -m diva.sw.wb boards               # the boards attached, and their USB ports

With more than one board attached, every tool here needs to be told which, in the environment:
DIVA_BOARD=<the end of its UUID>, or DIVA_PORT=2-1.3 (as `boards` prints them). Prefer the
UUID: ports change as boards are moved. With only one attached, DIVA_BOARD still has to match.

The same protocol as `wishbone-tool` (litex-hub wishbone-utils): vendor requests 0x43
(write) and 0xC3 (read), bRequest 0, the byte address in wValue (low) and wIndex (high).
"""

import argparse
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

import usb.core
import usb.util

from diva.platform import DFU_PID, DFU_VID
from diva.soc.memory_map import memory_map, RDL_PATH

VID, PID = APP = 0x1209, 0x5af1
BOOTLOADER = DFU_VID, DFU_PID


def port(dev):
    """The USB port a device is on, as Linux writes it: the bus, then each hub's port."""
    return f"{dev.bus}-" + ".".join(str(p) for p in dev.port_numbers or ())


def find_board(devices, want=None):
    """The one device to use: on port `want`, or the only one there is."""
    devices = list(devices)
    if want:
        devices = [d for d in devices if port(d) == want]
    if not devices:
        sys.exit(f"no device {VID:04x}:{PID:04x}{f' on port {want}' if want else ''}: "
                 "is the DiVA SoC running?")
    if len(devices) > 1:
        sys.exit("more than one board: set DIVA_PORT to one of "
                 + ", ".join(sorted(port(d) for d in devices)))
    return devices[0]


def board_id(dev):
    """A board's ID from its firmware (fw/app/board.h), or None: too old, or not running."""
    from .settings import CommandFailed, Settings
    try:
        return Settings(Bridge(dev=dev)).board()
    except (CommandFailed, TimeoutError, ValueError, usb.core.USBError):
        return None


def find_by_id(devices, want):
    """The device whose board's ID ends in `want`."""
    ids = [(d, board_id(d)) for d in devices]
    hits = [d for d, i in ids if i and i.endswith(want.lower())]
    if len(hits) != 1:
        sys.exit(f"{len(hits) or 'no'} board{'s' * (len(hits) > 1)} with an ID ending in {want}; "
                 f"attached: {', '.join(f'{port(d)} {i}' for d, i in ids) or 'none'}")
    return hits[0]


def _attached():
    return usb.core.find(find_all=True, idVendor=VID, idProduct=PID)


class Bridge:
    def __init__(self, timeout_ms=1000, dev=None):
        if dev is None and (want := os.environ.get("DIVA_BOARD")):
            dev = find_by_id(_attached(), want)
        self.dev = dev or find_board(_attached(), os.environ.get("DIVA_PORT"))
        self.timeout = timeout_ms

    def read(self, addr):
        data = self.dev.ctrl_transfer(0xC3, 0, addr & 0xFFFF, addr >> 16, 4, self.timeout)
        return struct.unpack("<I", bytes(data))[0]

    def write(self, addr, value):
        self.dev.ctrl_transfer(0x43, 0, addr & 0xFFFF, addr >> 16,
                               struct.pack("<I", value & 0xFFFF_FFFF), self.timeout)


def _on_port(at):
    """The (vendor, product) IDs of the DiVA's two selves, application and bootloader, on a port."""
    return {(d.idVendor, d.idProduct) for d in usb.core.find(find_all=True)
            if (d.idVendor, d.idProduct) in (APP, BOOTLOADER) and port(d) == at}


def _ask(at, addr, value):
    """Start a write to the board on port `at`, in a process of its own."""
    env = {k: v for k, v in os.environ.items() if k != "DIVA_BOARD"}
    env |= {"DIVA_PORT": at, "PYTHONPATH": os.pathsep.join(p or os.getcwd() for p in sys.path)}
    return subprocess.Popen([sys.executable, "-m", "diva.sw.wb", "write", hex(addr), hex(value)],
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def reboot(wb, bootloader=False, *, ask_s=3, back_s=20):
    """Restart the board, and wait for it to be back on its USB port: as the bootloader, or the
    application. Exits with a message if it is not. `wb` is of no use afterwards.

    A board can leave the bus before it has answered (gateware before RebootTimer does), and the
    host's USB library may then wait for ever, whatever the time-out. So the request is another
    process's, stopped after `ask_s`; whether it worked is seen from what comes back.
    """
    c = memory_map().constants
    at = port(wb.dev)
    usb.util.dispose_resources(wb.dev)
    ask = _ask(at, registers()["SysReboot"],
               c["SYS_REBOOT_KEY_BOOTLOADER" if bootloader else "SYS_REBOOT_KEY_REBOOT"])
    start, left, back = time.monotonic(), False, None
    try:
        while back is None and (t := time.monotonic() - start) < back_s:
            if t > ask_s and ask.poll() is None:
                ask.kill()
            here = _on_port(at)
            if BOOTLOADER in here:
                back = BOOTLOADER
            elif APP not in here:
                left = True
            elif left:
                back = APP
            if back is None:
                time.sleep(0.1)
    finally:
        if ask.poll() is None:
            ask.kill()
        try:
            ask.wait(1)
        except subprocess.TimeoutExpired:
            pass                        # stuck in the kernel: left behind
    if back == (BOOTLOADER if bootloader else APP):
        return
    sys.exit(f"the board on port {at} " + (
        "did not restart" if not left and back is None else
        f"left the USB and was not back in {back_s} s" if back is None else
        "started the application again: its bootloader does not stay when asked (foboot?)"
        if bootloader else "stayed in the bootloader"))


def registers(rdl_path=RDL_PATH):
    """{name: byte address} for the registers in `rdl_path`."""
    return {r.name: r.address for r in memory_map(rdl_path).registers.values()}


def main():
    ap = argparse.ArgumentParser(prog="python -m diva.sw.wb")
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("read");   r.add_argument("addr", type=lambda v: int(v, 0))
    w = sub.add_parser("write");  w.add_argument("addr", type=lambda v: int(v, 0))
    w.add_argument("value", type=lambda v: int(v, 0))
    b = sub.add_parser("reboot"); b.add_argument("--bootloader", action="store_true")
    sub.add_parser("boards")
    args = ap.parse_args()

    if args.cmd == "boards":
        for dev in _attached():
            print(f"{port(dev):10} {board_id(dev) or '(its firmware gives no ID)'}")
        return
    bridge = Bridge()
    regs = registers()
    if args.cmd == "read":
        print(f"{bridge.read(args.addr):#010x}")
    elif args.cmd == "write":
        bridge.write(args.addr, args.value)
    elif args.cmd == "reboot":
        reboot(bridge, args.bootloader)
    else:
        for name, addr in regs.items():
            if name == "SysReboot":
                continue
            print(f"{addr:#010x}  {name:8s} {bridge.read(addr):#010x}")


if __name__ == "__main__":
    main()
