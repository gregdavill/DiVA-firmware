"""FrameMonitor: watches a stream boundary and counts, per frame, what crossed it.

It only observes (`valid`, `ready`, `first`, `last`). A frame is the transfers from one with
`first` to one with `last`; it is *good* if it had exactly `total` pixels. A `first` arriving
before the frame's `last` ends it as bad (short); transfers outside a frame count as `stray`.
`last_pixels`, `last_stalls` (cycles with `valid & ~ready` within the frame) and `last_first_gap`
(cycles from the previous frame's last to this frame's first) describe the latest frame and
hold until the next.
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out

__all__ = ["FrameMonitor"]


class FrameMonitor(wiring.Component):
    def __init__(self, *, max_pixels=1 << 20):
        super().__init__({
            "valid": In(1), "ready": In(1), "first": In(1), "last": In(1),
            "total": In(range(max_pixels + 1)),
            "good":           Out(16),
            "bad":            Out(16),
            "stray":          Out(16),
            "last_pixels":    Out(range(max_pixels + 2)),
            "last_stalls":    Out(32),
            "last_first_gap": Out(32),
        })
        self._max = max_pixels

    def elaborate(self, platform):
        m = Module()
        xfer = self.valid & self.ready
        in_frame = Signal()
        pixels = Signal(range(self._max + 2))
        stalls = Signal(32)
        gap = Signal(32)

        with m.If(~in_frame):
            m.d.sync += gap.eq(gap + 1)
        with m.If(in_frame & self.valid & ~self.ready):
            m.d.sync += stalls.eq(stalls + 1)

        def close(m, n):
            m.d.sync += [self.last_pixels.eq(n), self.last_stalls.eq(stalls)]
            with m.If(n == self.total):
                m.d.sync += self.good.eq(self.good + 1)
            with m.Else():
                m.d.sync += self.bad.eq(self.bad + 1)

        with m.If(xfer):
            with m.If(self.first):
                with m.If(in_frame):
                    close(m, pixels)          # cut short by the next frame
                m.d.sync += [self.last_first_gap.eq(gap), stalls.eq(0), gap.eq(0)]
                with m.If(self.last):
                    close(m, 1)
                    m.d.sync += in_frame.eq(0)
                with m.Else():
                    m.d.sync += [pixels.eq(1), in_frame.eq(1)]
            with m.Elif(in_frame):
                with m.If(self.last):
                    close(m, pixels + 1)
                    m.d.sync += [in_frame.eq(0), gap.eq(0)]
                with m.Else():
                    m.d.sync += pixels.eq(Mux(pixels == self._max + 1, pixels, pixels + 1))
            with m.Else():
                m.d.sync += self.stray.eq(self.stray + 1)
        return m
