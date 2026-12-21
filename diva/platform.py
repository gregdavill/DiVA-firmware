"""Boson DiVA r0.3 (ECP5 LFE5U-25F, CABGA285) as an Amaranth platform.

Pins are those of the LiteX platform `gateware/rtl/platform/bosonHDMI_r0d3.py`, with the
naming of the DiVA bootloader's board file (DiVA-bootloader `diva_bootloader.py`).

Clocking (`create_clocks`): one EHXPLLL from the 48 MHz oscillator gives

* `usb_io` 48 MHz and `usb` 12 MHz -- LUNA's full-speed gateware PHY;
* `sync`, the SoC clock (`SYNC_HZ`).

All three come off the same VCO, each held in reset until the PLL locks.
"""

import subprocess
from pathlib import Path

from amaranth import *
from amaranth.build import Resource, Subsignal, Pins, PinsN, DiffPairs, Attrs, Clock
from amaranth.vendor import LatticeECP5Platform
from amaranth_boards.resources import DirectUSBResource, RGBLEDResource

from diva.blocks.lib.ecp5.pll import ECP5PLL

__all__ = ["DiVAR0_3Platform"]

# Lanes of the `hdmi` resource whose P and N are swapped: blue, green, red, clock.
HDMI_INVERT = (True, False, True, True)

# The bootloader's DFU identity: `dfu-util` refuses a file whose suffix names another device.
DFU_VID = 0x16d0
DFU_PID = 0x0fad


