"""Boson parallel video in: 16-bit pixels on the camera's clock.

A frame starts at the active edge of vsync; pixels are the cycles with `valid`. `first` and
`last` come from counting pixels against the configured `width` × `height`. The camera
cannot be stalled: a pixel the output does not take is lost and counted in `overflow`, and
a frame that ends with the wrong number of pixels is counted in `short`/`long` -- the frame
writer, counting too, drops such frames. Pixels past W×H are not sent.

All of this is in `domain` (the camera clock); `width`, `height` are expected to be held
stable (they are synchronised in from the CPU's registers), and the counters are free-running
for the CPU to sample.
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out

from .stream import raw_stream

__all__ = ["BosonRx"]


class BosonRx(wiring.Component):
    def __init__(self, *, max_pixels=640 * 512):
        self._max = max_pixels
        super().__init__({
            # Pins, sampled on the camera clock.
            "data":     In(16),
            "vsync":    In(1),
            "valid":    In(1),
            # Configuration.
            "width":    In(range(1025)),
            "height":   In(range(1025)),
            "vsync_rising": In(1, init=1),
            # Out.
            "o":        Out(raw_stream()),
            "frames":   Out(16),
            "overflow": Out(16),
            "short":    Out(16),
            "long":     Out(16),
        })

    def elaborate(self, platform):
        m = Module()

        # The pins through a register: the camera drives them on the clock it gives us.
        d, vs, valid = Signal(16), Signal(), Signal()
        m.d.sync += [d.eq(self.data), vs.eq(self.vsync), valid.eq(self.valid)]
        vs_prev = Signal()
        m.d.sync += vs_prev.eq(vs)
        start = Mux(self.vsync_rising, vs & ~vs_prev, ~vs & vs_prev)

        total = Signal(range(self._max + 1))
        m.d.sync += total.eq(self.width * self.height)
        count = Signal(range(self._max + 2))
        in_frame = Signal()

        o = self.o
        with m.If(o.ready):
            m.d.sync += o.valid.eq(0)

        with m.If(start):
            with m.If(in_frame & (count != total)):
                with m.If(count < total):
                    m.d.sync += self.short.eq(self.short + 1)
            m.d.sync += [count.eq(0), in_frame.eq(1), self.frames.eq(self.frames + 1)]
        with m.Elif(valid & in_frame):
            with m.If(count < total):
                with m.If(o.valid & ~o.ready):
                    # The previous pixel is still waiting: this one is lost.
                    m.d.sync += self.overflow.eq(self.overflow + 1)
                with m.Else():
                    m.d.sync += [
                        o.valid.eq(1),
                        o.payload.value.eq(d),
                        o.payload.first.eq(count == 0),
                        o.payload.last.eq(count == total - 1),
                    ]
                m.d.sync += count.eq(count + 1)
            with m.Else():
                with m.If(count == total):
                    m.d.sync += self.long.eq(self.long + 1)   # once per long frame
                m.d.sync += count.eq(total + 1)
        return m
