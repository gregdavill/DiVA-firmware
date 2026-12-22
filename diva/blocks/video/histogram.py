"""Histogram of each captured frame's raw values, for range scaling and equalisation.

256 bins of `clamp((raw − lo) >> shift, 0, 255)`, counted at up to a pixel a cycle with a
read-modify-write pipeline (the read port is transparent to the write, so the same bin twice
in a row counts twice). Two banks: at a frame's `last` the bank just counted is published
(`done_bank`, `frames`) and the other is cleared, 256 cycles, before the next `first`. A frame
starting before that is done is not counted (`missed`). The frame's minimum and
maximum raw values are latched with it, and where the maximum is (`max_at`: the first pixel that
has it, counted from the frame's first).

The CPU reads the published bank through `cpu_addr` → `cpu_count` (a read port in the
`cpu` domain; read soon after `frames` changes, as the next frame's swap reuses the bank).
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.cdc import FFSynchronizer
from amaranth.lib.memory import Memory
from amaranth.lib.wiring import In, Out

__all__ = ["Histogram"]


class Histogram(wiring.Component):
    BINS = 256
    COUNT_BITS = 20
    INDEX_BITS = 19         # 640 x 512

    def __init__(self, *, cpu_domain="cpu"):
        self._cpu = cpu_domain
        super().__init__({
            # A tap on a raw pixel stream: `valid` = a transfer.
            "valid":     In(1),
            "value":     In(16),
            "first":     In(1),
            "last":      In(1),
            "lo":        In(16),
            "shift":     In(4),
            "cpu_addr":  In(8),
            "cpu_count": Out(self.COUNT_BITS),
            "done_bank": Out(1),
            "frames":    Out(16),
            "missed":    Out(16),
            "min":       Out(16),
            "max":       Out(16),
            "max_at":    Out(self.INDEX_BITS),
        })

    def elaborate(self, platform):
        m = Module()
        m.submodules.mem = mem = Memory(shape=self.COUNT_BITS, depth=2 * self.BINS, init=[])
        wp = mem.write_port()
        rp = mem.read_port(transparent_for=(wp,))
        cp = mem.read_port(domain=self._cpu)
        done_bank_cpu = Signal()
        m.submodules.done_bank_sync = FFSynchronizer(self.done_bank, done_bank_cpu,
                                                     o_domain=self._cpu)
        m.d.comb += [cp.addr.eq(Cat(self.cpu_addr, done_bank_cpu)), self.cpu_count.eq(cp.data)]

        # The tap is registered first: it may come straight from a FIFO's RAM.
        t_valid, t_value, t_first, t_last = Signal(), Signal(16), Signal(), Signal()
        m.d.sync += [t_valid.eq(self.valid), t_value.eq(self.value), t_first.eq(self.first),
                     t_last.eq(self.last)]

        bank = Signal()
        counting = Signal()
        clearing = Signal()
        clear_pending = Signal()
        clr = Signal(8)
        lo_v, hi_v = Signal(16), Signal(16)
        index, hi_at = Signal(self.INDEX_BITS), Signal(self.INDEX_BITS)     # of the pixel in t_

        # Stage A: the bin.
        d = t_value - self.lo
        shifted = Signal(17)
        m.d.comb += shifted.eq(d.as_unsigned()[:17] >> self.shift)
        bin_ = Mux(d < 0, 0, Mux(shifted > 255, 255, shifted[:8]))
        a_valid, a_bin, a_bank = Signal(), Signal(8), Signal()
        b_valid, b_bin, b_bank = Signal(), Signal(8), Signal()

        busy = clearing | clear_pending      # the last frame not yet published and cleared
        take = t_valid & Mux(t_first, ~busy, counting)
        m.d.sync += [a_valid.eq(take), a_bin.eq(bin_), a_bank.eq(bank)]

        # Stage B: read the count (data next cycle); stage C: write it back, plus one.
        m.d.comb += rp.addr.eq(Cat(a_bin, a_bank))
        m.d.sync += [b_valid.eq(a_valid), b_bin.eq(a_bin), b_bank.eq(a_bank)]
        with m.If(clearing):
            m.d.comb += [wp.en.eq(1), wp.addr.eq(Cat(clr, bank)), wp.data.eq(0)]
        with m.Elif(b_valid):
            m.d.comb += [wp.en.eq(1), wp.addr.eq(Cat(b_bin, b_bank)), wp.data.eq(rp.data + 1)]

        with m.If(t_valid):
            m.d.sync += index.eq(Mux(t_first, 1, index + 1))
            with m.If(t_first):
                with m.If(busy):
                    m.d.sync += [counting.eq(0), self.missed.eq(self.missed + 1)]
                with m.Else():
                    m.d.sync += [counting.eq(~t_last), lo_v.eq(t_value), hi_v.eq(t_value),
                                 hi_at.eq(0)]
            with m.Elif(counting):
                with m.If(t_value < lo_v):
                    m.d.sync += lo_v.eq(t_value)
                with m.If(t_value > hi_v):
                    m.d.sync += [hi_v.eq(t_value), hi_at.eq(index)]
            with m.If(t_last & Mux(t_first, ~busy, counting)):
                v = t_value
                m.d.sync += [
                    counting.eq(0), clear_pending.eq(1),
                    self.min.eq(Mux(t_first | (v < lo_v), v, lo_v)),
                    self.max.eq(Mux(t_first | (v > hi_v), v, hi_v)),
                    self.max_at.eq(Mux(t_first, 0, Mux(v > hi_v, index, hi_at))),
                ]

        # Publish and clear once the frame's last counts are written.
        with m.If(clear_pending & ~take & ~a_valid & ~b_valid):
            m.d.sync += [clear_pending.eq(0), self.done_bank.eq(bank), bank.eq(~bank),
                         self.frames.eq(self.frames + 1), clearing.eq(1), clr.eq(0)]
        with m.If(clearing):
            m.d.sync += clr.eq(clr + 1)
            with m.If(clr == self.BINS - 1):
                m.d.sync += clearing.eq(0)
        return m
