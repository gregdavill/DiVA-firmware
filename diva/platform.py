"""Boson DiVA r0.3 (ECP5 LFE5U-25F, CABGA285) as an Amaranth platform.

Pins are those of the LiteX platform `gateware/rtl/platform/bosonHDMI_r0d3.py`, with the
naming of the DiVA bootloader's board file (DiVA-bootloader `diva_bootloader.py`).

Clocking (`create_clocks`):

* `usb_io` 48 MHz (the oscillator) and `usb` 12 MHz (divided from it) -- LUNA's full-speed
  gateware PHY;

and one EHXPLLL, from the oscillator, with a 720 MHz VCO:

* `sync`, the SoC clock (`SYNC_HZ`);
* 360 MHz, for the reference of the second (video) PLL (blocks/display/refdiv.py);
* the HyperRAM's 144 MHz DDR clocks, one of them phase-stepped at run time.

Each domain is held in reset until the PLL locks.
"""
from types import SimpleNamespace

import subprocess
from pathlib import Path

from amaranth import *
from amaranth.lib.cdc import FFSynchronizer, ResetSynchronizer
from amaranth.build import Resource, Subsignal, Pins, PinsN, DiffPairs, Attrs, Clock
from amaranth.vendor import LatticeECP5Platform
from amaranth_boards.resources import DirectUSBResource, RGBLEDResource


__all__ = ["DiVAR0_2Platform", "DiVAR0_3Platform"]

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

    VCO_HZ    = 720e6
    SYNC_HZ   = VCO_HZ / 12     # 60 MHz
    USB_IO_HZ = 48e6            # the oscillator
    USB_HZ    = USB_IO_HZ / 4   # 12 MHz
    REF_HZ    = VCO_HZ / 2      # 360 MHz, which the video PLL's reference is divided from
    # The HyperRAM calibration preset into the boot program
    HR_CAL_SETTING = 1
    HR_CAL_PHASE   = 73
    HR2X_HZ   = VCO_HZ / 5      # 144 MHz, the HyperRAM's DDR clock (CK)
    HR_HZ     = HR2X_HZ / 2     # 72 MHz, the HyperRAM controller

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

        # A ball that nothing uses, in the HDMI's bank: the video PLL's reference goes out and
        # back in there (blocks/display/refdiv.py).
        Resource("ref_loop", 0, Pins("D17", dir="io"),
                 Attrs(IO_TYPE="LVCMOS33", SLEWRATE="FAST", DRIVE="4", PULLMODE="NONE")),

        # Config flash: cs and dq on their balls; the clock only through USRMCLK.
        Resource("spi_flash_4x", 0,
            Subsignal("cs", PinsN("U17", dir="o")),
            Subsignal("dq", Pins("U18 T18 R18 N18", dir="io")),
            Attrs(IO_TYPE="LVCMOS33"),
        ),
    ]

    connectors = []

    def create_clocks(self, m):
        """Add the `usb_io`, `usb` and `sync` domains to `m`, and return the PLL's fast clocks (a
        `SimpleNamespace`: the HyperRAM's `hr2x` and `hr2x_90`, the video reference's `ref`, the
        PLL's `lock`, and `phase`, its dynamic phase inputs, which step `hr2x_90`).

        `usb_io` is the 48 MHz oscillator itself and `usb` is it divided by four in the fabric:
        LUNA's full-speed PHY wants the two phase-related.

        One EHXPLLL, beside the HyperRAM (an ECP5 PLL reaches the edge clocks of its own side
        only), fed back from CLKOP (144 MHz: CLKI_DIV 1, CLKFB_DIV 3, the phase detector at
        48 MHz), with its VCO at 720 MHz: it divides down to 144 MHz for the HyperRAM, 60 MHz
        and 360 MHz, for the video PLL's reference.
        """
        clk48 = self.request(self.default_clk, dir="i").i

        locked = Signal()
        # The PLL's LOCK, seen from the oscillator (a domain with no reset): `lock_once` is set
        # the first time it is up and stays, so the domains come out of reset once and a
        # later dip of LOCK (dynamic phase steps can make one) does not reset them under
        # their users; `lock_losses` counts the dips seen.
        m.domains.osc = osc = ClockDomain("osc", reset_less=True)
        m.d.comb += osc.clk.eq(clk48)
        lock_s, lock_prev, lock_once = Signal(), Signal(), Signal()
        lock_losses = Signal(8)
        m.submodules.lock_sync = FFSynchronizer(locked, lock_s, o_domain="osc")
        m.d.osc += lock_prev.eq(lock_s)
        with m.If(lock_s):
            m.d.osc += lock_once.eq(1)
        with m.If(lock_prev & ~lock_s & (lock_losses != 255)):
            m.d.osc += lock_losses.eq(lock_losses + 1)

        m.domains.usb_io = usb_io = ClockDomain("usb_io")
        m.domains.usb = usb = ClockDomain("usb")
        usb_div = Signal(2)
        m.d.usb_io += usb_div.eq(usb_div + 1)
        m.d.comb += [
            usb_io.clk.eq(clk48),
            usb.clk.eq(usb_div[1]),
        ]
        m.submodules.usb_io_reset = ResetSynchronizer(~lock_once, domain="usb_io")
        m.submodules.usb_reset = ResetSynchronizer(~lock_once, domain="usb")
        self.add_clock_constraint(usb.clk, self.USB_HZ)

        clocks = SimpleNamespace(
            hr2x=Signal(name="hr2x"), hr2x_90=Signal(name="hr2x_90"), lock=lock_once,
            lock_losses=lock_losses,
            ref=Signal(name="ref_fast"),
            phase=SimpleNamespace(sel=Signal(2), dir=Signal(), step=Signal(), load=Signal()))
        outputs = (                         # (EHXPLLL output, divider from the VCO, clock)
            ("OP",  5,  clocks.hr2x),       # 144 MHz, also the feedback
            ("OS",  5,  clocks.hr2x_90),    # 144 MHz, stepped at run time (PHASESEL 0)
            ("OS2", 12, None),              # 60 MHz, `sync`
            ("OS3", 2,  clocks.ref),        # 360 MHz
        )
        domains = {"OS2": "sync"}
        params = dict(
            a_FREQUENCY_PIN_CLKI="48.0",
            a_ICP_CURRENT="6",
            a_LPF_RESISTOR="16",
            a_MFG_ENABLE_FILTEROPAMP="1",
            a_MFG_GMCREF_SEL="2",
            p_FEEDBK_PATH="INT_OP",
            p_CLKI_DIV=1,
            p_CLKFB_DIV=3,
            p_DPHASE_SOURCE="ENABLED",
            i_CLKI=clk48,
            i_RST=C(0),
            i_PHASESEL0=clocks.phase.sel[0],
            i_PHASESEL1=clocks.phase.sel[1],
            i_PHASEDIR=clocks.phase.dir,
            i_PHASESTEP=clocks.phase.step,
            i_PHASELOADREG=clocks.phase.load,
            o_LOCK=locked,
        )
        for out, div, clk in outputs:
            if clk is None:
                m.domains += (cd := ClockDomain(domains[out]))
                m.submodules[f"{domains[out]}_reset"] = ResetSynchronizer(~lock_once,
                                                                         domain=domains[out])
                clk = cd.clk
            params[f"a_FREQUENCY_PIN_CLK{out}"] = f"{self.VCO_HZ / div / 1e6:.6f}"
            params[f"p_CLK{out}_ENABLE"] = "ENABLED"
            params[f"p_CLK{out}_DIV"] = div
            params[f"p_CLK{out}_CPHASE"] = div - 1
            params[f"p_CLK{out}_FPHASE"] = 0
            params[f"o_CLK{out}"] = clk
            self.add_clock_constraint(clk, self.VCO_HZ / div)
        m.submodules.pll = Instance("EHXPLLL", **params)
        return clocks

    def toolchain_prepare(self, fragment, name, **kwargs):
        kwargs.setdefault("ecppack_opts", "--compress --freq 38.8")
        return super().toolchain_prepare(fragment, name, **kwargs)


