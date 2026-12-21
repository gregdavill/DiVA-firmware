"""RawPattern: a stand-in for the camera, in any domain: W×H 16-bit frames, a frame every
`frame_cycles` cycles and at most a pixel every `pixel_cycles`, like the Boson's 27 MHz pixels
arriving in `hr`.

Modes: 0, exact x/y (the value is y[7:0] << 8 | x[7:0]: a checker can tell where each pixel
belongs); 1, a horizontal ramp over the whole 16-bit range plus a slow drift per frame (to give
range scaling and equalisation something to do).
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out

from .stream import raw_stream

__all__ = ["RawPattern"]


class RawPattern(wiring.Component):
    def __init__(self):
        super().__init__({
            "enable":       In(1),
            "mode":         In(2),
            "width":        In(range(1025)),
            "height":       In(range(1025)),
            "frame_cycles": In(32),
            "pixel_cycles": In(4),
            "o":            Out(raw_stream()),
            "skipped":      Out(16),   # frame starts missed because a frame was still going
        })

    def elaborate(self, platform):
        m = Module()
        o = self.o
        timer = Signal(32)
        pace = Signal(4)
        x = Signal(range(1025))
        y = Signal(range(1025))
        frame = Signal(16)
        running = Signal()
        ramp_step = Signal(16)
        ramp = Signal(16)

        m.d.sync += timer.eq(Mux(timer >= self.frame_cycles - 1, 0, timer + 1))
        tick = self.enable & (timer == 0)
        with m.If(pace != 0):
            m.d.sync += pace.eq(pace - 1)

        # 65535 / width, by repeated subtraction at start-up, would be costly: a shift does.
        m.d.comb += ramp_step.eq(Mux(self.width > 512, 64, Mux(self.width > 256, 128, 256)))

        with m.If(o.valid & o.ready):
            m.d.sync += o.valid.eq(0)
            last_x = x == self.width - 1
            m.d.sync += [x.eq(Mux(last_x, 0, x + 1)), ramp.eq(ramp + ramp_step)]
            with m.If(last_x):
                m.d.sync += [y.eq(y + 1), ramp.eq(frame << 6)]
                with m.If(y == self.height - 1):
                    m.d.sync += [running.eq(0), frame.eq(frame + 1)]

        with m.If(tick):
            with m.If(running):
                m.d.sync += self.skipped.eq(self.skipped + 1)
            with m.Else():
                m.d.sync += [running.eq(1), x.eq(0), y.eq(0), ramp.eq(frame << 6)]

        with m.If(running & ~o.valid & (pace == 0) & ~(o.ready & o.valid)):
            m.d.sync += [
                o.valid.eq(1),
                o.payload.value.eq(Mux(self.mode == 0, Cat(x[:8], y[:8]), ramp)),
                o.payload.first.eq((x == 0) & (y == 0)),
                o.payload.last.eq((x == self.width - 1) & (y == self.height - 1)),
                pace.eq(self.pixel_cycles),
            ]
        return m
