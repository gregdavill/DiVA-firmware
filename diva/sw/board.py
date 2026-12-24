"""A board's ID: a UUID in security register 1 of its configuration flash, in the form the
bootloader reads (tinybx-bootloader's tools/program_security_page.py):

    {"boardmeta": {"name": "DiVA", "hver": "r0.3", "uuid": "<uuid>"}}

    python -m diva.sw.board               # what the flash holds
    python -m diva.sw.board --program     # give it a new UUID, if it has none
    python -m diva.sw.board --program --uuid 0195f0e2-...

These go to the flash's pins over USB, with the CPU held, and restart the board after. To see the
IDs without a restart: `python -m diva.sw.wb boards`. The register is never locked, so it can be
written again; --replace is needed to write over something.
"""

import argparse
import json
import os
import re
import time
import uuid

from .wb import Bridge, reboot, registers

WREN, RDSR, RDID, SEC_READ, SEC_PROG, SEC_ERASE = 0x06, 0x05, 0x9F, 0x48, 0x42, 0x44
REGISTER, SIZE = 1, 256


def uuid7():
    """A UUID with the time first (RFC 9562), as the bootloader's tool makes."""
    v = int(time.time() * 1000) << 80 | int.from_bytes(os.urandom(10), "big")
    v = v & ~(0xF << 76) | 7 << 76
    return uuid.UUID(int=v & ~(3 << 62) | 2 << 62)


def record(board_uuid, hver):
    return json.dumps({"boardmeta": {"name": "DiVA", "hver": hver,
                                     "uuid": str(board_uuid)}}).encode()


def find_uuid(data):
    m = re.search(rb'"uuid" *: *"([!#-~]{1,36})"', data)
    return m[1].decode() if m else None


class Flash:
    """The configuration flash, by its pins (the SpiOut and SpiIn registers)."""

    def __init__(self, wb):
        r = registers()
        self.wb, self.out, self.inp, self.cpu = wb, r["SpiOut"], r["SpiIn"], r["SysCpuCtrl"]

    def __enter__(self):
        self.wb.write(self.cpu, 1)      # it runs from this flash
        self.wb.write(self.out, 1)
        return self

    def __exit__(self, *exc):
        self.wb.write(self.out, 0)
        reboot(self.wb)                 # (not just the CPU: the memory's clock has been set up)

    def transfer(self, data, n=0):
        self.wb.write(self.out, 3)
        got = bytearray()
        for i, byte in enumerate(bytes(data) + bytes(n)):
            v = 0
            for bit in range(7, -1, -1):
                pins = 3 | (byte >> bit & 1) << 3
                self.wb.write(self.out, pins)
                self.wb.write(self.out, pins | 4)
                if i >= len(data):
                    v = v << 1 | self.wb.read(self.inp) & 1
            if i >= len(data):
                got.append(v)
        self.wb.write(self.out, 1)
        return bytes(got)

    def security_read(self, reg, n=SIZE):
        return self.transfer([SEC_READ, 0, reg, 0, 0], n)

    def _write(self, data):
        self.transfer([WREN])
        self.transfer(data)
        t = time.monotonic()
        while self.transfer([RDSR], 1)[0] & 1:
            if time.monotonic() - t > 2:
                raise SystemExit("the flash stays busy")

    def security_write(self, reg, data):
        assert reg in (1, 2, 3) and len(data) <= SIZE
        self._write([SEC_ERASE, 0, reg, 0])
        self._write(bytes([SEC_PROG, 0, reg, 0]) + data)
        if (got := self.security_read(reg, len(data))) != data:
            raise SystemExit(f"it reads back wrong: {got}")


def main():
    ap = argparse.ArgumentParser(prog="python -m diva.sw.board", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--program", action="store_true", help="write a UUID")
    ap.add_argument("--uuid", type=uuid.UUID, help="this one, not a new one")
    ap.add_argument("--hver", default="r0.3", help="the board's version (default: r0.3)")
    ap.add_argument("--replace", action="store_true", help="even if the register is not blank")
    args = ap.parse_args()
    with Flash(Bridge()) as f:
        jedec = f.transfer([RDID], 3)
        if jedec != bytes([0x1F, 0x85, 0x01]):
            raise SystemExit(f"not the AT25SF081 this knows: JEDEC ID {jedec.hex()}")
        now = f.security_read(REGISTER)
        if args.program:
            if now.strip(b"\xff") and not args.replace:
                raise SystemExit(f"the register is not blank (--replace): {now.rstrip(bytes([255]))}")
            f.security_write(REGISTER, record(args.uuid or uuid7(), args.hver))
            now = f.security_read(REGISTER)
        print(f"UUID:    {find_uuid(now) or 'none'}")
        print(f"record:  {now.rstrip(bytes([255])).decode('ascii', 'replace') or 'blank'}")
        print(f"factory: {f.security_read(0, 13).hex()}")


if __name__ == "__main__":
    main()