class DiVAR0_3Platform(LatticeECP5Platform):
    device      = "LFE5U-25F"
    package     = "MG285"
    speed       = "8"
    default_clk = "clk48"

    SYNC_HZ   = 60e6
    USB_HZ    = 12e6
    USB_IO_HZ = 48e6

    resources = [
        Resource("clk48", 0, Pins("M1", dir="i"), Clock(48e6), Attrs(IO_TYPE="LVCMOS18")),

        # PROGRAMN (V17): pulling it low reloads the FPGA from flash.
        Resource("reconfigure", 0, PinsN("V17", dir="o"),
                 Attrs(IO_TYPE="LVCMOS33", OPENDRAIN="ON")),

        Resource("button", 0, PinsN("F2", dir="i"), Attrs(IO_TYPE="LVCMOS18", PULLMODE="UP")),
        Resource("button", 1, PinsN("J1", dir="i"), Attrs(IO_TYPE="LVCMOS18", PULLMODE="UP")),

        RGBLEDResource(0, r="L16", g="J16", b="J17", invert=True,
                       attrs=Attrs(IO_TYPE="LVCMOS33")),

        DirectUSBResource(0, d_p="G16", d_n="K15", pullup="H16",
                          attrs=Attrs(IO_TYPE="LVCMOS33")),
        # USB switch: sel high routes the connector to the FPGA; oe is active low.
        Resource("usb_sw", 0,
            Subsignal("sel", Pins("F15", dir="o")),
            Subsignal("oe",  PinsN("G15", dir="o")),
            Attrs(IO_TYPE="LVCMOS33"),
        ),

        # HDMI TMDS, pseudo-differential pairs on bank 6 (left: ODDRX2F capable). `d` is
        # channels 0..2 (blue, green, red). The board swaps P and N on blue, red and the clock.
        Resource("hdmi", 0,
            Subsignal("clk", DiffPairs("K17", "L18", dir="o")),
            Subsignal("d",   DiffPairs("F17 G18 J18", "F16 H17 K18", dir="o")),
            Attrs(IO_TYPE="LVCMOS33D", SLEWRATE="FAST"),
        ),
        Resource("hdmi_i2c", 0,
            Subsignal("sda", Pins("M16", dir="io")),
            Subsignal("scl", Pins("M17", dir="io")),
            Attrs(IO_TYPE="LVCMOS33"),
        ),
        Resource("hdmi_cec", 0, Pins("L15", dir="io"), Attrs(IO_TYPE="LVCMOS33")),

        Resource("i2c", 0,
            Subsignal("sda", Pins("N15", dir="io")),
            Subsignal("scl", Pins("N16", dir="io")),
            Attrs(IO_TYPE="LVCMOS33"),
        ),

        Resource("hyperram", 0,
            Subsignal("rst",  PinsN("F4", dir="o")),
            Subsignal("clk",  Pins("G4", dir="o")),
            Subsignal("clk_n", Pins("H4", dir="o")),
            Subsignal("cs",   PinsN("F3", dir="o")),
            Subsignal("dq",   Pins("K4 L4 J3 K3 L1 M3 N4 N3", dir="io")),
            Subsignal("rwds", Pins("H3", dir="io")),
            Attrs(IO_TYPE="LVCMOS18", SLEWRATE="FAST"),
        ),

        Resource("boson", 0,
            Subsignal("data", Pins("D15 C17 C13 B17 A2 A10 A11 C2 "
                                   "D1 A15 B11 C15 C3 A8 C1 B13 "
                                   "B12 B1 D13 B10 B15 A16 A4 A12", dir="i")),
            Subsignal("clk",      Pins("A17", dir="i")),
            Subsignal("vsync",    Pins("A13", dir="i")),
            Subsignal("hsync",    Pins("D16", dir="i")),
            Subsignal("valid",    Pins("C16", dir="i")),
            Subsignal("tx",       Pins("A3", dir="o")),
            Subsignal("rx",       Pins("B9", dir="i")),
            Subsignal("reset",    Pins("B2", dir="o")),
            Subsignal("ext_sync", Pins("B18", dir="o")),
            Attrs(IO_TYPE="LVCMOS18", SLEWRATE="SLOW"),
        ),

        # Config flash: cs and dq on their balls; the clock only through USRMCLK.
        Resource("spi_flash_4x", 0,
            Subsignal("cs", PinsN("U17", dir="o")),
            Subsignal("dq", Pins("U18 T18 R18 N18", dir="io")),
            Attrs(IO_TYPE="LVCMOS33"),
        ),
    ]

    connectors = []

    def create_clocks(self, m):
        """Add the `sync`, `usb` and `usb_io` domains to `m`. Returns the PLL."""
        clk48 = self.request(self.default_clk, dir="i").i

        domains = {name: ClockDomain(name) for name in ("sync", "usb", "usb_io")}
        m.domains += list(domains.values())

        m.submodules.pll = pll = ECP5PLL()
        pll.register_clkin(clk48, 48e6)
        pll.create_clkout(domains["usb_io"], self.USB_IO_HZ, margin=0)
        pll.create_clkout(domains["usb"],    self.USB_HZ,    margin=0)
        pll.create_clkout(domains["sync"],   self.SYNC_HZ,   margin=0)
        for name, freq in (("usb_io", self.USB_IO_HZ), ("usb", self.USB_HZ),
                           ("sync", self.SYNC_HZ)):
            self.add_clock_constraint(domains[name].clk, freq)
            m.d.comb += domains[name].rst.eq(~pll.locked)
        return pll

    def toolchain_prepare(self, fragment, name, **kwargs):
        kwargs.setdefault("ecppack_opts", "--compress --freq 38.8")
        return super().toolchain_prepare(fragment, name, **kwargs)


def make_dfu(bitstream, dfu=None):
    """Copy `bitstream` to a `.dfu` with the bootloader's DFU suffix. Returns its path."""
    bitstream = Path(bitstream)
    dfu = Path(dfu) if dfu is not None else bitstream.with_suffix(".dfu")
    dfu.write_bytes(bitstream.read_bytes())
    subprocess.run(["dfu-suffix", "-v", f"{DFU_VID:04x}", "-p", f"{DFU_PID:04x}", "-a", str(dfu)],
                   check=True, stdout=subprocess.DEVNULL)
    return dfu
