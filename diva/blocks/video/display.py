"""The display end of the video pipeline: tone mapping in the memory's domain, then the
composition of the frame into the raster in the fast pixel domain.

`ToneMap` (in `hr`): 16-bit raw → `clamp((raw − lo) × gain >> 12, 0, 1023)` → a 1024-entry
equalisation LUT → 8-bit grey. Its pipeline does not stall: it takes a pixel only while the
FIFO it writes has room for everything in flight (`space`).

`Compositor` (in `sclk`): fills a two-line buffer from the grey stream and draws the frame as
a window in the raster, `scale` times its size by pixel and line repetition, through a
256-entry palette. Outside the window the raster's own colour passes through. It requests
each frame at the start of vertical blanking; a source line not filled when its raster line
starts is drawn in `LATE_COLOUR` and counted (never shifted).
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.memory import Memory
from amaranth.lib.wiring import In, Out

from diva.blocks.display.timing import PixelLayout

from .stream import raw_stream, grey_stream, GreyPixel

__all__ = ["ToneMap", "Compositor"]


class ToneMap(wiring.Component):
    LATENCY = 4
    GAIN_SHIFT = 12

    def __init__(self, *, lut_domain="sync"):
        self._lut_domain = lut_domain
        super().__init__({
            "i":        In(raw_stream()),
            "o_valid":  Out(1),           # a FIFO write
            "o_data":   Out(GreyPixel),
            "space":    In(range(4096)),  # free FIFO entries
            "lo":       In(16),
            "gain":     In(16),
            # The LUT's write port, in `lut_domain`.
            "lut_we":   In(1),
            "lut_addr": In(10),
            "lut_data": In(8),
        })

    def elaborate(self, platform):
        m = Module()
        i = self.i
        m.submodules.lut = lut = Memory(shape=8, depth=1024, init=[n >> 2 for n in range(1024)])
        wp = lut.write_port(domain=self._lut_domain)
        rp = lut.read_port(domain="sync")
        m.d.comb += [wp.en.eq(self.lut_we), wp.addr.eq(self.lut_addr), wp.data.eq(self.lut_data)]

        m.d.comb += i.ready.eq(self.space > self.LATENCY + 2)
        take = i.valid & i.ready

        v = Signal(self.LATENCY)
        flags = [Signal(2, name=f"flags{n}") for n in range(self.LATENCY)]
        m.d.sync += v.eq(Cat(take, v[:-1]))
        m.d.sync += flags[0].eq(Cat(i.payload.first, i.payload.last))
        for a, b in zip(flags, flags[1:]):
            m.d.sync += b.eq(a)

        d = Signal(signed(17))
        p = Signal(signed(34))
        q = Signal(10)
        m.d.sync += [
            d.eq(i.payload.value - self.lo),
            p.eq(d * self.gain),
        ]
        top = p >> self.GAIN_SHIFT
        m.d.sync += q.eq(Mux(p < 0, 0, Mux(top > 1023, 1023, top[:10])))
        m.d.comb += rp.addr.eq(q)
        m.d.comb += [
            self.o_valid.eq(v[-1]),
            self.o_data.value.eq(rp.data),
            self.o_data.first.eq(flags[-1][0]),
            self.o_data.last.eq(flags[-1][1]),
        ]
        return m


class Compositor(wiring.Component):
    LATENCY = 3
    LATE_COLOUR = (0xff, 0x00, 0xff)
    MAX_WIDTH = 1024

    def __init__(self, timing, *, palette_domain="sync"):
        self.timing = timing
        self._pal_domain = palette_domain
        super().__init__({
            "i":        In(PixelLayout()),      # the raster, with its background colour
            "o":        Out(PixelLayout()),
            "g":        In(grey_stream()),       # the frame
            "request":  Out(1),                  # a pulse: send the next frame
            "enable":   In(1),
            "width":    In(range(self.MAX_WIDTH + 1)),
            "height":   In(range(1025)),
            "x0":       In(12),
            "y0":       In(12),
            "scale":    In(2),                   # 1 or 2 (0 is taken as 1)
            # The palette's write port, in `palette_domain`.
            "pal_we":   In(1),
            "pal_addr": In(8),
            "pal_data": In(24),
            # Counters.
            "frames":   Out(16),                 # frames drawn whole
            "late":     Out(16),                 # lines drawn late
            "restarts": Out(16),                 # a frame's `first` arrived mid-frame
        })

    def elaborate(self, platform):
        m = Module()
        t = self.timing
        i, g = self.i, self.g
        scale_m1 = Signal()
        m.d.comb += scale_m1.eq(self.scale == 2)

        m.submodules.lines = lines = Memory(shape=8, depth=2 * self.MAX_WIDTH, init=[])
        lw = lines.write_port()
        lr = lines.read_port()
        m.submodules.palette = pal = Memory(shape=24, depth=256,
                                            init=[n * 0x010101 for n in range(256)])
        pw = pal.write_port(domain=self._pal_domain)
        pr = pal.read_port()
        m.d.comb += [pw.en.eq(self.pal_we), pw.addr.eq(self.pal_addr), pw.data.eq(self.pal_data)]

        # --- The display side: where the raster is in the window.
        line_start = i.valid & (i.x == 0) & i.de
        blank_start = i.valid & (i.x == 0) & (i.y == t.v_active)
        m.d.comb += self.request.eq(blank_start & self.enable)

        v_in = Signal()           # this raster line is in the window
        disp_line = Signal(range(1025))   # the source line it shows
        v_rep = Signal()
        h_in = Signal()
        sx = Signal(range(self.MAX_WIDTH + 1))
        late_line = Signal()

        filled = Signal(range(1026))      # source lines in the buffer (of this frame)

        with m.If(blank_start):
            m.d.sync += [v_in.eq(0), disp_line.eq(0), v_rep.eq(0)]
        with m.Elif(line_start):
            with m.If(~v_in & (i.y == self.y0) & self.enable & (self.height != 0)):
                m.d.sync += [v_in.eq(1), disp_line.eq(0), v_rep.eq(0)]
                m.d.sync += late_line.eq(filled == 0)
                with m.If(filled == 0):
                    m.d.sync += self.late.eq(self.late + 1)
            with m.Elif(v_in):
                with m.If(v_rep != scale_m1):
                    m.d.sync += v_rep.eq(v_rep + 1)
                with m.Elif(disp_line == self.height - 1):
                    m.d.sync += v_in.eq(0)
                    with m.If(filled == self.height):
                        m.d.sync += self.frames.eq(self.frames + 1)
                with m.Else():
                    m.d.sync += [disp_line.eq(disp_line + 1), v_rep.eq(0)]
                    m.d.sync += late_line.eq(filled <= disp_line + 1)
                    with m.If(filled <= disp_line + 1):
                        m.d.sync += self.late.eq(self.late + 1)

        # Horizontally: `sx` is the source pixel of the next strobe once in the window, `half`
        # set when that strobe repeats it (scale 2).
        half = Signal()
        enter = ~h_in & (i.x == self.x0) & (self.width != 0)
        cur_in = i.de & (h_in | enter)
        cur_sx = Mux(h_in, sx, 0)
        with m.If(i.valid):
            with m.If(~i.de):
                m.d.sync += [h_in.eq(0), half.eq(0)]
            with m.Elif(cur_in):
                with m.If(scale_m1 & ~Mux(h_in, half, 0)):
                    m.d.sync += [h_in.eq(1), half.eq(1), sx.eq(cur_sx)]
                with m.Else():
                    m.d.sync += [h_in.eq(cur_sx != self.width - 1), half.eq(0),
                                 sx.eq(cur_sx + 1)]
        m.d.comb += lr.addr.eq(Cat(cur_sx[:10], disp_line[0]))
        in_win = cur_in & v_in

        # --- The fill side: source lines into the buffer, up to one ahead of the display.
        fill_x = Signal(range(self.MAX_WIDTH + 1))
        fill_on = Signal()                 # a frame is being filled
        # Line n goes in slot n % 2: it may be filled once line n − 2 is no longer shown.
        room = fill_on & (filled < self.height) & (filled <= disp_line + 1)
        px = g.payload
        with m.If(blank_start):
            m.d.sync += [fill_on.eq(0), filled.eq(0)]
        # Before a frame's `first`, pixels are discarded; a `first` is taken at any time.
        m.d.comb += g.ready.eq(px.first | ~fill_on | room)
        with m.If(g.valid & g.ready):
            with m.If(px.first):
                with m.If(fill_on & (filled != self.height)):
                    m.d.sync += self.restarts.eq(self.restarts + 1)
                m.d.sync += [fill_on.eq(1), filled.eq(0), fill_x.eq(1)]
                m.d.comb += [lw.en.eq(1), lw.addr.eq(0), lw.data.eq(px.value)]
                with m.If(self.width == 1):
                    m.d.sync += [fill_x.eq(0), filled.eq(1)]
            with m.Elif(fill_on):
                m.d.comb += [lw.en.eq(1), lw.addr.eq(Cat(fill_x[:10], filled[0])),
                             lw.data.eq(px.value)]
                with m.If(fill_x == self.width - 1):
                    m.d.sync += [fill_x.eq(0), filled.eq(filled + 1)]
                with m.Else():
                    m.d.sync += fill_x.eq(fill_x + 1)

        # --- Output: line buffer (1 cycle), palette (1 cycle), then the colour.
        s1 = Signal(PixelLayout())
        s1_win = Signal()
        s1_late = Signal()
        s2 = Signal(PixelLayout())
        s2_win = Signal()
        s2_late = Signal()
        m.d.sync += [s1.eq(i), s1_win.eq(in_win), s1_late.eq(late_line),
                     s2.eq(s1), s2_win.eq(s1_win), s2_late.eq(s1_late)]
        m.d.comb += pr.addr.eq(lr.data)
        m.d.sync += self.o.eq(s2)
        with m.If(s2_win):
            with m.If(s2_late):
                r, gg, b = self.LATE_COLOUR
                m.d.sync += [self.o.r.eq(r), self.o.g.eq(gg), self.o.b.eq(b)]
            with m.Else():
                m.d.sync += [self.o.r.eq(pr.data[16:]), self.o.g.eq(pr.data[8:16]),
                             self.o.b.eq(pr.data[:8])]
        return m
