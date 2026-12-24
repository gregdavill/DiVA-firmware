"""SPI flash: execute-in-place reads on Wishbone, with bit-bang port for everything else.

XIP reads use Fast Read (0x0B: command, 24-bit address, 8 dummy clocks) on one data line or,
while `quad` is set, Fast Read Quad I/O (0xEB: the command on one line; the address, 8 mode bits,
4 dummy clocks and the data on four), with SCK at half the `sync` clock. The flash's Quad Enable
bit must be set for `quad`. The mode bits are 0: the flash's "continuous read", which takes the
next read without a command, would leave it deaf to the FPGA's configuration after a reboot.

Chip select stays low after a word: a read of the next word carries straight on, so an
instruction cache line costs one command, and 32 clocks a word (8 with `quad`).
Any other address, `IDLE_RELEASE` idle cycles, or the bit-bang port taking over, ends it.
Words are little-endian (the byte at the lowest address in bits 7:0). Writes are acked and
dropped.

While `bb_en` is set the pins follow `bb_cs`, `bb_clk` and `bb_mosi` (and `bb_miso` follows
the flash), for JEDEC IDs, status registers and programming; XIP reads are then acked with
zero. While `override` is set (the bootloader re-entry) the pins follow `ov_*`.

The pins themselves are `cs`, `clk` and `dq_o`, `dq_oe`, `dq_i` (IO0 is MOSI, IO1 MISO; IO2 and
IO3, WP# and HOLD#, are held high but in quad reads); `SPIFlashPins` connects them to the ECP5's
configuration flash (USRMCLK for the clock).
"""

from amaranth import *
from amaranth.lib import io, wiring
from amaranth.lib.wiring import In, Out
from amaranth_soc import wishbone

__all__ = ["SPIFlash", "SPIFlashPins"]

FAST_READ = 0x0B
FAST_READ_QUAD_IO = 0xEB

SINGLE_OE = 0b1101      # which of IO3..IO0 are driven, outside quad reads


