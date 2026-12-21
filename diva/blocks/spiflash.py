"""SPI flash: execute-in-place reads on Wishbone, with bit-bang port for everything else.

XIP reads use Fast Read (0x0B: command, 24-bit address, 8 dummy clocks) on one data line, with
SCK at half the `sync` clock. Chip select stays low after a word: a read of the next word
carries straight on, so an instruction cache line costs one command and 32 clocks a word.
Any other address, `IDLE_RELEASE` idle cycles, or the bit-bang port taking over, ends it.
Words are little-endian (the byte at the lowest address in bits 7:0). Writes are acked and
dropped.

While `bb_en` is set the pins follow `bb_cs`, `bb_clk` and `bb_mosi` (and `bb_miso` follows
the flash), for JEDEC IDs, status registers and programming; XIP reads are then acked with
zero. While `override` is set (the bootloader re-entry) the pins follow `ov_*`.

The pins themselves are `cs`, `clk`, `mosi` and `miso`; `SPIFlashPins` connects them to the
ECP5's configuration flash (USRMCLK for the clock).
"""

from amaranth import *
from amaranth.lib import io, wiring
from amaranth.lib.wiring import In, Out
from amaranth_soc import wishbone

__all__ = ["SPIFlash", "SPIFlashPins"]

FAST_READ = 0x0B


class SPIFlash(wiring.Component):
    IDLE_RELEASE = 64   # cycles a sequential read stays open for

    def __init__(self, *, addr_width=22):
        super().__init__({
            "bus":     In(wishbone.Signature(addr_width=addr_width, data_width=32,
                                             granularity=8)),
            "bb_en":   In(1), "bb_cs": In(1), "bb_clk": In(1), "bb_mosi": In(1),
            "bb_miso": Out(1),
            "override": In(1), "ov_cs": In(1), "ov_clk": In(1), "ov_mosi": In(1),
            "cs":      Out(1), "clk": Out(1), "mosi": Out(1),
            "miso":    In(1),
        })

    def elaborate(self, platform):
        m = Module()
        bus = self.bus
        aw = len(bus.adr)

        x_cs, x_clk, x_mosi = Signal(), Signal(), Signal()
        sr_out = Signal(40)                 # command, address, dummy, MSB first
        sr_in = Signal(32)
        bits = Signal(range(41))
        phase = Signal()                    # 0: SCK low, MOSI set up; 1: SCK high
        next_adr = Signal(aw)
        is_open = Signal()
        idle = Signal(range(self.IDLE_RELEASE + 1))

        # The pins: override, then bit-bang, then XIP.
        with m.If(self.override):
            m.d.comb += [self.cs.eq(self.ov_cs), self.clk.eq(self.ov_clk),
                         self.mosi.eq(self.ov_mosi)]
        with m.Elif(self.bb_en):
            m.d.comb += [self.cs.eq(self.bb_cs), self.clk.eq(self.bb_clk),
                         self.mosi.eq(self.bb_mosi)]
        with m.Else():
            m.d.comb += [self.cs.eq(x_cs), self.clk.eq(x_clk), self.mosi.eq(x_mosi)]
        m.d.comb += self.bb_miso.eq(self.miso)

        busy_pins = self.override | self.bb_en
        req = bus.cyc & bus.stb
        byte_adr = Cat(C(0, 2), bus.adr)    # 24 bits for addr_width 22

        def shift(m, n_done, then):
            """One bit per two cycles; `n_done` bits, then `then`."""
            with m.If(phase == 0):
                m.d.sync += [x_clk.eq(1), phase.eq(1)]
            with m.Else():
                m.d.sync += [x_clk.eq(0), phase.eq(0),
                             sr_in.eq(Cat(self.miso, sr_in[:-1])),  # a full SCK after it changed
                             sr_out.eq(sr_out << 1),
                             x_mosi.eq(sr_out[-2]),
                             bits.eq(bits + 1)]
                with m.If(bits == n_done - 1):
                    m.next = then

        with m.FSM():
            with m.State("IDLE"):
                with m.If(is_open):
                    m.d.sync += idle.eq(idle + 1)
                    with m.If(idle == self.IDLE_RELEASE - 1):
                        m.d.sync += [x_cs.eq(0), is_open.eq(0)]
                with m.If(busy_pins):
                    m.d.sync += [x_cs.eq(0), is_open.eq(0)]
                    with m.If(req):
                        m.d.comb += bus.ack.eq(1)   # dat_r 0
                with m.Elif(req & bus.we):
                    m.d.comb += bus.ack.eq(1)
                with m.Elif(req & is_open & (bus.adr == next_adr)):
                    # Carrying on: chip select stays low, even when this is the cycle the
                    # idle release (above) would have ended the read.
                    m.d.sync += [bits.eq(0), phase.eq(0), idle.eq(0), x_cs.eq(1), is_open.eq(1)]
                    m.next = "DATA"
                with m.Elif(req & is_open):
                    m.d.sync += [x_cs.eq(0), is_open.eq(0), bits.eq(0)]
                    m.next = "DESELECT"
                with m.Elif(req):
                    m.d.sync += bits.eq(0)
                    m.next = "DESELECT"
            with m.State("DESELECT"):   # chip select high for a few cycles (tSHSL)
                m.d.sync += bits.eq(bits + 1)
                with m.If(bits == 3):
                    cmd = Cat(C(0, 8), byte_adr[:24], C(FAST_READ, 8))
                    m.d.sync += [
                        x_cs.eq(1), is_open.eq(1), idle.eq(0),
                        sr_out.eq(cmd), x_mosi.eq(cmd[-1]),
                        bits.eq(0), phase.eq(0),
                    ]
                    m.next = "COMMAND"
            with m.State("COMMAND"):
                shift(m, 40, "DATA-START")
            with m.State("DATA-START"):
                m.d.sync += [bits.eq(0), phase.eq(0)]
                m.next = "DATA"
            with m.State("DATA"):
                shift(m, 32, "ACK")
            with m.State("ACK"):
                m.d.comb += [
                    bus.ack.eq(1),
                    # Bytes in arrival order: the first is the lowest address.
                    bus.dat_r.eq(Cat(sr_in[24:32], sr_in[16:24], sr_in[8:16], sr_in[0:8])),
                ]
                m.d.sync += [next_adr.eq(bus.adr + 1), idle.eq(0)]
                m.next = "IDLE"
        return m


class SPIFlashPins(Elaboratable):
    """`SPIFlash`'s pins onto the ECP5 configuration flash: USRMCLK for SCK, IO0 out, IO1 in,
    IO2/IO3 (WP#/HOLD#) held high."""
    def __init__(self, flash):
        self.flash = flash

    def elaborate(self, platform):
        m = Module()
        f = self.flash
        pads = platform.request("spi_flash_4x", 0, dir={"cs": "o", "dq": "-"})
        m.d.comb += pads.cs.o.eq(f.cs)
        m.submodules.mosi = mosi = io.Buffer("o", pads.dq[0])
        m.submodules.miso = miso = io.Buffer("i", pads.dq[1])
        m.submodules.wp = wp = io.Buffer("o", pads.dq[2])
        m.submodules.hold = hold = io.Buffer("o", pads.dq[3])
        m.d.comb += [mosi.o.eq(f.mosi), f.miso.eq(miso.i), wp.o.eq(1), hold.o.eq(1)]
        m.submodules.usrmclk = Instance("USRMCLK",
            i_USRMCLKI=f.clk, i_USRMCLKTS=C(0, 1), a_keep=1)
        return m
