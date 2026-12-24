"""SPI flash: execute-in-place reads on Wishbone, with bit-bang port for everything else.

XIP reads use Fast Read (0x0B: command, 24-bit address, 8 dummy clocks) on one data line, with SCK
at half the `sync` clock or, while `quad` is set, Fast Read Quad I/O (0xEB: the command on one
line; the address, 8 mode bits, 4 dummy clocks and the data on four), with SCK at the whole `sync`
clock. The flash's Quad Enable bit must be set for `quad`. The mode bits are 0: the flash's
"continuous read", which takes the next read without a command, would leave it deaf to the FPGA's
configuration after a reboot.

Chip select stays low after a word, and the words after it are read ahead, up to two: an
instruction cache line costs one command, and 32 clocks a word (8 with `quad`). A read of any
other address, `IDLE_RELEASE` idle cycles, or the bit-bang port taking over, ends it.
Words are little-endian (the byte at the lowest address in bits 7:0). Writes are acked and
dropped.

While `bb_en` is set the pins follow `bb_cs`, `bb_clk` and `bb_mosi` (and `bb_miso` follows
the flash), for JEDEC IDs, status registers and programming; XIP reads are then acked with
zero. While `override` is set (the bootloader re-entry) the pins follow `ov_*`.

The pins themselves are `cs`, SCK and `dq_o`, `dq_oe`, `dq_i` (IO0 is MOSI, IO1 MISO; IO2 and
IO3, WP# and HOLD#, are held high but in quad reads). SCK is high in the second half of a cycle
with `pulse`, and while `clk` is. `SPIFlashPins` connects them to the ECP5's configuration flash.
"""

from amaranth import *
from amaranth.lib import io, wiring
from amaranth.lib.wiring import In, Out
from amaranth_soc import wishbone

__all__ = ["SPIFlash", "SPIFlashPins", "PulsedClock"]

FAST_READ = 0x0B
FAST_READ_QUAD_IO = 0xEB

SINGLE_OE = 0b1101      # which of IO3..IO0 are driven, outside quad reads


class SPIFlash(wiring.Component):
    IDLE_RELEASE = 64   # cycles a sequential read stays open for
    LATENCY = 2         # cycles from a `pulse` to the data it is for, in `dq_i`

    def __init__(self, *, addr_width=22):
        super().__init__({
            "bus":     In(wishbone.Signature(addr_width=addr_width, data_width=32,
                                             granularity=8)),
            "quad":    In(1),
            "bb_en":   In(1), "bb_cs": In(1), "bb_clk": In(1), "bb_mosi": In(1),
            "bb_miso": Out(1),
            "override": In(1), "ov_cs": In(1), "ov_clk": In(1), "ov_mosi": In(1),
            "cs":      Out(1), "clk": Out(1), "pulse": Out(1),
            "dq_o":    Out(4), "dq_oe": Out(4), "dq_i": In(4),
        })

    def elaborate(self, platform):
        m = Module()
        bus = self.bus
        aw = len(bus.adr)

        x_cs = Signal()
        x_oe = Signal(4, init=SINGLE_OE)
        quad = Signal()                     # the read in progress is a quad one
        wide = Signal()                     # sr_out goes out on four lines
        sr_out = Signal(40)                 # command, address, dummy (or mode), MSB first
        count = Signal(range(40))           # clocks, in this state or this word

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
            m.d.comb += [self.cs.eq(x_cs),
                         self.dq_o.eq(Mux(wide, sr_out[-4:], single(sr_out[-1])))]
        m.d.comb += self.bb_miso.eq(self.dq_i[1])

        busy_pins = self.override | self.bb_en
        req = bus.cyc & bus.stb
        byte_adr = Cat(C(0, 2), bus.adr)    # 24 bits for addr_width 22

        # SCK's clocks: one a cycle, or every second cycle on one line.
        clocking, slow, pulse = Signal(), Signal(), Signal()
        m.d.comb += [pulse.eq(clocking & (quad | slow)), self.pulse.eq(pulse & ~busy_pins)]
        m.d.sync += slow.eq(clocking & ~slow)

        def clocks(m, n, then):
            """`n` clocks, then `then`."""
            m.d.comb += clocking.eq(1)
            with m.If(pulse):
                m.d.sync += [sr_out.eq(Mux(wide, sr_out << 4, sr_out << 1)), count.eq(count + 1)]
                with m.If(count == n - 1):
                    m.d.sync += count.eq(0)
                    m.next = then

        # The data, `LATENCY` behind its clocks: into `sr_in`, and from there to `word`. `ahead`
        # is the words begun and not yet acked: with two, there is room for no more.
        sr_in, word = Signal(32), Signal(32)
        sr_full, word_full = Signal(), Signal()
        ahead = Signal(range(3))
        word_clocks = Mux(quad, C(8, 6), C(32, 6))
        arriving = Signal(self.LATENCY)
        arrived = Signal(range(32))
        next_adr = Signal(aw)               # of the word to be acked next
        ack = Signal()
        idle = Signal(range(self.IDLE_RELEASE + 1))
        begin, reading = Signal(), Signal()

        with m.If(~reading):
            m.d.sync += [arriving.eq(0), arrived.eq(0), sr_full.eq(0), word_full.eq(0),
                         ahead.eq(0), idle.eq(0)]
        with m.Else():
            m.d.sync += [arriving.eq(Cat(pulse, arriving)), ahead.eq(ahead + begin - ack)]
            with m.If(ack):
                m.d.sync += word_full.eq(0)
            with m.If(sr_full & (ack | ~word_full)):
                # Bytes in arrival order: the first is the lowest address.
                m.d.sync += [word.eq(Cat(sr_in[24:32], sr_in[16:24], sr_in[8:16], sr_in[0:8])),
                             word_full.eq(1), sr_full.eq(0)]
            with m.If(arriving[-1]):
                m.d.sync += [
                    sr_in.eq(Mux(quad, Cat(self.dq_i, sr_in), Cat(self.dq_i[1], sr_in))),
                    arrived.eq(arrived + 1)]
                with m.If(arrived == word_clocks - 1):
                    m.d.sync += [arrived.eq(0), sr_full.eq(1)]

        m.d.sync += ack.eq(0)
        m.d.comb += bus.dat_r.eq(Mux(reading, word, 0))

        with m.FSM():
            with m.State("IDLE"):
                m.d.sync += [count.eq(0), x_oe.eq(SINGLE_OE), wide.eq(0)]
                with m.If(req & (busy_pins | bus.we)):
                    m.d.comb += bus.ack.eq(1)
                with m.Elif(req):
                    m.next = "DESELECT"
            with m.State("DESELECT"):   # chip select high for a few cycles (tCSH)
                m.d.sync += [count.eq(count + 1), x_oe.eq(SINGLE_OE), wide.eq(0)]
                with m.If(count == 3):
                    m.d.sync += [
                        x_cs.eq(1), quad.eq(self.quad), next_adr.eq(bus.adr), count.eq(0),
                        sr_out.eq(Cat(C(0, 8), byte_adr[:24],
                                      Mux(self.quad, C(FAST_READ_QUAD_IO, 8), C(FAST_READ, 8)))),
                    ]
                    m.next = "COMMAND"
            with m.State("COMMAND"):
                with m.If(quad):
                    clocks(m, 8, "QUAD-ADDRESS")
                    with m.If(count == 7):
                        m.d.sync += [wide.eq(1), x_oe.eq(0b1111)]
                with m.Else():
                    clocks(m, 40, "DATA")
            with m.State("QUAD-ADDRESS"):   # and the mode bits
                clocks(m, 8, "QUAD-DUMMY")
                with m.If(count == 7):
                    m.d.sync += x_oe.eq(0)
            with m.State("QUAD-DUMMY"):
                clocks(m, 4, "DATA")
            with m.State("DATA"):
                m.d.comb += [
                    reading.eq(1),
                    clocking.eq((count != 0) | (ahead != 2)),
                    begin.eq(pulse & (count == 0)),
                ]
                with m.If(pulse):
                    m.d.sync += count.eq(Mux(count == word_clocks - 1, 0, count + 1))
                m.d.sync += idle.eq(Mux(req, 0, idle + 1))
                m.d.comb += bus.ack.eq(req & (ack | bus.we))
                with m.If(ack):
                    m.d.sync += next_adr.eq(next_adr + 1)
                with m.Elif(busy_pins | (idle == self.IDLE_RELEASE)):
                    m.d.sync += x_cs.eq(0)
                    m.next = "IDLE"
                with m.Elif(req & ~bus.we):
                    with m.If(bus.adr != next_adr):
                        m.d.sync += [x_cs.eq(0), count.eq(0)]
                        m.next = "DESELECT"
                    with m.Else():
                        m.d.sync += ack.eq(word_full)
        return m