class DiVAR0_2Platform(DiVAR0_3Platform):
    """Avoid loading an r0.3 image on the r0.2. r0.3 drives G15 (the USB switch), which 
    is USB D+ on r0.2. DVI TMDS pinout is also different"""
    _boson = [r for r in DiVAR0_3Platform.resources if r.name == "boson"][0]
    resources = [r for r in DiVAR0_3Platform.resources
                 if r.name not in ("button", "usb", "usb_sw", "hdmi", "hdmi_cec", "boson")] + [
        Resource("button", 0, PinsN("F2", dir="i"), Attrs(IO_TYPE="LVCMOS33", PULLMODE="UP")),
        Resource("button", 1, PinsN("J1", dir="i"), Attrs(IO_TYPE="LVCMOS33", PULLMODE="UP")),
        DirectUSBResource(0, d_p="G15", d_n="K15", pullup="G16",
                          attrs=Attrs(IO_TYPE="LVCMOS33")),
        Resource("hdmi", 0,
            Subsignal("clk", DiffPairs("F17", "F16", dir="o")),
            Subsignal("d",   DiffPairs("J18 G18 K17", "K18 H17 L18", dir="o")),
            Attrs(IO_TYPE="LVCMOS33D", SLEWRATE="FAST"),
        ),
        Resource("boson", 0,        # data 9 and 11 swapped against r0.3
            Subsignal("data", Pins("D15 C17 C13 B17 A2 A10 A11 C2 "
                                   "D1 C15 B11 A15 C3 A8 C1 B13 "
                                   "B12 B1 D13 B10 B15 A16 A4 A12", dir="i")),
            *_boson.ios[1:], _boson.attrs,
        ),
    ]


APP_OFFSET = 0x80000   # the application, from the start of the image (flash 0xC0000)


def make_dfu(bitstream, dfu=None, *, app=None):
    """Copy `bitstream` to a `.dfu` with the bootloader's DFU suffix, and, given `app` (a raw
    binary), the application after it at `APP_OFFSET`. Returns its path."""
    bitstream = Path(bitstream)
    dfu = Path(dfu) if dfu is not None else bitstream.with_suffix(".dfu")
    image = bitstream.read_bytes()
    if app is not None:
        if len(image) > APP_OFFSET:
            raise ValueError(f"the bitstream ({len(image)} bytes) overlaps the application")
        image = image.ljust(APP_OFFSET, b"\xff") + Path(app).read_bytes()
    dfu.write_bytes(image)
    subprocess.run(["dfu-suffix", "-v", f"{DFU_VID:04x}", "-p", f"{DFU_PID:04x}", "-a", str(dfu)],
                   check=True, stdout=subprocess.DEVNULL)
    return dfu
