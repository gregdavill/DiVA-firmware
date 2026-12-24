import struct

import pytest

from diva.sw.boson import Boson, frame, unframe, crc16, START, END, ESC
from diva.sw.wb import registers


def test_round_trip_with_escapes():
    raw = frame(0x8E, 0x000600AE, bytes([0x9E, 1, 2, 0x8E]))
    assert raw[0] == START and raw[-1] == END
    assert sum(b in (START, END) for b in raw[1:-1]) == 0
    seq, fn, status, data = unframe(raw)
    assert (seq, fn, status, data) == (0x8E, 0x000600AE, 0xFFFFFFFF, bytes([0x9E, 1, 2, 0x8E]))


def test_crc_ccitt_1d0f():
    # CRC-16/AUG-CCITT ("123456789" → 0xE5CC): polynomial 0x1021 from 0x1D0F.
    assert crc16(b"123456789") == 0xE5CC


class Camera:
    """The UART registers, with a firmware that lends them after a few looks, and a camera that
    answers its serial number."""
    def __init__(self, answers=True):
        self.r, self.answers = registers(), answers
        self.lent, self.looks, self.sent, self.reply = 0, 0, bytearray(), bytearray()

    def write(self, addr, v):
        if addr == self.r["FwUart"]:
            self.lent = v
        else:
            assert addr == self.r["BosonTx"] and self.lent == 3
            self.sent.append(v)
            if v == END and self.answers:
                seq, fn, _, _ = unframe(bytes(self.sent))
                body = struct.pack(">BIIII", 0, seq, fn, 0, 28220)
                body += struct.pack(">H", crc16(body))
                self.reply += b"text\n" + bytes([START]) + body + bytes([END])

    def read(self, addr):
        if addr == self.r["FwUart"]:
            self.looks += 1
            if self.lent and self.looks > 3:
                self.lent = 3
            return self.lent
        assert addr == self.r["BosonRx"] and self.lent == 3
        return 0x100 | self.reply.pop(0) if self.reply else 0


def test_borrows_the_uart_for_a_command():
    camera = Camera()
    assert struct.unpack(">I", Boson(camera).set("BOSON_GETCAMERASN")) == (28220,)
    assert camera.lent == 0


def test_returns_the_uart_when_there_is_no_answer():
    camera = Camera(answers=False)
    with pytest.raises(TimeoutError):
        Boson(camera).command(0x00050002, timeout=0.05)
    assert camera.lent == 0
