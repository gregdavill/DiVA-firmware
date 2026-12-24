"""`ScaledCompositor`: the frame drawn into the raster at any size, by the original DiVA
firmware's polyphase filter -- 4 taps of Keys' cubic (a = -0.5) at 64 phases -- separably:
vertically as lines are filled (in the memory's domain), horizontally as they are drawn (in the
pixel domain). Grey values are filtered, then go through the palette.

Each axis is a phase accumulator in 16.16 fixed point: output pixel (or line) n samples the
source at `start + n * step`; its integer part picks the taps (it, one before, two after) and
the top 6 bits of its fraction the phase. With `smooth` clear the phase is 0 (taps 0, 1, 0, 0):
the source pixel at the integer part, repeated or skipped (set `start` half a pixel on to
round). The settings must keep every sample's integer part within [-1, size - 1]; taps beyond
the edges repeat the edge pixels.

The fill side keeps an 8-line ring of source lines (4 RAMs: line mod 4, 2 slots) and filters
each output line into one of two intermediate lines, stored 4 ways interleaved with 2 pixels of
padding at each end, so the display side reads a pixel's 4 taps in one cycle, one per RAM.
The sides exchange line counts, Gray coded, as `Compositor`'s do: intermediate lines done, and
the one on show.
"""

import math

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.cdc import FFSynchronizer
from amaranth.lib.wiring import In, Out

from diva.blocks.display.timing import PixelLayout, RasterInfo

from .display import _gray, _from_gray
from .ecp5_dsp import Multiplier
from .ecp5_ram import BlockRAM
from .stream import grey_stream

__all__ = ["ScaledCompositor", "keys_coefficients", "PHASES", "ONE"]


PHASES = 64
ONE = 256           # a coefficient of 1.0


def keys_coefficients(a=-0.5, phases=PHASES):
    """Per phase, the 4 taps' weights (x ONE, summing to ONE) for a sample `phase / phases`
    past the second tap."""
    def w(x):
        x = abs(x)
        if x <= 1:
            return (a + 2) * x ** 3 - (a + 3) * x ** 2 + 1
        if x < 2:
            return a * x ** 3 - 5 * a * x ** 2 + 8 * a * x - 4 * a
        return 0.0
    table = []
    for p in range(phases):
        f = p / phases
        c = [round(w(f + 1) * ONE), round(w(f) * ONE), round(w(1 - f) * ONE),
             round(w(2 - f) * ONE)]
        big = max(range(4), key=lambda k: c[k])
        c[big] += ONE - sum(c)
        table.append(c)
    return table


COEFFS = keys_coefficients()


def _coef_rom(m, domain, phase, name):
    """The 4 coefficients for `phase`, a cycle later, to be registered by whoever takes them.
    The register is inside: four ROMs of 16 (a LUT a bit) behind it, a 4:1 mux after (64 at once
    were seven levels of LUTs)."""
    out = [Signal(signed(10), name=f"{name}{k}") for k in range(4)]
    quarter = [[Signal(signed(10), name=f"{name}{k}_q{q}") for q in range(4)] for k in range(4)]
    top = Signal(2, name=f"{name}_top")
    m.d[domain] += top.eq(phase[4:])
    with m.Switch(phase[:4]):
        for p in range(16):
            with m.Case(p):
                m.d[domain] += [quarter[k][q].eq(COEFFS[q * 16 + p][k])
                                for k in range(4) for q in range(4)]
    m.d.comb += [out[k].eq(Array(quarter[k])[top]) for k in range(4)]
    return out


