"""Reconfigure the DiVA, into the application or to stay in the bootloader.

The DiVA's PROGRAMN is driven from V17 (open drain): pulling it low reloads the FPGA from
flash, which starts the bootloader. The bootloader (DiVA-bootloader, the tinybx-bootloader
port) stays resident if the flash Write Enable Latch is set, and boots the application if
not. So the flash's controller is asked for a WREN first (spiflash.py), and keeps the flash from
everything else until the FPGA is reconfigured.

The foboot bootloader (v3.1) ignores WEL and only stays for the button, so with it both
requests boot the application.
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out

__all__ = ["Reboot", "RebootTimer"]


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


class Reboot(wiring.Component):
    """`reboot`, `bootloader`: requests, a cycle each. From the first of either, `off_bus` follows
    as RebootTimer has it, then the flash is taken (`flash_take`, with `flash_wren` for the
    bootloader), and once it is (`flash_taken`), `program` (PROGRAMN) is set, for good."""
    reboot:      In(1)
    bootloader:  In(1)
    off_bus:     Out(1)
    flash_take:  Out(1)
    flash_wren:  Out(1)
    flash_taken: In(1)
    program:     Out(1)

    def __init__(self, *, linger, detach):
        self._timer = RebootTimer(linger=linger, detach=detach)
        super().__init__()

    def elaborate(self, platform):
        m = Module()
        m.submodules.timer = timer = self._timer
        with m.If(self.reboot | self.bootloader):
            m.d.sync += timer.leave.eq(1)
        with m.If(self.bootloader & ~self.flash_take):
            m.d.sync += self.flash_wren.eq(1)
        with m.If(timer.fire):
            m.d.sync += self.flash_take.eq(1)
        with m.If(self.flash_take & self.flash_taken):
            m.d.sync += self.program.eq(1)
        m.d.comb += self.off_bus.eq(timer.off_bus)
        return m
