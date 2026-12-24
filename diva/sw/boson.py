"""Talk to the Boson over its control UART (through the DiVA's BosonTx/BosonRx registers).

    python -m diva.sw.boson info          # serial number, part number, software revision
    python -m diva.sw.boson mono16        # 16-bit output (pre-AGC), no telemetry line
    python -m diva.sw.boson colour        # the camera's own palette, YCbCr (the LiteX setup)
    python -m diva.sw.boson ffc           # run a flat-field correction
    python -m diva.sw.boson cmd 0x00050002 [u32 ...]

FLIR's framed command protocol: 0x8E, channel 0, sequence, function and status words (big
endian), arguments, CRC-16 (polynomial 0x1021, initial 0x1D0F, over the unescaped bytes from
the channel to the end of the arguments), 0xAE; 0x8E/0xAE/0x9E in the frame are sent as 0x9E
and the byte minus 0x0D.
"""

import argparse
import struct
import sys
import time

START, END, ESC = 0x8E, 0xAE, 0x9E
_ESCAPED = {START: 0x81, END: 0xA1, ESC: 0x91}
_UNESCAPED = {v: k for k, v in _ESCAPED.items()}

FN = {
    "BOSON_GETCAMERASN": 0x00050002,
    "BOSON_GETCAMERAPN": 0x00050004,
    "BOSON_GETSENSORSN": 0x00050006,
    "BOSON_GETSENSORPN": 0x0005003F,
    "BOSON_RUNFFC": 0x00050007,
    "BOSON_GETSOFTWAREREV": 0x00050022,
    "TELEMETRY_SETSTATE": 0x00040001,
    "DVO_SETANALOGVIDEOSTATE": 0x00060004,
    "DVO_SETOUTPUTFORMAT": 0x00060006,
    "DVO_APPLYCUSTOMSETTINGS": 0x0006000C,
    "DVO_SETDISPLAYMODE": 0x0006000D,
    "DVO_SETTYPE": 0x0006000F,
    "DVO_GETTYPE": 0x00060010,
    "DVO_SETOUTPUTYCBCRSETTINGS": 0x00060008,
}
# FLR_DVO_TYPE: MONO16 (pre-AGC 16 bit), MONO8, COLOR (as the FLIR SDK numbers them).
DVO_MONO16, DVO_MONO8, DVO_COLOR = 0, 1, 2


def crc16(data, crc=0x1D0F):
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = (crc << 1 ^ 0x1021) if crc & 0x8000 else crc << 1
            crc &= 0xFFFF
    return crc


def frame(seq, fn, args=b""):
    body = bytes([0]) + struct.pack(">III", seq, fn, 0xFFFFFFFF) + args
    body += struct.pack(">H", crc16(body))
    out = bytearray([START])
    for b in body:
        out += bytes([ESC, _ESCAPED[b]]) if b in _ESCAPED else bytes([b])
    out.append(END)
    return bytes(out)


def unframe(raw):
    """(seq, fn, status, data) from a received frame (START..END), checking its CRC."""
    if raw[0] != START or raw[-1] != END:
        raise ValueError("not a frame")
    body, it = bytearray(), iter(raw[1:-1])
    for b in it:
        body.append(_UNESCAPED[next(it)] if b == ESC else b)
    if crc16(body) != 0:
        raise ValueError(f"bad CRC in {raw.hex()}")
    seq, fn, status = struct.unpack(">III", body[1:13])
    return seq, fn, status, bytes(body[13:-2])


class Boson:
    def __init__(self, wb):
        from .wb import registers
        self.wb = wb
        r = registers()
        self.tx, self.rx, self.lend = r["BosonTx"], r["BosonRx"], r["FwUart"]
        self.seq = int(time.time()) & 0xFFFF

    def command(self, fn, args=b"", timeout=1.0):
        """A command's reply. The firmware lends the UART for it, or it would take the reply."""
        self.wb.write(self.lend, 1)
        try:
            t0 = time.time()
            while not self.wb.read(self.lend) & 2 and time.time() - t0 < 1:
                pass                                  # (not for ever: it may not be running)
            return self._command(fn, args, timeout)
        finally:
            self.wb.write(self.lend, 0)

    def _command(self, fn, args, timeout):
        while self.wb.read(self.rx) & 0x100:          # drop anything stale
            pass
        self.seq = (self.seq + 1) & 0x7FFFFFFF
        for b in frame(self.seq, fn, args):
            self.wb.write(self.tx, b)
        raw, t0 = bytearray(), time.time()
        while time.time() - t0 < timeout:
            v = self.wb.read(self.rx)
            if not v & 0x100:
                continue
            b = v & 0xFF
            if not raw and b != START:
                continue
            raw.append(b)
            if b == END and len(raw) > 2:
                seq, rfn, status, data = unframe(bytes(raw))
                if seq != self.seq or rfn != fn:    # a late reply to an earlier command
                    raw.clear()
                    continue
                if status != 0:
                    raise RuntimeError(f"function {fn:#010x}: status {status:#x}")
                return data
        raise TimeoutError(f"function {fn:#010x}: no reply (is a Boson attached?)")

    def set(self, name, *values):
        return self.command(FN[name], b"".join(struct.pack(">I", v) for v in values))


def main():
    from .wb import Bridge
    ap = argparse.ArgumentParser(prog="python -m diva.sw.boson", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("info", "mono16", "colour", "ffc"):
        sub.add_parser(name)
    c = sub.add_parser("cmd")
    c.add_argument("fn", type=lambda v: int(v, 0))
    c.add_argument("args", nargs="*", type=lambda v: int(v, 0))
    args = ap.parse_args()

    b = Boson(Bridge())
    if args.cmd == "info":
        sn = struct.unpack(">I", b.set("BOSON_GETCAMERASN"))[0]
        pn = b.set("BOSON_GETCAMERAPN").rstrip(b"\0").decode(errors="replace")
        ssn = struct.unpack(">I", b.set("BOSON_GETSENSORSN"))[0]
        spn = b.set("BOSON_GETSENSORPN").rstrip(b"\0").decode(errors="replace")
        rev = struct.unpack(">III", b.set("BOSON_GETSOFTWAREREV"))
        dvo = struct.unpack(">I", b.set("DVO_GETTYPE"))[0]
        print(f"serial {sn}  part {pn}  software {'.'.join(map(str, rev))}  dvo type {dvo}")
        print(f"sensor serial {ssn}  part {spn}")
    elif args.cmd == "mono16":
        b.set("DVO_SETDISPLAYMODE", 0)
        b.set("TELEMETRY_SETSTATE", 0)
        b.set("DVO_SETANALOGVIDEOSTATE", 0)
        b.set("DVO_SETTYPE", DVO_MONO16)
        b.set("DVO_APPLYCUSTOMSETTINGS")
        print("16-bit output; show it with: python -m diva.sw.video on --source boson")
    elif args.cmd == "colour":
        b.set("DVO_SETDISPLAYMODE", 0)
        b.set("TELEMETRY_SETSTATE", 0)
        b.set("DVO_SETANALOGVIDEOSTATE", 0)
        b.set("DVO_SETOUTPUTFORMAT", 1)
        b.set("DVO_SETOUTPUTYCBCRSETTINGS", 0, 1, 0)
        b.set("DVO_SETTYPE", DVO_COLOR)
        b.set("DVO_APPLYCUSTOMSETTINGS")
    elif args.cmd == "ffc":
        b.set("BOSON_RUNFFC")
    elif args.cmd == "cmd":
        data = b.command(args.fn, b"".join(struct.pack(">I", v) for v in args.args))
        print(data.hex())


if __name__ == "__main__":
    main()