class PulsedClock(wiring.Component):
    """A clock pin at up to the `sync` clock itself: `o` is high in the second half of a cycle
    with `pulse`; while there is none, it follows `level`. Two flip-flops, one on each edge of
    `sync`, of which one changes at a time, so the XOR of them has no glitches."""
    pulse: In(1)
    level: In(1)
    o:     Out(1)

    def elaborate(self, platform):
        m = Module()
        m.domains.half = half = ClockDomain("half", local=True, clk_edge="neg")
        m.d.comb += [half.clk.eq(ClockSignal("sync")), half.rst.eq(ResetSignal("sync"))]
        rise, fall = Signal(), Signal()
        m.d.half += rise.eq(rise ^ self.pulse)
        m.d.sync += fall.eq(fall ^ self.pulse)
        m.d.comb += self.o.eq(self.level ^ rise ^ fall)
        return m


class SPIFlashPins(Elaboratable):
    """`SPIFlash`'s pins onto the ECP5 configuration flash: USRMCLK for SCK, and the pins' own
    registers for the data in, so that its timing does not depend on the placement."""
    def __init__(self, flash):
        self.flash = flash

    def elaborate(self, platform):
        m = Module()
        f = self.flash
        pads = platform.request("spi_flash_4x", 0, dir={"cs": "o", "dq": "-"})
        m.d.comb += pads.cs.o.eq(f.cs)
        for n in range(4):
            m.submodules[f"dq{n}"] = dq = io.Buffer("io", pads.dq[n])
            m.d.comb += [dq.o.eq(f.dq_o[n]), dq.oe.eq(f.dq_oe[n])]
            m.submodules[f"capture{n}"] = Instance("IDDRX1F",
                i_SCLK=ClockSignal(), i_RST=C(0), i_D=dq.i, o_Q0=f.dq_i[n])
        m.submodules.sck = sck = PulsedClock()
        m.d.comb += [sck.pulse.eq(f.pulse), sck.level.eq(f.clk)]
        m.submodules.usrmclk = Instance("USRMCLK",
            i_USRMCLKI=sck.o, i_USRMCLKTS=C(0, 1), a_keep=1)
        return m
