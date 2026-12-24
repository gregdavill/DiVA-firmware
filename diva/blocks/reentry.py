"""Reconfigure the DiVA, into the application or to stay in the bootloader.

The DiVA's PROGRAMN is driven from V17 (open drain): pulling it low reloads the FPGA from
flash, which starts the bootloader. The bootloader (DiVA-bootloader, the tinybx-bootloader
port) stays resident if the flash Write Enable Latch is set, and boots the application if
not. So:

* `reboot`: pull PROGRAMN; the bootloader boots the application again.
* `bootloader`: clock WREN (0x06) to the flash to set WEL, then pull PROGRAMN.

The flash clock pin is the configuration clock, reached only through USRMCLK.

The foboot bootloader (v3.1) ignores WEL and only stays for the button, so with it both
requests boot the application.
"""

from amaranth import *
from amaranth.lib import io

__all__ = ["BootloaderReentry", "RebootTimer"]

_WREN = 0x06


class RebootTimer(Elaboratable):
    """The steps of leaving the USB for a reboot. From `leave` going high (it stays high):
    `linger` cycles still on the bus, for the host to be answered (a request cut off in the
    middle can hang its USB stack), then `off_bus`; `detach` cycles later `fire`, for a cycle."""

    def __init__(self, *, linger, detach):
        self.leave   = Signal()
        self.off_bus = Signal()
        self.fire    = Signal()
        self._linger, self._detach = linger, detach

    def elaborate(self, platform):
        m = Module()
        end = self._linger + self._detach
        count = Signal(range(end + 1))
        with m.If(self.leave & (count != end)):
            m.d.sync += count.eq(count + 1)
        m.d.sync += self.off_bus.eq(count >= self._linger)
        m.d.comb += self.fire.eq(count == end - 1)
        return m


class BootloaderReentry(Elaboratable):
    """`bootloader` / `reboot`: a one-cycle pulse starts the sequence. Once PROGRAMN is
    pulled the FPGA reconfigures, so the sequence never ends."""

    def __init__(self, *, half_cycles=8, own_pins=True):
        """With ``own_pins=False`` the flash pins are left to another block (`SPIFlash`),
        which takes `cs`, `clk` and `mosi` while `active`."""
        self._own_pins = own_pins
        self.active     = Signal()
        self.bootloader = Signal()
        self.reboot     = Signal()
        # The pin values, also for simulation.
        self.cs      = Signal()
        self.clk     = Signal()
        self.mosi    = Signal()
        self.program = Signal()
        self._half   = half_cycles

    def elaborate(self, platform):
        m = Module()

        cs, clk, program = self.cs, self.clk, self.program
        bit = Signal(range(8))
        half = Signal(range(self._half))
        half_done = half == self._half - 1
        m.d.comb += self.mosi.eq(C(_WREN, 8).bit_select(bit, 1))

        with m.If(~half_done):
            m.d.sync += half.eq(half + 1)
        with m.Else():
            m.d.sync += half.eq(0)

        with m.FSM() as fsm:
            m.d.comb += self.active.eq(~fsm.ongoing("IDLE"))
            with m.State("IDLE"):
                with m.If(self.bootloader):
                    m.d.sync += [half.eq(0), bit.eq(7)]
                    m.next = "BIT_LOW"
                with m.Elif(self.reboot):
                    m.next = "PROGRAM"

            # SPI mode 0: the flash samples DI on the rising edge.
            with m.State("BIT_LOW"):
                m.d.comb += cs.eq(1)
                with m.If(half_done):
                    m.next = "BIT_HIGH"
            with m.State("BIT_HIGH"):
                m.d.comb += [cs.eq(1), clk.eq(1)]
                with m.If(half_done):
                    with m.If(bit == 0):
                        m.next = "CS_RELEASE"
                    with m.Else():
                        m.d.sync += bit.eq(bit - 1)
                        m.next = "BIT_LOW"
            with m.State("CS_RELEASE"):
                with m.If(half_done):
                    m.next = "PROGRAM"

            with m.State("PROGRAM"):
                m.d.comb += program.eq(1)

        if platform is not None:
            reconfigure = platform.request("reconfigure", 0)
            m.d.comb += reconfigure.o.eq(program)

            if self._own_pins:
                flash = platform.request("spi_flash_4x", 0, dir={"cs": "o", "dq": "o"})
                # IO2/IO3 are WP#/HOLD# outside quad mode: hold them high.
                m.d.comb += [
                    flash.cs.o.eq(cs),
                    flash.dq.o.eq(Cat(self.mosi, C(0, 1), C(1, 1), C(1, 1))),
                ]
                m.submodules.usrmclk = Instance("USRMCLK",
                    i_USRMCLKI=clk, i_USRMCLKTS=C(0, 1),
                    a_keep=1)
        return m
