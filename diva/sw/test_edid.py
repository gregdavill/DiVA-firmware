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
    """An I2C EEPROM on the bus of DdcTx / DdcRx, a transfer at a time."""
    def __init__(self, data, present=True, stuck=False):
        from diva.sw.wb import registers
        self.r, self.data, self.present, self.stuck = registers(), data, present, stuck
        self.state, self.ptr, self.rx, self.busy, self.held = "idle", 0, 0, 0, False

    def read(self, addr):
        assert addr == self.r["DdcRx"]
        if self.busy:
            self.busy -= 1
            return 1 << 9 | 0xEE
        return self.rx | self.held << 11 | (not self.held) << 12 | 1 << 13

    def write(self, addr, v):
        assert addr == self.r["DdcTx"] and not self.busy
        self.busy, self.rx = 2, 0
        if self.stuck:
            self.rx, self.held = 1 << 10, False
            return
        byte, start, ack, stop = v & 0xFF, v >> 8 & 1, v >> 10 & 1, v >> 11 & 1
        if start:
            self.state = "addr"
        if v >> 9 & 1:
            if self.state == "addr":
                ack = self.present and byte >> 1 == 0x50
                self.state = ("send" if byte & 1 else "reg") if ack else "idle"
            elif self.state == "reg":
                self.ptr, ack = byte, 1
            else:
                assert self.state == "send" and byte == 0xFF
                byte = self.data[self.ptr % len(self.data)]
                self.ptr += 1
                self.state = "send" if ack else "idle"
            self.rx = byte | ack << 8
        if stop:
            assert self.state != "send"     # it would still hold the line
            self.state = "idle"
        self.held = not stop


class DDCTestCase(unittest.TestCase):
    def test_read(self):
        edid = block0(1) + cta(bytes([0x41, 4]))
        self.assertEqual(read_edid(DDC(Eeprom(edid))), edid)

    def test_no_display(self):
        with self.assertRaises(OSError):
            read_edid(DDC(bus := Eeprom(block0(), present=False)))
        self.assertFalse(bus.held)

    def test_clock_held_low(self):
        with self.assertRaisesRegex(OSError, "held low"):
            read_edid(DDC(Eeprom(block0(), stuck=True)))


if __name__ == "__main__":
    unittest.main()
