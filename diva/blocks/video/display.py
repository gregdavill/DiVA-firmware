"""The display end of the video pipeline: tone mapping in the memory's domain, then the
composition of the frame into the raster in the fast pixel domain.

`ToneMap` (in `hr`): 16-bit raw → `clamp((raw − lo) × gain >> 12, 0, 1023)` → a 1024-entry
equalisation LUT → 8-bit grey. Its pipeline does not stall: it takes a pixel only while the
FIFO it writes has room for everything in flight (`space`).

`Compositor`: fills a two-line buffer from the grey stream (in `hr`) and draws the frame as a
window in the raster (in `sclk`), `scale` times its size by pixel and line repetition,
through a 256-entry palette (applied as lines are filled: a change shows from the next line). Outside the window the raster's own colour passes through. It
requests each frame at the start of vertical blanking; a source line not filled when its
raster line starts is drawn in `LATE_COLOUR` and counted (never shifted).
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.cdc import FFSynchronizer
from amaranth.lib.memory import Memory
from amaranth.lib.wiring import In, Out

from diva.blocks.display.timing import PixelLayout, RasterInfo

from .ecp5_ram import BlockRAM
from .ecp5_dsp import Multiplier
from .stream import raw_stream, grey_stream, GreyPixel

__all__ = ["ToneMap", "Compositor"]


class ToneMap(wiring.Component):
    """`clamp((raw - lo) * gain >> 12)` → a 1024-entry LUT, applied a frame at a time: the LUT
    has two banks and `lo`/`gain` are taken in, at a frame's first pixel only after a `commit`
    (a pulse in `lut_domain`), so a frame never shows two settings (a seam). The LUT's writes go
    to the bank not in use; `commit` with `swap` set also swaps the banks. `pending` (in
    `lut_domain`) is set from a commit until it has been taken: write the LUT again only once it
    is clear."""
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
            # In `lut_domain`: the LUT's write port, and the commit.
            "lut_we":   In(1),
            "lut_addr": In(10),
            "lut_data": In(8),
            "commit":   In(1),
            "swap":     In(1),
            "pending":  Out(1),
            "bank":     Out(1),           # the bank in use
        })

    def elaborate(self, platform):
        m = Module()
        i = self.i
        ld = self._lut_domain
        init = [n >> 2 for n in range(1024)] * 2
        m.submodules.lut = lut = Memory(shape=8, depth=2048, init=init)
        wp = lut.write_port(domain=ld)
        rp = lut.read_port(domain="sync")

        # The commit across: a toggle (and the swap flag, steady while pending) there, the
        # same toggle returned once taken.
        req, req_swap, ack = Signal(), Signal(), Signal()
        req_s, swap_s, ack_s = Signal(), Signal(), Signal()
        bank = Signal()
        bank_l = Signal()
        with m.If(self.commit & ~self.pending):
            m.d[ld] += [req.eq(~req), req_swap.eq(self.swap)]
        m.submodules.req_sync = FFSynchronizer(Cat(req, req_swap), Cat(req_s, swap_s))
        m.submodules.ack_sync = FFSynchronizer(Cat(ack, bank), Cat(ack_s, bank_l), o_domain=ld)
        m.d.comb += [self.pending.eq(req != ack_s), self.bank.eq(bank_l)]
        m.d.comb += [wp.en.eq(self.lut_we), wp.addr.eq(Cat(self.lut_addr, ~bank_l)),
                     wp.data.eq(self.lut_data)]

        lo, gain = Signal(16), Signal(16, init=64)

        m.d.comb += i.ready.eq(self.space > self.LATENCY + 2)
        take = i.valid & i.ready
        with m.If(take & i.payload.first & (req_s != ack)):
            m.d.sync += [ack.eq(req_s), lo.eq(self.lo), gain.eq(self.gain)]
            with m.If(swap_s):
                m.d.sync += bank.eq(~bank)
        # The settings in force for this pixel: those just taken, at a first.
        first_now = take & i.payload.first & (req_s != ack)
        cur_lo = Mux(first_now, self.lo, lo)
        cur_gain = Mux(first_now, self.gain, gain)
        cur_bank = Mux(first_now & swap_s, ~bank, bank)
        bank_p = Signal(self.LATENCY)
        m.d.sync += bank_p.eq(Cat(cur_bank, bank_p[:-1]))

        v = Signal(self.LATENCY)
        flags = [Signal(2, name=f"flags{n}") for n in range(self.LATENCY)]
        m.d.sync += v.eq(Cat(take, v[:-1]))
        m.d.sync += flags[0].eq(Cat(i.payload.first, i.payload.last))
        for a, b in zip(flags, flags[1:]):
            m.d.sync += b.eq(a)

        d = Signal(signed(17))
        p = Signal(signed(34))
        cur_gain_d = Signal(16)
        m.d.sync += cur_gain_d.eq(cur_gain)
        q = Signal(10)
        m.d.sync += [
            d.eq(i.payload.value - cur_lo),
            p.eq(d * cur_gain_d),
        ]
        top = p >> self.GAIN_SHIFT
        m.d.sync += q.eq(Mux(p < 0, 0, Mux(top > 1023, 1023, top[:10])))
        m.d.comb += rp.addr.eq(Cat(q, bank_p[2]))
        m.d.comb += [
            self.o_valid.eq(v[-1]),
            self.o_data.value.eq(rp.data),
            self.o_data.first.eq(flags[-1][0]),
            self.o_data.last.eq(flags[-1][1]),
        ]
        return m


def _gray(b):
    return b ^ (b >> 1)


def _from_gray(m, domain, g, name):
    """A Gray → binary conversion in two registered stages, each a LUT deep: within groups of
    4 bits the XORs of the bits from each up to the group's top, and each group's parity; then
    bit n is its in-group XOR with the parities of the groups above (at most 4 inputs)."""
    n = len(g)
    groups = [list(range(lo, min(lo + 4, n))) for lo in range(0, n, 4)]
    local = Signal(n, name=f"{name}_local")
    parity = Signal(len(groups), name=f"{name}_parity")
    m.d[domain] += [local[b].eq(g[b:grp[-1] + 1].xor()) for grp in groups for b in grp]
    m.d[domain] += [parity[k].eq(g[grp[0]:grp[-1] + 1].xor()) for k, grp in enumerate(groups)]
    out = Signal(n, name=name)
    m.d[domain] += out.eq(Cat(*(
        Cat(local[b], parity[k + 1:]).xor() for k, grp in enumerate(groups) for b in grp)))
    return out


class Compositor(wiring.Component):
    """Fills a two-line buffer from the grey stream (in `fill`, the memory's domain) and draws
    it in the raster (in `sync`, the pixel stream's). The line buffer is the crossing: the two
    sides exchange only line counts, Gray coded -- lines filled, and the line on show -- so
    each side sees the other's late, which only makes it more careful.

    `indexed`: an overlay. The line buffer holds the stream's values as indices, and the
    display side looks them up in a palette of 256 ARGB colours (alpha 255 opaque, 0
    transparent), blended over the raster; a late line is not drawn. The palette is then
    written as `pal_data` = 0xAARRGGBB."""

    LATE_COLOUR = (0xff, 0x00, 0xff)

    def __init__(self, timing, *, palette_domain="cpu", fill_domain="fill", max_width=1024,
                 indexed=False):
        self.timing = timing
        self.MAX_WIDTH = max_width
        self.indexed = indexed
        self.LATENCY = 8 if indexed else 3
        self._aw = (max_width - 1).bit_length()
        self._pal_domain = palette_domain
        self._fill = fill_domain
        super().__init__({
            "i":        In(PixelLayout()),      # the raster, with its background colour
            # The raster in force (TimingGenerator.raster): it changes between frames only.
            "raster":   In(RasterInfo(), init={"h_active": timing.h_active,
                                               "v_active": timing.v_active,
                                               "h_total": timing.h_total,
                                               "v_total": timing.v_total}),
            "o":        Out(PixelLayout()),
            "g":        In(grey_stream()),       # the frame (in the fill domain)
            "request":  Out(1),                  # a pulse: send the next frame
            "enable":   In(1),
            "width":    In(range(self.MAX_WIDTH + 1)),
            "height":   In(range(1025)),
            "x0":       In(12),
            "y0":       In(12),
            "scale":    In(2),                   # 1 or 2 (0 is taken as 1)
            # The fill domain's own copies of the frame size.
            "fill_width":  In(range(self.MAX_WIDTH + 1)),
            "fill_height": In(range(1025)),
            "fill_start":  In(1),                # a pulse in the fill domain: a new frame
            # The palette's write port, in `palette_domain`.
            "pal_we":   In(1),
            "pal_addr": In(8),
            "pal_data": In(32 if indexed else 24),
            # Counters (frames and late in `sync`, restarts in the fill domain).
            "frames":   Out(16),                 # frames drawn whole
            "late":     Out(16),                 # lines drawn late
            "restarts": Out(16),                 # a frame's `first` arrived mid-frame
        })

    def elaborate(self, platform):
        m = Module()
        t = self.timing
        i, g = self.i, self.g
        fd = self._fill
        scale_m1 = Signal()
        m.d.comb += scale_m1.eq(self.scale == 2)

        # The palette is applied as lines are filled, so the line buffer holds colours and the
        # fast side only reads it.
        aw = self._aw
        if self.indexed:
            # Indices in the line buffer; the palette on the display side.
            m.submodules.lines = lines = BlockRAM(8, w_domain=fd, r_domain="sync",
                                                  depth=2 << aw)
            m.submodules.palette = pal = BlockRAM(32, w_domain=self._pal_domain,
                                                  r_domain="sync", depth=1024)
            m.d.comb += [pal.w_en.eq(self.pal_we), pal.w_addr.eq(self.pal_addr),
                         pal.w_data.eq(self.pal_data)]
        else:
            m.submodules.lines = lines = BlockRAM(24, w_domain=fd, r_domain="sync",
                                                  depth=2 << aw)
            m.submodules.palette = pal = Memory(shape=24, depth=256,
                                                init=[n * 0x010101 for n in range(256)])
            pw = pal.write_port(domain=self._pal_domain)
            pr = pal.read_port(domain=fd)
            m.d.comb += [pw.en.eq(self.pal_we), pw.addr.eq(self.pal_addr),
                         pw.data.eq(self.pal_data)]

        # --- Line counts across: filled (fill → display), shown (display → fill).
        filled = Signal(11)               # source lines in the buffer, this frame
        disp_line = Signal(11)            # the source line on show (or next to be)
        filled_g = Signal(11)
        disp_g = Signal(11)
        filled_d = Signal(11)     # a line's last pixel is written the cycle after it is taken
        m.d[fd] += [filled_d.eq(filled), filled_g.eq(_gray(filled_d))]
        m.d.sync += disp_g.eq(_gray(disp_line))
        filled_g_s = Signal(11)
        disp_g_f = Signal(11)
        m.submodules.filled_sync = FFSynchronizer(filled_g, filled_g_s, o_domain="sync")
        m.submodules.disp_sync = FFSynchronizer(disp_g, disp_g_f, o_domain=fd)
        filled_s = _from_gray(m, "sync", filled_g_s, "filled_s")
        disp_f = _from_gray(m, fd, disp_g_f, "disp_f")

        # --- The display side: where the raster is in the window.
        # The vertical bookkeeping is done once a line, in horizontal blanking: `step` is the
        # cycle after the strobe of a line's first blanking pixel, when the compares below
        # (registered from that pixel, which holds for at least two cycles) are ready. It
        # prepares `v_in`/`disp_line` for the line that follows.
        rs = self.raster
        line_end = i.valid & (i.x == rs.h_active)
        step = Signal()
        last_active = Signal()      # the line ending is the frame's last active line
        next_top = Signal()         # the line that follows is the window's first
        y0_prev = Signal(12)
        height_m1 = Signal(11)
        width_m1 = Signal(11)
        m.d.sync += [
            step.eq(line_end),
            y0_prev.eq(Mux(self.y0 == 0, rs.v_total - 1, self.y0 - 1)),
            height_m1.eq(self.height - 1),
            width_m1.eq(self.width - 1),
            last_active.eq(i.y == rs.v_active - 1),
            next_top.eq((i.y == y0_prev) & self.enable & (self.height != 0)),
        ]
        m.d.comb += self.request.eq(step & last_active & self.enable)

        v_in = Signal()
        v_rep = Signal()
        h_in = Signal()
        sx = Signal(range(self.MAX_WIDTH + 1))
        late_line = Signal()
        next_ready = Signal()
        first_ready = Signal()
        last_line = Signal()
        disp_next = Signal(12)
        m.d.sync += [
            disp_next.eq(disp_line + 1),
            next_ready.eq(filled_s > disp_next),
            first_ready.eq(filled_s != 0),
            last_line.eq(disp_line == height_m1),
        ]

        with m.If(step):
            with m.If(last_active):
                m.d.sync += [v_in.eq(0), disp_line.eq(0), v_rep.eq(0)]
                # A window reaching the raster's last line ends here.
                with m.If(v_in & last_line & (v_rep == scale_m1) & ~late_line):
                    m.d.sync += self.frames.eq(self.frames + 1)
            with m.Elif(~v_in & next_top):
                m.d.sync += [v_in.eq(1), disp_line.eq(0), v_rep.eq(0), late_line.eq(~first_ready)]
                with m.If(~first_ready):
                    m.d.sync += self.late.eq(self.late + 1)
            with m.Elif(v_in):
                with m.If(v_rep != scale_m1):
                    m.d.sync += v_rep.eq(v_rep + 1)
                with m.Elif(last_line):
                    m.d.sync += v_in.eq(0)
                    with m.If(~late_line):
                        m.d.sync += self.frames.eq(self.frames + 1)
                with m.Else():
                    m.d.sync += [disp_line.eq(disp_line + 1), v_rep.eq(0),
                                 late_line.eq(~next_ready)]
                    with m.If(~next_ready):
                        m.d.sync += self.late.eq(self.late + 1)

        # Horizontally: `sx` is the source pixel of the next strobe once in the window, `half`
        # set when that strobe repeats it (scale 2). The compares are registered between
        # strobes (at least two cycles apart, the raster's fields holding): `next_x0` says the
        # next pixel is the window's first, `sx_last` that `sx` is the line's last source pixel.
        half = Signal()
        x0_prev = Signal(12)
        next_x0 = Signal()
        sx_last = Signal()
        width_1 = Signal()
        m.d.sync += [
            x0_prev.eq(Mux(self.x0 == 0, rs.h_total - 1, self.x0 - 1)),
            next_x0.eq((i.x == x0_prev) & (self.width != 0)),
            sx_last.eq(sx == width_m1),
            width_1.eq(self.width == 1),
        ]
        enter = ~h_in & next_x0
        cur_in = i.de & (h_in | enter)
        cur_sx = Mux(h_in, sx, 0)
        cur_last = Mux(h_in, sx_last, width_1)
        with m.If(i.valid):
            with m.If(~i.de):
                m.d.sync += [h_in.eq(0), half.eq(0)]
            with m.Elif(cur_in):
                with m.If(scale_m1 & ~Mux(h_in, half, 0)):
                    m.d.sync += [h_in.eq(1), half.eq(1), sx.eq(cur_sx)]
                with m.Else():
                    m.d.sync += [h_in.eq(~cur_last), half.eq(0), sx.eq(cur_sx + 1)]
        m.d.comb += lines.r_addr.eq(Cat(cur_sx[:aw], disp_line[0]))
        in_win = cur_in & v_in

        # --- The fill side: source lines into the buffer, up to one ahead of the display.
        fill_x = Signal(range(self.MAX_WIDTH + 1))
        fill_on = Signal()
        # Line n goes in slot n % 2: it may be filled once line n − 2 is no longer shown.
        room = Signal()
        m.d[fd] += room.eq(fill_on & (filled < self.fill_height) & (filled <= disp_f + 1))
        px = g.payload
        # A pixel taken looks up its colour, which is written a cycle later.
        wr_en = Signal()
        wr_addr = Signal(aw + 1)
        wr_en_d = Signal()
        wr_addr_d = Signal(aw + 1)
        m.d[fd] += [wr_en_d.eq(wr_en), wr_addr_d.eq(wr_addr)]
        m.d.comb += [lines.w_en.eq(wr_en_d), lines.w_addr.eq(wr_addr_d)]
        if self.indexed:
            value_d = Signal(8)
            m.d[fd] += value_d.eq(px.value)
            m.d.comb += lines.w_data.eq(value_d)
        else:
            m.d.comb += [pr.addr.eq(px.value), lines.w_data.eq(pr.data)]
        with m.If(self.fill_start):
            m.d[fd] += [fill_on.eq(0), filled.eq(0), room.eq(0)]
        # Before a frame's `first`, pixels are discarded; a `first` is taken at any time.
        m.d.comb += g.ready.eq(~self.fill_start & (px.first | ~fill_on | room))
        with m.If(g.valid & g.ready):
            with m.If(px.first):
                with m.If(fill_on & (filled != self.fill_height)):
                    m.d[fd] += self.restarts.eq(self.restarts + 1)
                m.d[fd] += [fill_on.eq(1), filled.eq(0), fill_x.eq(1), room.eq(0)]
                m.d.comb += [wr_en.eq(1), wr_addr.eq(0)]
                with m.If(self.fill_width == 1):
                    m.d[fd] += [fill_x.eq(0), filled.eq(1)]
            with m.Elif(fill_on):
                m.d.comb += [wr_en.eq(1), wr_addr.eq(Cat(fill_x[:aw], filled[0]))]
                with m.If(fill_x == self.fill_width - 1):
                    m.d[fd] += [fill_x.eq(0), filled.eq(filled + 1), room.eq(0)]
                with m.Else():
                    m.d[fd] += fill_x.eq(fill_x + 1)

        if self.indexed:
            self._blend(m, lines, pal, in_win, late_line)
            return m

        # --- Output: line buffer, register, colour.
        pipe = [Signal(PixelLayout(), name=f"s{n}") for n in range(2)]
        win = [Signal(name=f"win{n}") for n in range(2)]
        late = [Signal(name=f"late{n}") for n in range(2)]
        m.d.sync += [pipe[0].eq(i), win[0].eq(in_win), late[0].eq(late_line),
                     pipe[1].eq(pipe[0]), win[1].eq(win[0]), late[1].eq(late[0])]
        rgb = lines.r_data                    # registered in the RAM: two cycles
        m.d.sync += self.o.eq(pipe[1])
        with m.If(win[1]):
            with m.If(late[1]):
                r, gg, b = self.LATE_COLOUR
                m.d.sync += [self.o.r.eq(r), self.o.g.eq(gg), self.o.b.eq(b)]
            with m.Else():
                m.d.sync += [self.o.r.eq(rgb[16:]), self.o.g.eq(rgb[8:16]), self.o.b.eq(rgb[:8])]
        return m

    def _blend(self, m, lines, pal, in_win, late_line):
        """Line buffer (2 cycles), palette (2), then `under + (colour − under)·α / 256` per
        channel over four: the difference, the product (two, in the DSP's registers), the
        sum."""
        n = 4
        pipe = [Signal(PixelLayout(), name=f"s{k}") for k in range(n)]
        draw = [Signal(name=f"draw{k}") for k in range(n)]
        m.d.sync += [pipe[0].eq(self.i), draw[0].eq(in_win & ~late_line)]
        for k in range(1, n):
            m.d.sync += [pipe[k].eq(pipe[k - 1]), draw[k].eq(draw[k - 1])]
        m.d.comb += pal.r_addr.eq(lines.r_data)
        argb = pal.r_data                         # with pipe[3], draw[3]
        under = pipe[n - 1]
        alpha = argb[24:32]
        a = Signal(9)
        m.d.sync += a.eq(Mux(draw[n - 1], alpha + alpha[7], 0))   # 0..256
        chans = (("r", 16), ("g", 8), ("b", 0))
        diff = {c: Signal(signed(9), name=f"d_{c}") for c, _ in chans}
        for c, lsb in chans:
            m.d.sync += diff[c].eq(argb[lsb:lsb + 8] - getattr(under, c))
        p5, p6, p7 = (Signal(PixelLayout(), name=f"u{k}") for k in (5, 6, 7))
        m.d.sync += [p5.eq(under), p6.eq(p5), p7.eq(p6)]
        prod = {}
        for c, _ in chans:
            mul = m.submodules[f"mul_{c}"] = Multiplier(9, 10)
            m.d.comb += [mul.a.eq(diff[c]), mul.b.eq(a)]
            prod[c] = mul.p
        m.d.sync += self.o.eq(p7)
        for c, _ in chans:
            m.d.sync += getattr(self.o, c).eq(getattr(p7, c) + (prod[c] >> 8))
