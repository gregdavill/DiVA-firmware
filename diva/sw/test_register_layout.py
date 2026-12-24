"""The host tools pack and unpack these registers by hand: their fields must be where the tools
put them (SystemRDL packs fields without explicit positions contiguously)."""

from diva.soc.memory_map import memory_map

EXPECTED = {
    "FwCtrl": {"host": (0, 0), "buttons": (7, 4)},
    "FwCmd": {"value": (7, 0), "item": (15, 8), "failed": (16, 16), "op": (31, 24)},
    "SpiTx": {"data": (7, 0), "start": (8, 8), "stop": (9, 9)},
    "SpiRx": {"data": (7, 0), "busy": (8, 8)},
    "DdcTx": {"data": (7, 0), "start": (8, 8), "xfer": (9, 9), "ack": (10, 10), "stop": (11, 11),
              "clear": (12, 12)},
    "DdcRx": {"data": (7, 0), "ack": (8, 8), "busy": (9, 9), "timeout": (10, 10),
              "held": (11, 11), "scl": (12, 12), "sda": (13, 13)},
    "OverlayCtrl": {"enable": (0, 0), "buffer": (1, 1)},
    "OverlaySize": {"width": (10, 0), "height": (26, 16)},
    "OverlayPos": {"x0": (11, 0), "y0": (27, 16)},
    "OverlayStatus": {"frames": (15, 0), "late": (31, 16)},
    "VideoCtrl": {"enable": (0, 0), "source": (1, 1), "pattern_mode": (3, 2), "smooth": (5, 5),
                  "bars": (6, 6)},
    "VideoSize": {"width": (10, 0), "height": (26, 16)},
    "VideoWindow": {"x0": (11, 0), "y0": (27, 16)},
    "ToneRange": {"lo": (15, 0), "gain": (31, 16)},
    "ToneLut": {"value": (7, 0), "addr": (25, 16)},
    "VideoPalette": {"rgb": (23, 0), "addr": (31, 24)},
    "HistCtrl": {"lo": (15, 0), "shift": (19, 16)},
    "UsbCtrl": {"boson": (0, 0)},
    "UsbStatus": {"has_switch": (0, 0), "boson": (1, 1)},
    "BosonRx": {"data": (7, 0), "valid": (8, 8)},
    **{name: dict(zip(fields, ((15, 0), (31, 16)))) for name, fields in (
        ("VideoIngest", ("good", "bad")), ("VideoWrite", ("written", "dropped")),
        ("VideoRead", ("frames", "abandoned")), ("VideoShow", ("shown", "late")),
        ("BosonStatus", ("frames", "overflow")), ("BosonErrors", ("short", "long")),
        ("HistFrames", ("frames", "missed")), ("HistRange", ("min", "max")))},
}


def test_layouts():
    regs = {r.name: {f.name: (f.lsb + f.width - 1, f.lsb) for f in r.fields.values()}
            for r in memory_map().registers.values()}
    for name, fields in EXPECTED.items():
        assert regs[name] == fields, name


def test_fixed_addresses():
    """The tools find these on a board whatever its gateware, to identify and update it."""
    regs = memory_map().registers
    assert (regs["SysId"].address, regs["SysReboot"].address) == (0xF000_0000, 0xF000_0018)


def test_names():
    """A register's name in the whole map is its peripheral's with its own."""
    mm = memory_map()
    assert mm.registers["HrTestBase"] is mm.peripherals["hr_test"].registers["Base"]
    assert (mm.registers["DdcTx"].address - mm.registers["I2cTx"].address
            == mm.peripherals["ddc"].base - mm.peripherals["i2c"].base)


def test_memory_map():
    """The constants the gateware, the tools and the firmware take from the RDL."""
    c = memory_map().constants
    assert (c["BOOTRAM_BASE"], c["BOOTRAM_SIZE"]) == (0, 8 << 10)
    assert (c["HYPERRAM_BASE"], c["HYPERRAM_SIZE"]) == (0x1000_0000, 8 << 20)
    assert (c["FLASH_BASE"], c["FLASH_SIZE"]) == (0x2000_0000, 16 << 20)
    assert (c["CSR_BASE"], c["DEBUG_BASE"], c["DEBUG_SIZE"]) == (0xF000_0000, 0xF00F_0000, 256)
    assert c["SYS_ID_VALUE_RESET"] == 0xD1FA0001
    assert (c["SYS_REBOOT_KEY_REBOOT"], c["SYS_REBOOT_KEY_BOOTLOADER"]) == (0xAC, 0xB0)
