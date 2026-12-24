"""Read the attached display's EDID over the HDMI connector's DDC bus, and list its modes.

    python -m diva.sw.edid                  # read, check and decode
    python -m diva.sw.edid --save tv.bin    # and keep the raw bytes
    python -m diva.sw.edid --file tv.bin    # decode a saved one (no board needed)
"""

import argparse
import sys
from pathlib import Path

EDID_ADDR = 0x50
HEADER = bytes.fromhex("00ffffffffffff00")
# The CTA-861 modes this board can make, and what else is worth a name.
VICS = {4: "720p60", 19: "720p50", 62: "720p30", 61: "720p25", 60: "720p24",
        1: "640x480p60", 3: "480p60", 18: "576p50", 16: "1080p60", 31: "1080p50",
        32: "1080p24", 33: "1080p25", 34: "1080p30"}
OURS = ("720p60", "720p50", "720p30", "720p25", "720p24", "800x600p60",
        "1080p30", "1080p24")


class DDC:
    """The DDC bus's I2C controller, by its registers (DdcTx and DdcRx: rdl/blocks/i2c.rdl)."""

    START, XFER, ACK, STOP = 1 << 8, 1 << 9, 1 << 10, 1 << 11
    ACKED, BUSY, TIMEOUT, HELD = 1 << 8, 1 << 9, 1 << 10, 1 << 11

    def __init__(self, wb):
        from .wb import registers
        r = registers()
        self.wb, self.tx, self.rx = wb, r["DdcTx"], r["DdcRx"]

    def lines(self):
        v = self.wb.read(self.rx)
        return v >> 12 & 1, v >> 13 & 1

    def transfer(self, tx):
        self.wb.write(self.tx, tx)
        while (v := self.wb.read(self.rx)) & self.BUSY:
            pass
        if v & self.TIMEOUT:
            raise OSError("DDC clock held low")
        return v

    def send(self, b, flags=0):
        """Returns whether it was acknowledged."""
        return bool(self.transfer(b | self.XFER | flags) & self.ACKED)

    def read(self, addr, reg, n):
        try:
            if not (self.send(addr << 1, self.START) and self.send(reg)):
                raise OSError(f"no answer from {addr:#x}")
            if not self.send(addr << 1 | 1, self.START):
                raise OSError(f"no answer from {addr:#x} to a read")
            return bytes(self.transfer(0xFF | self.XFER | (self.ACK if i < n - 1 else self.STOP))
                         & 0xFF for i in range(n))
        finally:
            if self.wb.read(self.rx) & self.HELD:
                self.transfer(self.STOP)


def read_edid(ddc):
    """Block 0, and the first extension if there is one."""
    edid = ddc.read(EDID_ADDR, 0, 128)
    if edid[:8] == HEADER and edid[126]:
        edid += ddc.read(EDID_ADDR, 128, 128)
    return edid


def _detailed(d):
    """(name, pixel clock in Hz) of an 18-byte detailed timing; None for a descriptor."""
    clk = (d[0] | d[1] << 8) * 10_000
    if not clk:
        return None
    h, hb = d[2] | (d[4] & 0xF0) << 4, d[3] | (d[4] & 0x0F) << 8
    v, vb = d[5] | (d[7] & 0xF0) << 4, d[6] | (d[7] & 0x0F) << 8
    if not (h + hb) * (v + vb):
        return None
    lace = bool(d[17] & 0x80)
    rate = clk / ((h + hb) * (v + vb))
    return f"{h}x{v}{'i' if lace else 'p'}{rate:.2f}", clk


def decode(edid):
    """A dict of what matters here. Raises ValueError if block 0 is no good; an extension that
    is bad is left out and noted."""
    if len(edid) < 128 or edid[:8] != HEADER:
        raise ValueError("no EDID header")
    if sum(edid[:128]) & 0xFF:
        raise ValueError("block 0: bad checksum")
    out = {"name": "", "preferred": None, "detailed": [], "modes": set(), "notes": []}
    if edid[35] & 1:
        out["modes"].add("800x600p60")
    if edid[35] >> 5 & 1:
        out["modes"].add("640x480p60")
    for i in range(54, 126, 18):
        d = edid[i:i + 18]
        t = _detailed(d)
        if t:
            out["detailed"].append(t)
        elif d[3] == 0xFC:
            out["name"] = d[5:18].split(b"\n")[0].decode("ascii", "replace").strip()
    if out["detailed"]:
        out["preferred"] = out["detailed"][0][0]
    if edid[126]:
        ext = edid[128:256]
        if len(ext) < 128 or sum(ext) & 0xFF:
            out["notes"].append("extension missing or bad: ignored")
        elif ext[0] == 2:
            end = ext[2]
            if end > 127:
                out["notes"].append("extension malformed: ignored")
                return out
            i = 4
            while i < end:
                tag, n = ext[i] >> 5, ext[i] & 31
                if i + 1 + n > end:
                    out["notes"].append("data block runs past its end: the rest ignored")
                    break
                if tag == 2:
                    for b in ext[i + 1:i + 1 + n]:
                        vic = b & 0x7F if 129 <= b <= 192 else b     # bit 7: native
                        out["modes"].add(VICS.get(vic, f"VIC {vic}"))
                i += 1 + n
            for j in range(end, 127 - 17, 18) if end >= 4 else ():
                t = _detailed(ext[j:j + 18])
                if not t:
                    break
                out["detailed"].append(t)
        else:
            out["notes"].append(f"extension of type {ext[0]:#x}: ignored")
    return out


def main():
    ap = argparse.ArgumentParser(prog="python -m diva.sw.edid", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", type=Path)
    ap.add_argument("--save", type=Path)
    args = ap.parse_args()
    if args.file:
        edid = args.file.read_bytes()
    else:
        from .wb import Bridge
        ddc = DDC(Bridge())
        print("lines idle: scl %d sda %d" % ddc.lines())
        try:
            edid = read_edid(ddc)
        except OSError as e:
            sys.exit(f"DDC: {e}")
    if args.save:
        args.save.write_bytes(edid)
    for i in range(0, len(edid), 16):
        print(f"{i:02x}: {edid[i:i + 16].hex(' ')}")
    d = decode(edid)
    print("name:", d["name"] or "(none)")
    print("preferred:", d["preferred"])
    print("detailed:", ", ".join(f"{n} ({c / 1e6:.2f} MHz)" for n, c in d["detailed"]))
    print("listed:", ", ".join(sorted(d["modes"])))
    print("this board can make:", ", ".join(m for m in OURS if m in d["modes"]) or "none listed")
    for n in d["notes"]:
        print("note:", n)


if __name__ == "__main__":
    main()
