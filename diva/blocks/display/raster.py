"""The output raster's registers: its timing (`params`, held; `commit` toggles after a change) and
the pixel clock's divider (`pixel_div`, for the reference divider of `refdiv.py`)."""

from amaranth import *
from amaranth.lib.wiring import Out

from diva.blocks.display.timing import RasterParams
from diva.blocks.rdl import RdlPeripheral

__all__ = ["RasterControl"]


class RasterControl(RdlPeripheral):
    def __init__(self):
        super().__init__("raster.rdl", {
            "params":    Out(RasterParams()),
            "commit":    Out(1),
            "pixel_div": Out(8),
        })

    def elaborate(self, platform):
        m = super().elaborate(platform)
        p, r = self.params, self.regs
        h0, h1, v0, v1 = r.h0.f, r.h1.f, r.v0.f, r.v1.f
        m.d.comb += [
            p.h_active.eq(h0.active.data), p.h_front.eq(h0.front.data),
            p.h_sync.eq(h1.sync.data), p.h_back.eq(h1.back.data), p.h_pos.eq(h1.positive.data),
            p.v_active.eq(v0.active.data), p.v_front.eq(v0.front.data),
            p.v_sync.eq(v1.sync.data), p.v_back.eq(v1.back.data), p.v_pos.eq(v1.positive.data),
            self.pixel_div.eq(r.pixel_div.f.div.data),
        ]
        with m.If(r.commit.f.commit.w_stb):
            m.d.sync += self.commit.eq(~self.commit)
        return m
