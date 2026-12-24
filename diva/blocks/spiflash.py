"""SPI flash: execute-in-place reads on Wishbone, and transfers through registers for everything
else, both by way of one serialiser (spi.py).

XIP reads use Fast Read (0x0B: command, 24-bit address, 8 dummy clocks) on one data line, with SCK
at half the `sync` clock or, while Ctrl.quad is set, Fast Read Quad I/O (0xEB: the command on one
line; the address, 8 mode bits, 4 dummy clocks and the data on four), with SCK at the whole `sync`
clock. The flash's Quad Enable bit must be set for it. The mode bits are 0: the flash's
"continuous read", which takes the next read without a command, would leave it deaf to the FPGA's
configuration after a reboot.

Chip select stays low after a word, and the words after it are read ahead, up to two: an
instruction cache line costs one command, and 32 clocks a word (8 with `quad`). A read of any
other address, `IDLE_RELEASE` idle cycles, or a byte written to Tx, ends it.
Words are little-endian (the byte at the lowest address in bits 7:0). Writes are acked and
dropped.

The registers (diva/rdl/blocks/spiflash.rdl) send and receive bytes, for JEDEC IDs, status
registers and programming. From a byte to one with `stop` chip select stays low, and XIP reads
wait; but one that has waited `PATIENCE` cycles with no byte sent ends the command, so that one
left unfinished does not stop a CPU running from the flash.

A reboot takes the flash for good (`take`), before any other: what is open is ended, a WREN is
sent if the bootloader is to stay (`wren`; see reboot.py), and then `taken` is set.
"""

from amaranth import *
from amaranth.lib import io, wiring
from amaranth.lib.wiring import In, Out
from amaranth_soc import wishbone

from diva.blocks.rdl import RdlPeripheral
from diva.blocks.spi import PulsedClock, Serialiser, SINGLE_OE

__all__ = ["SPIFlash", "SPIFlashPins"]

FAST_READ = 0x0B
FAST_READ_QUAD_IO = 0xEB
WRITE_ENABLE = 0x06