class ScaledCompositor(wiring.Component):
    LATE_COLOUR = (0xff, 0x00, 0xff)
    PAD = 2                 # intermediate-line pixels repeated beyond each end
    LATENCY = 11            # raster in → out

    def __init__(self, timing, *, palette_domain="cpu", fill_domain="fill", max_width=1024):
        self.timing = timing
        self.MAX_WIDTH = max_width
        self._xw = (max_width - 1).bit_length()                 # source x
        self._pw = (max_width + 2 * self.PAD - 1).bit_length()  # padded x
        self._pal_domain = palette_domain
        self._fill = fill_domain
        pos = signed(28)    # 12.16
        super().__init__({
            "i":        In(PixelLayout()),
            "raster":   In(RasterInfo(), init={"h_active": timing.h_active,
                                               "v_active": timing.v_active,
                                               "h_total": timing.h_total,
                                               "v_total": timing.v_total}),
            "o":        Out(PixelLayout()),
            "g":        In(grey_stream()),
            "request":  Out(1),
            "enable":   In(1),
            # The display side's settings (in `sync`).
            "out_w":    In(12),               # the window, in output pixels and lines
            "out_h":    In(11),
            "x0":       In(12),
            "y0":       In(12),
            "h_start":  In(pos),
            "h_step":   In(20),               # 4.16
            "smooth":   In(1),
            # The fill side's (in the fill domain).
            "fill_width":  In(range(max_width + 1)),
            "fill_height": In(range(1025)),
            "fill_out_h":  In(11),
            "v_start":     In(pos),
            "v_step":      In(20),
            "fill_smooth": In(1),
            "fill_first":  In(11),            # the frame's first line sent (those above: not)
            "fill_start":  In(1),
            # The palette (grey → RGB), in `palette_domain`.
            "pal_we":   In(1),
            "pal_addr": In(8),
            "pal_data": In(24),
            "frames":   Out(16),
            "late":     Out(16),
            "restarts": Out(16),
        })

    def elaborate(self, platform):
        m = Module()
        fd = self._fill
        xw, pw = self._xw, self._pw
        iw = pw - 2                 # an intermediate RAM's word address (padded x / 4)

        src = []
        for r in range(4):
            ram = BlockRAM(8, w_domain=fd, r_domain=fd, depth=2 << xw if xw >= 10 else 2048)
            m.submodules[f"src{r}"] = ram
            src.append(ram)
        inter = []
        depth = max(1024, 2 << iw)
        for r in range(4):
            ram = BlockRAM(8, w_domain=fd, r_domain="sync", depth=depth)
            m.submodules[f"inter{r}"] = ram
            inter.append(ram)
        # The palette: grey until written.
        m.submodules.palette = pal = BlockRAM(24, w_domain=self._pal_domain, r_domain="sync",
                                              init=[n * 0x010101 for n in range(256)])
        m.d.comb += [pal.w_en.eq(self.pal_we), pal.w_addr.eq(self.pal_addr),
                     pal.w_data.eq(self.pal_data)]
        src_aw = len(src[0].w_addr) - 1
        int_aw = len(inter[0].w_addr) - 1

        # --- Counts across: intermediate lines done (fill → display), shown (display → fill).
        done = Signal(11)
        disp_line = Signal(11)
        done_g, disp_g = Signal(11), Signal(11)
        m.d[fd] += done_g.eq(_gray(done))
        m.d.sync += disp_g.eq(_gray(disp_line))
        done_g_s, disp_g_f = Signal(11), Signal(11)
        m.submodules.done_sync = FFSynchronizer(done_g, done_g_s, o_domain="sync")
        m.submodules.disp_sync = FFSynchronizer(disp_g, disp_g_f, o_domain=fd)
        done_s = _from_gray(m, "sync", done_g_s, "done_s")
        disp_f = _from_gray(m, fd, disp_g_f, "disp_f")

        # ================= The fill side =================
        g, px = self.g, self.g.payload
        W, H = self.fill_width, self.fill_height
        fill_on = Signal()
        fill_x = Signal(range(self.MAX_WIDTH + 1))
        filled = Signal(11)                 # source lines written, this frame
        low = Signal(11)                    # the lowest source line still needed
        room = Signal()
        m.d[fd] += room.eq(fill_on & (filled < H) & (filled <= low + 7))
        wr = Signal()
        wr_line = Signal(11)
        m.d.comb += g.ready.eq(~self.fill_start & (px.first | ~fill_on | room))
        for r, ram in enumerate(src):
            m.d.comb += [ram.w_en.eq(wr & (wr_line[:2] == r)),
                         ram.w_addr.eq(Cat(fill_x[:src_aw], wr_line[2])),
                         ram.w_data.eq(px.value)]
        with m.If(g.valid & g.ready):
            with m.If(px.first):
                with m.If(fill_on & (filled != H)):
                    m.d[fd] += self.restarts.eq(self.restarts + 1)
                m.d[fd] += [fill_on.eq(1), filled.eq(self.fill_first), room.eq(0)]
                m.d.comb += [wr.eq(1), wr_line.eq(self.fill_first)]
                m.d[fd] += fill_x.eq(1)
                with m.If(W == 1):
                    m.d[fd] += [fill_x.eq(0), filled.eq(self.fill_first + 1)]
            with m.Elif(fill_on):
                m.d.comb += [wr.eq(1), wr_line.eq(filled)]
                with m.If(fill_x == W - 1):
                    m.d[fd] += [fill_x.eq(0), filled.eq(filled + 1), room.eq(0)]
                with m.Else():
                    m.d[fd] += fill_x.eq(fill_x + 1)
        # (On a `first` the pixel goes to x 0 of line fill_first, whatever fill_x held.)
        first_take = g.valid & g.ready & px.first
        for ram in src:
            with m.If(first_take):
                m.d.comb += ram.w_addr.eq(Cat(C(0, src_aw), self.fill_first[2]))

        # The vertical pass: output line `j` at `vpos`.
        j = Signal(11)
        vpos = Signal(signed(28))
        vx = Signal(range(self.MAX_WIDTH + 1))
        running = Signal()                  # a frame's output lines to make
        busy = Signal()                     # making line j
        # The line's taps, settled from vpos (registered, two stages).
        s_raw = Signal(signed(12))
        s_c = Signal(signed(12))
        lines = [Signal(signed(12), name=f"u{k}") for k in range(4)]
        l_c = [Signal(11, name=f"l{k}") for k in range(4)]
        need = Signal(11)
        h_m1 = Signal(11)
        m.d[fd] += [h_m1.eq(H - 1), s_raw.eq(vpos >> 16)]
        m.d[fd] += s_c.eq(Mux(s_raw < -1, -1, Mux(s_raw > h_m1, h_m1, s_raw)))
        for k in range(4):
            u = s_c - 1 + k
            m.d[fd] += l_c[k].eq(Mux(u < 0, 0, Mux(u > h_m1, h_m1, u)))
        m.d[fd] += need.eq(l_c[3])
        v_phase = Signal(6)
        m.d[fd] += v_phase.eq(Mux(self.fill_smooth, vpos[10:16], 0))
        settle = Signal(range(8))           # cycles since vpos changed
        with m.If(settle != 7):
            m.d[fd] += settle.eq(settle + 1)

        with m.If(running):
            m.d[fd] += low.eq(l_c[0])
        with m.Else():
            m.d[fd] += low.eq(1024)

        ready = Signal()
        m.d[fd] += ready.eq((settle == 7) & running & ~busy & (filled > need)
                            & (j <= disp_f + 1))
        # The per-line read setup, taken when the line starts.
        slot = Signal(4)                    # each RAM's slot for this line
        tap_ram = [Signal(2, name=f"tap_ram{k}") for k in range(4)]
        coef_v = _coef_rom(m, fd, v_phase, "cv")
        c_v = [Signal(signed(10), name=f"c_v{k}") for k in range(4)]
        with m.If(ready):
            m.d[fd] += [busy.eq(1), vx.eq(0)]
            for k in range(4):
                m.d[fd] += [tap_ram[k].eq(l_c[k][:2]), c_v[k].eq(coef_v[k])]
                for r in range(4):
                    with m.If(l_c[k][:2] == r):
                        m.d[fd] += slot[r].eq(l_c[k][2])

        issue = Signal()
        last_x = Signal()
        m.d.comb += [issue.eq(busy), last_x.eq(vx == W - 1)]
        for r, ram in enumerate(src):
            m.d.comb += ram.r_addr.eq(Cat(vx[:src_aw], slot[r]))
        with m.If(busy):
            m.d[fd] += vx.eq(vx + 1)
            with m.If(last_x):
                m.d[fd] += [busy.eq(0), j.eq(j + 1), vpos.eq(vpos + self.v_step), settle.eq(0)]
                with m.If(j + 1 == self.fill_out_h):
                    m.d[fd] += running.eq(0)

        # The pipeline: reads (2) → taps (1) → products (2) → sum (1) → clamp (1) → write.
        n = 8
        p_v = [Signal(name=f"pv{k}") for k in range(n)]
        p_x = [Signal(range(self.MAX_WIDTH + 1), name=f"px{k}") for k in range(n)]
        p_last = [Signal(name=f"pl{k}") for k in range(n)]
        p_j = [Signal(name=f"pj{k}") for k in range(n)]
        m.d[fd] += [p_v[0].eq(issue), p_x[0].eq(vx), p_last[0].eq(issue & last_x),
                    p_j[0].eq(j[0])]
        for k in range(1, n):
            m.d[fd] += [p_v[k].eq(p_v[k - 1]), p_x[k].eq(p_x[k - 1]),
                        p_last[k].eq(p_last[k - 1]), p_j[k].eq(p_j[k - 1])]
        # Cycle 2: the RAMs' data; taps registered (cycle 3).
        d = [Signal(signed(9), name=f"dv{k}") for k in range(4)]
        for k in range(4):
            with m.Switch(tap_ram[k]):
                for r in range(4):
                    with m.Case(r):
                        m.d[fd] += d[k].eq(src[r].r_data)
        prods = []
        for k in range(4):
            mul = m.submodules[f"mul_v{k}"] = DomainRenamer(fd)(Multiplier(9, 10))
            m.d.comb += [mul.a.eq(d[k]), mul.b.eq(c_v[k])]
            prods.append(mul.p)
        acc = Signal(signed(20))
        m.d[fd] += acc.eq(prods[0] + prods[1] + prods[2] + prods[3] + ONE // 2)   # cycle 6
        val = Signal(8)
        top = acc >> 8
        m.d[fd] += val.eq(Mux(acc < 0, 0, Mux(top > 255, 255, top[:8])))          # cycle 7
        wv, wx, wl, wj = p_v[6], p_x[6], p_last[6], p_j[6]
        # The writes: padded x = x + PAD; at the ends the padding too (distinct RAMs).
        pxw = Signal(pw)
        m.d.comb += pxw.eq(wx + self.PAD)
        first_px = wx == 0
        last_px = wl
        for r, ram in enumerate(inter):
            # This RAM's padded position: the pixel's own, or the padding at an end.
            own = pxw[:2] == r
            m.d.comb += [ram.w_data.eq(val), ram.w_en.eq(0)]
            with m.If(wv):
                with m.If(own):
                    m.d.comb += [ram.w_en.eq(1), ram.w_addr.eq(Cat(pxw[2:2 + int_aw], wj))]
                with m.Elif(first_px & (r < self.PAD)):
                    m.d.comb += [ram.w_en.eq(1), ram.w_addr.eq(Cat(C(0, int_aw), wj))]
                with m.Elif(last_px):
                    # pxw + 1 and pxw + 2 (and pxw + 3: unused, harmless).
                    for e in (1, 2, 3):
                        pe = pxw + e
                        with m.If(pe[:2] == r):
                            m.d.comb += [ram.w_en.eq(1),
                                         ram.w_addr.eq(Cat(pe[2:2 + int_aw], wj))]
        with m.If(wv & wl):
            m.d[fd] += done.eq(done + 1)

        with m.If(self.fill_start):
            m.d[fd] += [fill_on.eq(0), filled.eq(self.fill_first), room.eq(0), j.eq(0),
                        done.eq(0),
                        vpos.eq(self.v_start), running.eq(self.fill_out_h != 0),
                        busy.eq(0), settle.eq(0)]

        # ================= The display side =================
        i = self.i
        rs = self.raster
        line_end = i.valid & (i.x == rs.h_active)
        step = Signal()
        v_last = Signal(11)
        last_active = Signal()
        next_top = Signal()
        y0_prev = Signal(12)
        out_h_m1 = Signal(11)
        m.d.sync += [
            step.eq(line_end),
            y0_prev.eq(Mux(self.y0 == 0, rs.v_total - 1, self.y0 - 1)),
            out_h_m1.eq(self.out_h - 1),
            v_last.eq(rs.v_active - 1),
            last_active.eq(i.y == v_last),
            next_top.eq((i.y == y0_prev) & self.enable & (self.out_h != 0)),
        ]
        m.d.comb += self.request.eq(step & last_active & self.enable)

        v_in = Signal()
        late_line = Signal()
        next_ready = Signal()
        first_ready = Signal()
        last_line = Signal()
        disp_next = Signal(12)
        m.d.sync += [
            disp_next.eq(disp_line + 1),
            next_ready.eq(done_s > disp_next),
            first_ready.eq(done_s != 0),
            last_line.eq(disp_line == out_h_m1),
        ]
        with m.If(step):
            with m.If(last_active):
                m.d.sync += [v_in.eq(0), disp_line.eq(0)]
                with m.If(v_in & last_line & ~late_line):
                    m.d.sync += self.frames.eq(self.frames + 1)
            with m.Elif(~v_in & next_top):
                m.d.sync += [v_in.eq(1), disp_line.eq(0), late_line.eq(~first_ready)]
                with m.If(~first_ready):
                    m.d.sync += self.late.eq(self.late + 1)
            with m.Elif(v_in):
                with m.If(last_line):
                    m.d.sync += v_in.eq(0)
                    with m.If(~late_line):
                        m.d.sync += self.frames.eq(self.frames + 1)
                with m.Else():
                    m.d.sync += [disp_line.eq(disp_line + 1), late_line.eq(~next_ready)]
                    with m.If(~next_ready):
                        m.d.sync += self.late.eq(self.late + 1)

        # Horizontally: `hpos` is the next window pixel's sample; its read setup is registered
        # from it (one stage: strobes are at least two cycles apart).
        h_in = Signal()
        ox = Signal(12)                     # window pixels drawn, this line
        x0_prev = Signal(12)
        next_x0 = Signal()
        ox_last = Signal()
        out_w_m1 = Signal(12)
        out_w_1 = Signal()                  # the window is one pixel wide
        m.d.sync += [
            x0_prev.eq(Mux(self.x0 == 0, rs.h_total - 1, self.x0 - 1)),
            next_x0.eq((i.x == x0_prev) & (self.out_w != 0)),
            out_w_m1.eq(self.out_w - 1),
            out_w_1.eq(self.out_w == 1),
            ox_last.eq(ox == out_w_m1),
        ]
        hpos = Signal(signed(28))
        hint = hpos[16:]                    # the integer part (signed)
        b0 = Signal(iw)                     # the word of taps whose RAM is >= rot
        b1 = Signal(iw)
        rot = Signal(2)                     # the first tap's RAM
        h_phase = Signal(6)
        base = hint + 1                     # padded x of the first tap: x - 1 + PAD
        # (b1 is base + 4's word, by an adder of its own: chained, the two did not meet timing)
        m.d.sync += [b0.eq(base >> 2), b1.eq((hint + 5) >> 2), rot.eq(base[:2]),
                     h_phase.eq(Mux(self.smooth, hpos[10:16], 0))]
        enter = ~h_in & next_x0
        cur_in = i.de & (h_in | enter)
        with m.If(i.valid):
            with m.If(~i.de):
                m.d.sync += [h_in.eq(0), hpos.eq(self.h_start), ox.eq(0)]
            with m.Elif(cur_in):
                m.d.sync += [hpos.eq(hpos + self.h_step), ox.eq(ox + 1),
                             h_in.eq(~Mux(h_in, ox_last, out_w_1))]
        in_win = cur_in & v_in
        for r, ram in enumerate(inter):
            m.d.comb += ram.r_addr.eq(Cat(Mux(r < rot, b1, b0), disp_line[0]))

        # The pipeline: reads (2) → taps (1) → products (2) → sum (1) → clamp (1) →
        # palette (2) → out (1).
        L = self.LATENCY
        pipe = [Signal(PixelLayout(), name=f"s{k}") for k in range(L - 1)]
        win = [Signal(name=f"w{k}") for k in range(L - 1)]
        late = [Signal(name=f"lt{k}") for k in range(L - 1)]
        rot_p = [Signal(2, name=f"rot{k}") for k in range(2)]
        ph_p = Signal(6)
        m.d.sync += [pipe[0].eq(i), win[0].eq(in_win), late[0].eq(late_line),
                     rot_p[0].eq(rot), rot_p[1].eq(rot_p[0]), ph_p.eq(h_phase)]
        for k in range(1, L - 1):
            m.d.sync += [pipe[k].eq(pipe[k - 1]), win[k].eq(win[k - 1]),
                         late[k].eq(late[k - 1])]
        coef_h = _coef_rom(m, "sync", ph_p, "ch")        # cycle 2 (phase at 1)
        dh = [Signal(signed(9), name=f"dh{k}") for k in range(4)]
        c_h = [Signal(signed(10), name=f"c_h{k}") for k in range(4)]
        for k in range(4):
            with m.Switch((rot_p[1] + k)[:2]):
                for r in range(4):
                    with m.Case(r):
                        m.d.sync += dh[k].eq(inter[r].r_data)                # cycle 3
            m.d.sync += c_h[k].eq(coef_h[k])
        prods = []
        for k in range(4):
            mul = m.submodules[f"mul_h{k}"] = Multiplier(9, 10)
            m.d.comb += [mul.a.eq(dh[k]), mul.b.eq(c_h[k])]
            prods.append(mul.p)                                             # cycle 5
        s01, s23 = Signal(signed(20)), Signal(signed(20))
        m.d.sync += [s01.eq(prods[0] + prods[1] + ONE // 2), s23.eq(prods[2] + prods[3])]
        hsum = Signal(signed(20))
        m.d.sync += hsum.eq(s01 + s23)                                      # cycle 7
        grey = Signal(8)
        htop = hsum >> 8
        m.d.sync += grey.eq(Mux(hsum < 0, 0, Mux(htop > 255, 255, htop[:8])))   # cycle 8
        m.d.comb += pal.r_addr.eq(grey)
        pal_data = pal.r_data                                               # at 10
        out = pipe[L - 2]
        m.d.sync += self.o.eq(out)
        with m.If(win[L - 2]):
            with m.If(late[L - 2]):
                r_, g_, b_ = self.LATE_COLOUR
                m.d.sync += [self.o.r.eq(r_), self.o.g.eq(g_), self.o.b.eq(b_)]
            with m.Else():
                rgb = pal_data
                m.d.sync += [self.o.r.eq(rgb[16:]), self.o.g.eq(rgb[8:16]), self.o.b.eq(rgb[:8])]
        return m
