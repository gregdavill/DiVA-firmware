"""Peek and poke the DiVA's Wishbone bus over USB (the LiteX-eptri control requests).

    python -m diva.sw.wb                      # the system registers, by name
    python -m diva.sw.wb read  0xF0000008
    python -m diva.sw.wb write 0xF0000008 0x1234
    python -m diva.sw.wb reboot [--bootloader]

The same protocol as `wishbone-tool` (litex-hub wishbone-utils): vendor requests 0x43
(write) and 0xC3 (read), bRequest 0, the byte address in wValue (low) and wIndex (high).
"""

import argparse
import struct
import sys
from pathlib import Path

import usb.core

from diva.soc.memory_map import memory_map, RDL_PATH

VID, PID = 0x1209, 0x5af1


class Bridge:
    def __init__(self, timeout_ms=1000):
        self.dev = usb.core.find(idVendor=VID, idProduct=PID)
        if self.dev is None:
            sys.exit(f"no device {VID:04x}:{PID:04x}: is the DiVA SoC running?")
        self.timeout = timeout_ms

    def read(self, addr):
        data = self.dev.ctrl_transfer(0xC3, 0, addr & 0xFFFF, addr >> 16, 4, self.timeout)
        return struct.unpack("<I", bytes(data))[0]

    def write(self, addr, value):
        self.dev.ctrl_transfer(0x43, 0, addr & 0xFFFF, addr >> 16,
                               struct.pack("<I", value & 0xFFFF_FFFF), self.timeout)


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
    args = ap.parse_args()

    bridge = Bridge()
    regs = registers()
    if args.cmd == "read":
        print(f"{bridge.read(args.addr):#010x}")
    elif args.cmd == "write":
        bridge.write(args.addr, args.value)
    elif args.cmd == "reboot":
        c = memory_map().constants
        bridge.write(regs["Reboot"], c["REBOOT_KEY_BOOTLOADER" if args.bootloader
                                       else "REBOOT_KEY_REBOOT"])
    else:
        for name, addr in regs.items():
            if name == "Reboot":
                continue
            print(f"{addr:#010x}  {name:8s} {bridge.read(addr):#010x}")


if __name__ == "__main__":
    main()