class SPIFlash(wiring.Component):
    IDLE_RELEASE = 64   # cycles a sequential read stays open for

    def __init__(self, *, addr_width=22):
        super().__init__({
            "bus":     In(wishbone.Signature(addr_width=addr_width, data_width=32,
                                             granularity=8)),
            "quad":    In(1),
            "bb_en":   In(1), "bb_cs": In(1), "bb_clk": In(1), "bb_mosi": In(1),
            "bb_miso": Out(1),
            "override": In(1), "ov_cs": In(1), "ov_clk": In(1), "ov_mosi": In(1),
            "cs":      Out(1), "clk": Out(1),
            "dq_o":    Out(4), "dq_oe": Out(4), "dq_i": In(4),
        })

    def elaborate(self, platform):
        m = Module()
        bus = self.bus
        aw = len(bus.adr)

        x_cs, x_clk = Signal(), Signal()
        x_oe = Signal(4, init=SINGLE_OE)
        quad = Signal()                     # the read in progress is a quad one
        wide = Signal()                     # sr_out goes out on four lines
        sr_out = Signal(40)                 # command, address, dummy (or mode), MSB first
        sr_in = Signal(32)
        bits = Signal(range(41))
        phase = Signal()                    # 0: SCK low, MOSI set up; 1: SCK high
        next_adr = Signal(aw)
        is_open = Signal()
        idle = Signal(range(self.IDLE_RELEASE + 1))

        # The pins: override, then bit-bang, then XIP.
        def single(mosi):
            return Cat(mosi, C(0, 1), C(0b11, 2))

        m.d.comb += self.dq_oe.eq(x_oe)     # (single once a quad read has ended)
        with m.If(self.override):
            m.d.comb += [self.cs.eq(self.ov_cs), self.clk.eq(self.ov_clk),
                         self.dq_o.eq(single(self.ov_mosi))]
        with m.Elif(self.bb_en):
            m.d.comb += [self.cs.eq(self.bb_cs), self.clk.eq(self.bb_clk),
                         self.dq_o.eq(single(self.bb_mosi))]
        with m.Else():
            m.d.comb += [self.cs.eq(x_cs), self.clk.eq(x_clk),
                         self.dq_o.eq(Mux(wide, sr_out[-4:], single(sr_out[-1])))]
        m.d.comb += self.bb_miso.eq(self.dq_i[1])

        busy_pins = self.override | self.bb_en
        req = bus.cyc & bus.stb
        byte_adr = Cat(C(0, 2), bus.adr)    # 24 bits for addr_width 22

        def shift(m, clocks, then):
            """An SCK clock per two cycles; `clocks` of them, then `then`."""
            with m.If(phase == 0):
                m.d.sync += [x_clk.eq(1), phase.eq(1)]
            with m.Else():
                m.d.sync += [x_clk.eq(0), phase.eq(0),
                             # a full SCK after it changed
                             sr_in.eq(Mux(quad, Cat(self.dq_i, sr_in), Cat(self.dq_i[1], sr_in))),
                             sr_out.eq(Mux(wide, sr_out << 4, sr_out << 1)),
                             bits.eq(bits + 1)]
                with m.If(bits == clocks - 1):
                    m.d.sync += bits.eq(0)
                    m.next = then

        with m.FSM():
            with m.State("IDLE"):
                with m.If(~is_open):        # (a cycle after chip select: the flash has let go)
                    m.d.sync += [x_oe.eq(SINGLE_OE), wide.eq(0)]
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
                m.d.sync += [bits.eq(bits + 1), x_oe.eq(SINGLE_OE), wide.eq(0)]
                with m.If(bits == 3):
                    m.d.sync += [
                        x_cs.eq(1), is_open.eq(1), idle.eq(0), quad.eq(self.quad),
                        sr_out.eq(Cat(C(0, 8), byte_adr[:24],
                                      Mux(self.quad, C(FAST_READ_QUAD_IO, 8), C(FAST_READ, 8)))),
                        bits.eq(0), phase.eq(0),
                    ]
                    m.next = "COMMAND"
            with m.State("COMMAND"):
                with m.If(quad):
                    shift(m, 8, "QUAD-ADDRESS")
                    with m.If(phase & (bits == 7)):
                        m.d.sync += [wide.eq(1), x_oe.eq(0b1111)]
                with m.Else():
                    shift(m, 40, "DATA-START")
            with m.State("QUAD-ADDRESS"):   # and the mode bits
                shift(m, 8, "QUAD-DUMMY")
                with m.If(phase & (bits == 7)):
                    m.d.sync += x_oe.eq(0)
            with m.State("QUAD-DUMMY"):
                shift(m, 4, "DATA-START")
            with m.State("DATA-START"):
                m.d.sync += [bits.eq(0), phase.eq(0)]
                m.next = "DATA"
            with m.State("DATA"):
                with m.If(quad):
                    shift(m, 8, "ACK")
                with m.Else():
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
    """`SPIFlash`'s pins onto the ECP5 configuration flash: USRMCLK for SCK."""
    def __init__(self, flash):
        self.flash = flash

    def elaborate(self, platform):
        m = Module()
        f = self.flash
        pads = platform.request("spi_flash_4x", 0, dir={"cs": "o", "dq": "-"})
        m.d.comb += pads.cs.o.eq(f.cs)
        for n in range(4):
            m.submodules[f"dq{n}"] = dq = io.Buffer("io", pads.dq[n])
            m.d.comb += [dq.o.eq(f.dq_o[n]), dq.oe.eq(f.dq_oe[n]), f.dq_i[n].eq(dq.i)]
        m.submodules.usrmclk = Instance("USRMCLK",
            i_USRMCLKI=f.clk, i_USRMCLKTS=C(0, 1), a_keep=1)
        return m
