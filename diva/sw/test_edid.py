import unittest

from diva.sw.edid import DDC, HEADER, decode, read_edid

DTD_720P60 = bytes.fromhex("011d007251d01e206e285500c48e2100001e")


def seal(b):
    b = bytearray(b)
    b[127] = -sum(b[:127]) & 0xFF
    return bytes(b)


def block0(ext=0, est2=0x21):
    b = bytearray(128)
    b[:8] = HEADER
    b[35], b[126] = est2, ext
    b[54:72] = DTD_720P60
    b[72:90] = b"\0\0\0\xfc\0TEST TV\n     "
    return seal(b)


def cta(blocks, end=None):
    b = bytearray(128)
    b[0], b[1], b[2] = 2, 3, 4 + len(blocks) if end is None else end
    b[4:4 + len(blocks)] = blocks
    return seal(b)


class DecodeTestCase(unittest.TestCase):
    def test_block0(self):
        d = decode(block0())
        self.assertEqual((d["name"], d["preferred"]), ("TEST TV", "1280x720p60.00"))
        self.assertEqual(d["detailed"][0][1], 74_250_000)
        self.assertEqual(d["modes"], {"800x600p60", "640x480p60"})

    def test_vics(self):
        # An audio block first, then video: 720p60 marked native, 720p50, 1080p60, VIC 62.
        d = decode(block0(1) + cta(bytes([0x23, 9, 7, 7, 0x44, 0x84, 19, 16, 62])))
        self.assertLessEqual({"720p60", "720p50", "1080p60", "720p30"}, d["modes"])
        self.assertEqual(d["notes"], [])

    def test_bad_input(self):
        with self.assertRaises(ValueError):
            decode(b"\xff" * 128)
        b = bytearray(block0()); b[60] ^= 1
        with self.assertRaises(ValueError):
            decode(bytes(b))
        good = {"800x600p60", "640x480p60"}
        for ext in (b"", b"\0" * 50, b"\x01" * 128, cta(bytes([0x5F, 4])), cta(b"", end=200),
                    cta(b"", end=0)):
            self.assertEqual(decode(block0(1) + ext)["modes"], good)


class Eeprom:
    """An I2C EEPROM behind DdcOut / DdcIn, at the level of the two lines."""
    def __init__(self, data, present=True):
        from diva.sw.wb import registers
        self.r, self.data, self.present = registers(), data, present
        self.scl = self.sda = self.drive = 1
        self.state, self.bits, self.n, self.ptr, self.rd = "idle", 0, 0, 0, False

    def read(self, addr):
        assert addr == self.r["DdcIn"]
        return self.scl | (self.sda & self.drive) << 1

    def write(self, addr, v):
        assert addr == self.r["DdcOut"]
        scl, sda = v & 1, v >> 1 & 1
        if self.scl and scl and sda != self.sda:          # start or stop
            self.state, self.bits, self.n, self.drive = ("idle" if sda else "addr"), 0, 0, 1
        elif scl and not self.scl:                        # rising: a bit
            if self.state != "idle" and self.n < 8 and self.state != "send":
                self.bits = self.bits << 1 | sda
            elif self.state == "send" and self.n == 8 and sda:
                self.state = "idle"                       # not acknowledged: the end
            self.n += 1
        elif self.scl and not scl:                        # falling: what to drive next
            self.drive = 1
            if self.n == 8 and self.state in ("addr", "reg"):
                ok = self.present and (self.state == "reg" or self.bits >> 1 == 0x50)
                self.drive = 0 if ok else 1
                if not ok:
                    self.state = "idle"
                elif self.state == "addr":
                    self.rd = self.bits & 1
                else:
                    self.ptr = self.bits
            elif self.n == 9:
                self.n = self.bits = 0
                if self.state == "send":
                    self.ptr += 1
                self.state = "send" if self.rd else "reg"
            if self.state == "send" and self.n < 8:
                self.drive = self.data[self.ptr % len(self.data)] >> (7 - self.n) & 1
        self.scl, self.sda = scl, sda


class DDCTestCase(unittest.TestCase):
    def test_read(self):
        edid = block0(1) + cta(bytes([0x41, 4]))
        self.assertEqual(read_edid(DDC(Eeprom(edid))), edid)

    def test_no_display(self):
        with self.assertRaises(OSError):
            read_edid(DDC(Eeprom(block0(), present=False)))


if __name__ == "__main__":
    unittest.main()