class SPIFlash(RdlPeripheral):
    """`cs`, `pulse` (SCK high in the second half of the cycle), `dq_o`, `dq_oe` and `dq_i`: the
    pins, for `SPIFlashPins`."""

    IDLE_RELEASE = 64   # cycles a sequential read stays open for
    PATIENCE = 1024     # cycles a read waits for an open command's next byte
    DESELECT = 4        # cycles, at least, with chip select high (tCSH)

    def __init__(self, *, addr_width=22):
        super().__init__("spiflash.rdl", {
            "bus":   In(wishbone.Signature(addr_width=addr_width, data_width=32, granularity=8)),
            "take":  In(1), "wren": In(1), "taken": Out(1),
            "cs":    Out(1),
            "pulse": Out(1),
            "dq_o":  Out(4),
            "dq_oe": Out(4),
            "dq_i":  In(4),
        })

    def elaborate(self, platform):
        m = super().elaborate(platform)
        bus = self.bus
        tx, rx = self.regs.tx.f, self.regs.rx.f

        m.submodules.serialiser = ser = Serialiser()
        phase = ser.phases.payload
        m.d.comb += [
            self.pulse.eq(ser.pulse & self.cs), self.dq_o.eq(ser.dq_o), self.dq_oe.eq(ser.dq_oe),
            ser.dq_i.eq(self.dq_i),
            phase.oe.eq(SINGLE_OE), phase.clocks.eq(8),
        ]

        # A byte written to Tx: `waiting` to be sent, then `sending`.
        byte, start, stop = Signal(8), Signal(), Signal()
        waiting, sending = Signal(), Signal()
        m.d.comb += rx.busy.r_data.eq(waiting | sending)
        with m.If(tx.data.w_stb & ~waiting & ~sending):
            m.d.sync += [byte.eq(tx.data.w_data), start.eq(tx.start.w_data),
                         stop.eq(tx.stop.w_data), waiting.eq(1)]
        received = Signal(8)
        m.d.comb += rx.data.r_data.eq(received)

        # An XIP read's words come from the serialiser to `word`; one that finds it full waits in
        # `ser.rx`. `ahead` is the words begun and not yet acked: with two, there is room for no
        # more.
        req = bus.cyc & bus.stb
        quad = Signal()                     # the read in progress is a quad one
        next_adr = Signal(len(bus.adr))     # of the word to be acked next
        word, word_full, rx_held = Signal(32), Signal(), Signal()
        ahead = Signal(range(3))
        begin, ack = Signal(), Signal()
        idle = Signal(range(max(self.IDLE_RELEASE, self.PATIENCE) + 1))
        m.d.sync += [ack.eq(0), ahead.eq(ahead + begin - ack)]
        with m.If(ack):
            m.d.sync += word_full.eq(0)
        with m.If((ser.rx_done | rx_held) & (ack | ~word_full)):
            # Bytes in arrival order: the first is the lowest address.
            m.d.sync += [word.eq(Cat(ser.rx.word_select(n, 8) for n in reversed(range(4)))),
                         word_full.eq(1), rx_held.eq(0)]
        with m.Elif(ser.rx_done):
            m.d.sync += rx_held.eq(1)
        m.d.comb += [bus.dat_r.eq(word), bus.ack.eq(req & (ack | bus.we))]

        high = Signal(range(self.DESELECT + 1))         # cycles chip select has been high for
        with m.FSM():
            with m.State("IDLE"):
                m.d.comb += ser.abort.eq(1)
                m.d.sync += [ahead.eq(0), word_full.eq(0), rx_held.eq(0), idle.eq(0)]
                with m.If(high != self.DESELECT):
                    m.d.sync += high.eq(high + 1)
                with m.Elif(self.take):
                    m.next = "TAKEN"
                    with m.If(self.wren):
                        m.d.sync += self.cs.eq(1)
                        m.next = "WRITE-ENABLE"
                with m.Elif(waiting):
                    m.d.sync += [self.cs.eq(1), start.eq(0), high.eq(0)]
                    m.next = "BYTE"
                with m.Elif(req & ~bus.we):
                    m.d.sync += [self.cs.eq(1), quad.eq(self.regs.ctrl.f.quad.data),
                                 next_adr.eq(bus.adr), high.eq(0)]
                    m.next = "COMMAND"

            # From the registers.
            with m.State("BYTE"):
                m.d.comb += [phase.data[24:].eq(byte), phase.capture.eq(1),
                             ser.phases.valid.eq(waiting & ~start & ~self.take)]
                m.d.sync += idle.eq(Mux(req & ~bus.we, idle + 1, 0))
                with m.If(self.take | (waiting & start) | (~waiting & (idle == self.PATIENCE))):
                    m.d.sync += self.cs.eq(0)
                    m.next = "IDLE"
                with m.Elif(ser.phases.valid & ser.phases.ready):
                    m.d.sync += [waiting.eq(0), sending.eq(1)]
                    m.next = "SENDING"
            with m.State("SENDING"):
                m.d.sync += [word_full.eq(0), rx_held.eq(0), idle.eq(0)]
                with m.If(ser.rx_done):
                    m.d.sync += [received.eq(ser.rx[:8]), sending.eq(0)]
                    m.next = "BYTE"
                    with m.If(stop):
                        m.d.sync += self.cs.eq(0)
                        m.next = "IDLE"

            # For a reboot.
            with m.State("WRITE-ENABLE"):
                m.d.comb += [phase.data[24:].eq(WRITE_ENABLE), phase.capture.eq(1),
                             ser.phases.valid.eq(1)]
                with m.If(ser.phases.ready):
                    m.next = "WRITE-ENABLED"
            with m.State("WRITE-ENABLED"):
                with m.If(ser.rx_done):
                    m.d.sync += self.cs.eq(0)
                    m.next = "TAKEN"
            with m.State("TAKEN"):
                m.d.comb += self.taken.eq(1)

            # For XIP.
            with m.State("COMMAND"):
                m.d.comb += [phase.data[24:].eq(Mux(quad, FAST_READ_QUAD_IO, FAST_READ)),
                             phase.fast.eq(quad), ser.phases.valid.eq(1)]
                with m.If(ser.phases.ready):
                    m.next = "ADDRESS"
            with m.State("ADDRESS"):        # and the dummy clocks, or the mode bits
                m.d.comb += [phase.data.eq(next_adr << 10), phase.fast.eq(quad),
                             ser.phases.valid.eq(1)]
                with m.If(quad):
                    m.d.comb += [phase.wide.eq(1), phase.oe.eq(0b1111)]
                with m.Else():
                    m.d.comb += phase.clocks.eq(32)
                with m.If(ser.phases.ready):
                    m.next = "DATA"
                    with m.If(quad):
                        m.next = "TURNAROUND"
            with m.State("TURNAROUND"):
                m.d.comb += [phase.clocks.eq(4), phase.oe.eq(0), phase.fast.eq(1),
                             ser.phases.valid.eq(1)]
                with m.If(ser.phases.ready):
                    m.next = "DATA"
            with m.State("DATA"):
                m.d.comb += [phase.capture.eq(1), phase.wide_in.eq(quad), phase.fast.eq(quad),
                             ser.phases.valid.eq(ahead != 2),
                             begin.eq(ser.phases.valid & ser.phases.ready)]
                with m.If(quad):
                    m.d.comb += phase.oe.eq(0)
                with m.Else():
                    m.d.comb += phase.clocks.eq(32)
                m.d.sync += idle.eq(Mux(req, 0, idle + 1))
                with m.If(ack):
                    m.d.sync += next_adr.eq(next_adr + 1)
                with m.Elif(self.take | waiting | (idle == self.IDLE_RELEASE)
                            | (req & ~bus.we & (bus.adr != next_adr))):
                    m.d.sync += self.cs.eq(0)
                    m.next = "IDLE"
                with m.Elif(req & ~bus.we):
                    m.d.sync += ack.eq(word_full)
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
        m.d.comb += sck.pulse.eq(f.pulse)
        m.submodules.usrmclk = Instance("USRMCLK",
            i_USRMCLKI=sck.o, i_USRMCLKTS=C(0, 1), a_keep=1)
        return m
