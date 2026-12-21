"""Clock-agnostic DVI transmitter datapath for a DDRX2 (4 bits per clock) serializer."""

from amaranth import *
from amaranth.lib import data, wiring
from amaranth.lib.wiring import In, Out

from .gearbox import Gearbox10to4
from .timing import PixelLayout, RasterInfo, RasterParams, TimingGenerator, raster_params
from .tmds import TMDSEncoder


__all__ = ["TMDS_CLOCK_WORD", "DVICore"]


# Transmitted LSB first: five ones then five zeroes per pixel.
TMDS_CLOCK_WORD = 0b0000011111


class DVICore(wiring.Component):
    """Raster timing, TMDS encoding and 10:4 gearing, all in one clock domain.

    Runs at 2.5x the pixel clock, i.e. the ODDRX2F SCLK. A pixel is produced on 2 of every 5
    cycles: ``timing`` is the raster from the built-in :class:`TimingGenerator` (``valid``
    strobes once per pixel; ``de``/``hsync``/``vsync``/``x``/``y`` describe it; colour zero).
    The caller fills in the colour -- a :class:`ColourBars`, a :class:`FramebufferScanout`, a
    mux of sources -- and returns the same beats on ``pixels``. The encoders take their strobe
    and syncs from ``pixels`` itself, so that loop may have any latency as long as it is
    constant.

    ``lanes`` is ordered [channel 0 (blue), channel 1 (green), channel 2 (red), clock]; feed
    each lane's 4 bits to an ODDRX2F as D0..D3.

    Nothing here needs a reset, so the domain can be reset-less: the strobe ring preserves its
    pattern, counters wrap, encoders clear their disparity on every blanking period and the
    gearbox's pairing of symbols is arbitrary. Initial values come from the bitstream.
    """
    def __init__(self, timing):
        self._timing = timing
        super().__init__({
            "timing": Out(PixelLayout()),
            # The raster, changeable at run time (TimingGenerator): params, then flip commit.
            "params": In(RasterParams(), init=raster_params(timing)),
            "commit": In(1),
            "raster": Out(RasterInfo(), init={"h_active": timing.h_active,
                                              "v_active": timing.v_active,
                                              "h_total": timing.h_total,
                                              "v_total": timing.v_total}),
            "pixels": In(PixelLayout()),
            "lanes":  Out(data.ArrayLayout(4, 4)),
        })

    def elaborate(self, platform):
        m = Module()

        # 2-of-5 pixel strobe from a free-running ring: no logic between flops.
        ring = Signal(5, init=0b00101)
        m.d.sync += ring.eq(ring.rotate_right(1))
        m.submodules.raster = raster = TimingGenerator(self._timing)
        m.d.comb += [raster.ce.eq(ring[0]), self.timing.eq(raster.out),
                     raster.params.eq(self.params), raster.commit.eq(self.commit),
                     self.raster.eq(raster.raster)]

        pixels = self.pixels
        m.submodules.gearbox = gearbox = Gearbox10to4(4)
        channels = [
            (pixels.b, Cat(pixels.hsync, pixels.vsync)),
            (pixels.g, 0),
            (pixels.r, 0),
        ]
        for n, (colour, ctl) in enumerate(channels):
            enc = m.submodules[f"encoder{n}"] = TMDSEncoder()
            m.d.comb += [
                enc.i.valid.eq(pixels.valid),
                enc.i.payload.data.eq(colour),
                enc.i.payload.c.eq(ctl),
                enc.i.payload.de.eq(pixels.de),
                enc.o.ready.eq(1),
                gearbox.i[n].eq(enc.o.payload),
            ]
            if n == 0:
                m.d.comb += gearbox.valid.eq(enc.o.valid)
        m.d.comb += [
            gearbox.i[3].eq(TMDS_CLOCK_WORD),
            self.lanes.eq(gearbox.out),
        ]
        return m
