from diva.sw.boson import frame, unframe, crc16, START, END, ESC


def test_round_trip_with_escapes():
    raw = frame(0x8E, 0x000600AE, bytes([0x9E, 1, 2, 0x8E]))
    assert raw[0] == START and raw[-1] == END
    assert sum(b in (START, END) for b in raw[1:-1]) == 0
    seq, fn, status, data = unframe(raw)
    assert (seq, fn, status, data) == (0x8E, 0x000600AE, 0xFFFFFFFF, bytes([0x9E, 1, 2, 0x8E]))


def test_crc_ccitt_1d0f():
    # CRC-16/AUG-CCITT ("123456789" → 0xE5CC): polynomial 0x1021 from 0x1D0F.
    assert crc16(b"123456789") == 0xE5CC
