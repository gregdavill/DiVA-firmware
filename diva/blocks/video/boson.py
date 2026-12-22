"""Boson parallel video in: 16-bit pixels on the camera's clock.

A frame starts at the active edge of vsync; pixels are the cycles with `valid`. `first` and
`last` come from counting pixels against the configured `width` × `height`. The camera
cannot be stalled: a pixel the output does not take is lost and counted in `overflow`, and
a frame that ends with the wrong number of pixels is counted in `short`/`long` -- the frame
writer, counting too, drops such frames. Pixels past W×H are not sent.

With the camera's telemetry on, its first `telem_rows` rows of `width` are telemetry, not
picture: they are written out (`telem_we`, `telem_addr`, `telem_data`; the first 2048 words)
and the counting above is of the pixels after them.

A camera can hang with its video running, the same picture sent again and again. Each frame's
pixels (not its telemetry) go through a signature register: `hash` is the last whole frame's, and
`fresh` counts the whole frames whose hash is not the one before's. A live sensor's noise makes
every frame different (two alike by chance: 1 in 2**32), so a `fresh` that stands still is a
camera that has stopped, whether it repeats a picture, its frame number, or sends nothing.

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
            "telem_rows": In(2),
            "telem_we":   Out(1),
            "telem_addr": Out(11),
            "telem_data": Out(16),
            "vsync_rising": In(1, init=1),
            # Out.
            "o":        Out(raw_stream()),
            "frames":   Out(16),
            "overflow": Out(16),
            "short":    Out(16),
            "long":     Out(16),
            # Frames the port sent again (the same core frame number in the telemetry): the
            # core runs slower than the port's 60 Hz under external sync, and the port fills
            # in with repeats. With the telemetry on they are dropped here, before any pixel.
            "repeats":  Out(16),
            "drop_repeats": In(1),
            "fresh":    Out(16),
            "hash":     Out(32),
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
        # Telemetry first: `tcount` of its `tele` words.
        tele = Signal(range(3 * 1024 + 1))
        m.d.sync += tele.eq(self.telem_rows * self.width)
        tcount = Signal(range(3 * 1024 + 1))
        # The core's frame number's low word (telemetry word 43).
        FRAME_LO = 43
        last_lo = Signal(16)
        have_lo = Signal()
        repeat = Signal()

        # The signature: an LFSR (x^32 + x^22 + x^2 + x + 1) a step a pixel, the pixel added in.
        sig = Signal(32)
        sig_next = (sig << 1)[:32] ^ Mux(sig[31], 0x00400007, 0) ^ d
        with m.If(start):
            m.d.sync += sig.eq(0xFFFFFFFF)
            with m.If(in_frame & ~repeat & (count >= total) & (tcount == tele)):
                m.d.sync += self.hash.eq(sig)
                with m.If(sig != self.hash):
                    m.d.sync += self.fresh.eq(self.fresh + 1)
        with m.Elif(valid & in_frame & (tcount == tele) & (count < total)):
            m.d.sync += sig.eq(sig_next)

        o = self.o
        with m.If(o.ready):
            m.d.sync += o.valid.eq(0)

        with m.If(start):
            with m.If(in_frame & (count != total)):
                with m.If(count < total):
                    m.d.sync += self.short.eq(self.short + 1)
            m.d.sync += [count.eq(0), tcount.eq(0), in_frame.eq(1), repeat.eq(0),
                         self.frames.eq(self.frames + 1)]
        with m.Elif(valid & in_frame & (tcount != tele)):
            m.d.comb += [self.telem_we.eq(tcount < 2048), self.telem_addr.eq(tcount[:11]),
                         self.telem_data.eq(d)]
            m.d.sync += tcount.eq(tcount + 1)
            with m.If(tcount == FRAME_LO):
                m.d.sync += [last_lo.eq(d), have_lo.eq(1)]
                with m.If(self.drop_repeats & have_lo & (d == last_lo)):
                    m.d.sync += [repeat.eq(1), self.repeats.eq(self.repeats + 1)]
        with m.Elif(valid & in_frame & repeat):
            pass                    # a repeat: its pixels are dropped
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
