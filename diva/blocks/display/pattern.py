"""Test pattern: eight full-intensity colour bars with a one-pixel white border."""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out

from .timing import PixelLayout, RasterInfo


__all__ = ["BAR_COLOURS", "ColourBars"]


# (r, g, b), left to right.
BAR_COLOURS = [
    (0xff, 0xff, 0xff),  # white
    (0xff, 0xff, 0x00),  # yellow
    (0x00, 0xff, 0xff),  # cyan
    (0x00, 0xff, 0x00),  # green
    (0xff, 0x00, 0xff),  # magenta
    (0xff, 0x00, 0x00),  # red
    (0x00, 0x00, 0xff),  # blue
    (0x00, 0x00, 0x00),  # black
]


class ColourBars(wiring.Component):
    """Fills in r/g/b for a pixel stream from :class:`TimingGenerator`. Three cycles of latency.

    The bar index comes from a per-line counter rather than dividing x, and the border from
    equality compares, so no magnitude comparators or dividers end up in the fast domain.
    """
    LATENCY = 3

    def __init__(self, timing):
        self.timing = timing
        super().__init__({
            "i": In(PixelLayout()),
            "o": Out(PixelLayout()),
            "raster": In(RasterInfo(), init={"h_active": timing.h_active,
                                             "v_active": timing.v_active,
                                             "h_total": timing.h_total,
                                             "v_total": timing.v_total}),
        })

    def elaborate(self, platform):
        m = Module()
        t = self.timing
        assert len(BAR_COLOURS) == 8
        # The bar width (h_active / 8), and the compares' constants, registered from the
        # raster in force (it changes between frames only).
        bar_width = t.h_active // len(BAR_COLOURS)
        bw_m2 = Signal(10, init=bar_width - 2)
        x_last = Signal(13, init=t.h_active - 1)
        y_last = Signal(11, init=t.v_active - 1)
        m.d.sync += [bw_m2.eq((self.raster.h_active >> 3) - 2),
                     x_last.eq(self.raster.h_active - 1), y_last.eq(self.raster.v_active - 1)]

        # Stage 1: which bar, and border compares. The end-of-bar compare is done one pixel
        # ahead and registered.
        col = Signal(10)
        col_last = Signal(init=bar_width == 1)
        bar = Signal(range(len(BAR_COLOURS)))
        s1 = Signal(PixelLayout())
        s1_bar = Signal.like(bar)
        s1_edges = Signal(4)
        m.d.sync += [
            s1.eq(self.i),
            s1_bar.eq(bar),
            s1_edges.eq(Cat(self.i.x == 0, self.i.x == x_last,
                            self.i.y == 0, self.i.y == y_last)),
        ]
        with m.If(self.i.valid):
            with m.If(~self.i.de | col_last):
                m.d.sync += [col.eq(0), col_last.eq(bar_width == 1)]
            with m.Else():
                m.d.sync += [col.eq(col + 1), col_last.eq(col == bw_m2)]
            with m.If(~self.i.de):
                m.d.sync += bar.eq(0)
            with m.Elif(col_last & (bar != len(BAR_COLOURS) - 1)):
                m.d.sync += bar.eq(bar + 1)

        # Stage 2: pass-through stage for the border OR.
        s2 = Signal(PixelLayout())
        s2_bar = Signal.like(bar)
        s2_border = Signal()
        m.d.sync += [s2.eq(s1), s2_bar.eq(s1_bar), s2_border.eq(s1_edges.any())]

        # Stage 3: colour lookup.
        m.d.sync += self.o.eq(s2)
        with m.If(s2_border):
            m.d.sync += [self.o.r.eq(0xff), self.o.g.eq(0xff), self.o.b.eq(0xff)]
        with m.Else():
            with m.Switch(s2_bar):
                for i, (r, g, b) in enumerate(BAR_COLOURS):
                    with m.Case(i):
                        m.d.sync += [self.o.r.eq(r), self.o.g.eq(g), self.o.b.eq(b)]
        return m
