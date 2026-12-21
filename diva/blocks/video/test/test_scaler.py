"""The scaled compositor against a model of its fixed-point arithmetic."""

import pytest
from amaranth import *
from amaranth.sim import Simulator

from diva.blocks.display.timing import VideoTiming, TimingGenerator
from diva.blocks.video.scaler import ScaledCompositor, COEFFS, keys_coefficients, ONE

TIMING = VideoTiming("small", 1e6, 32, 2, 2, 4, 20, 1, 1, 2)


def test_coefficients():
    t = keys_coefficients()
    assert all(sum(c) == ONE for c in t)
    assert t[0] == [0, ONE, 0, 0]
    assert t[32] == t[32][::-1]                 # half way: symmetric


def axis(start, step, n, size, smooth):
    """Per output sample: (the 4 source taps, clamped; their coefficients)."""
    out = []
    for k in range(n):
        pos = start + k * step
        s = max(-1, min(size - 1, pos >> 16))
        phase = (pos >> 10) & 63 if smooth else 0
        taps = [max(0, min(size - 1, s - 1 + t)) for t in range(4)]
        out.append((taps, COEFFS[phase]))
    return out


def clamp8(acc):
    return max(0, min(255, (acc + ONE // 2) >> 8))


def model(src, out_w, out_h, h_start, h_step, v_start, v_step, smooth):
    H, W = len(src), len(src[0])
    inter = []
    for taps, c in axis(v_start, v_step, out_h, H, smooth):
        inter.append([clamp8(sum(c[k] * src[taps[k]][x] for k in range(4))) for x in range(W)])
    frame = []
    for line in inter:
        frame.append([clamp8(sum(c[k] * line[taps[k]] for k in range(4)))
                      for taps, c in axis(h_start, h_step, out_w, W, smooth)])
    return frame


def params(W, H, out_w, out_h, smooth, crop_top=0):
    """Steps and starts for a W x H source drawn out_w x out_h (sample centres aligned);
    `crop_top` output lines cut off the top (a fill)."""
    def one(size, out, crop=0):
        step = round(size * 65536 / out)
        start = (step - 65536) // 2 + crop * step
        if not smooth:
            start += 32768                       # round to the nearest source pixel
        return start, step
    h_start, h_step = one(W, out_w)
    v_start, v_step = one(H, out_h + 2 * crop_top, crop_top)
    return h_start, h_step, v_start, v_step


class Raster(Elaboratable):
    def __init__(self):
        self.gen = TimingGenerator(TIMING)
        self.comp = ScaledCompositor(TIMING, palette_domain="sync", fill_domain="fill")

    def elaborate(self, platform):
        m = Module()
        m.domains.fill = ClockDomain("fill")
        m.submodules.gen = self.gen
        m.submodules.comp = self.comp
        phase = Signal(range(5))
        m.d.sync += phase.eq(Mux(phase == 4, 0, phase + 1))
        m.d.comb += self.gen.ce.eq((phase == 0) | (phase == 2))   # 2 pixels in 5 cycles
        m.d.sync += self.comp.i.eq(self.gen.out)
        # The request across to the fill domain (the pipeline's toggle, simplified).
        req, req_f, req_p = Signal(), Signal(), Signal()
        with m.If(self.comp.request):
            m.d.sync += req.eq(~req)
        m.d.fill += [req_f.eq(req), req_p.eq(req_f)]
        m.d.comb += self.comp.fill_start.eq(req_f ^ req_p)
        self.req_pulse = req_f ^ req_p
        return m


def src_value(x, y):
    return (x * 37 + y * 91 + (x * y) % 7 * 23) & 0xff


CASES = {
    # name: (W, H, out_w, out_h, x0, y0, smooth, crop_top)
    "up-2.5":   (6, 4, 15, 10, 5, 3, 1, 0),
    "down":     (12, 9, 9, 7, 3, 2, 1, 0),
    "nearest":  (6, 4, 15, 10, 5, 3, 0, 0),
    "fill":     (8, 5, 24, 13, 4, 0, 1, 1),
    "same":     (10, 6, 10, 6, 0, 13, 1, 0),
    "fill-deep": (8, 12, 24, 10, 4, 0, 1, 15),      # the frame sent from line 3
}


@pytest.mark.parametrize("case", CASES)
def test_scaler(case):
    W, H, out_w, out_h, X0, Y0, smooth, crop = CASES[case]
    h_start, h_step, v_start, v_step = params(W, H, out_w, out_h, smooth, crop)
    src = [[src_value(x, y) for x in range(W)] for y in range(H)]
    want = model(src, out_w, out_h, h_start, h_step, v_start, v_step, smooth)
    skip = max(0, (v_start >> 16) - 1)                # lines above the first tap: not sent

    dut = Raster()
    c = dut.comp
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    sim.add_clock(1.37e-6, domain="fill")
    frames_out = []

    async def source(ctx):
        g = c.g
        while True:
            await ctx.tick("fill").until(dut.req_pulse)
            for n in range(skip * W, W * H):
                ctx.set(g.payload, {"value": src[n // W][n % W], "first": n == skip * W,
                                    "last": n == W * H - 1})
                ctx.set(g.valid, 1)
                while True:
                    _, _, ready = await ctx.tick("fill").sample(g.ready)
                    if ready:
                        break
            ctx.set(g.valid, 0)
    sim.add_testbench(source, background=True)

    async def sink(ctx):
        cur = {}
        async for _, _, o in ctx.tick().sample(c.o):
            if o.valid and o.de:
                cur[(o.x, o.y)] = (o.r, o.g, o.b)
                if o.x == TIMING.h_active - 1 and o.y == TIMING.v_active - 1:
                    frames_out.append(cur)
                    cur = {}
    sim.add_process(sink)

    async def tb(ctx):
        for v in range(256):                     # a palette that keeps the grey readable
            ctx.set(c.pal_we, 1)
            ctx.set(c.pal_addr, v)
            ctx.set(c.pal_data, v << 16 | (255 - v) << 8 | 7)
            await ctx.tick()
        ctx.set(c.pal_we, 0)
        for name, v in (("enable", 1), ("out_w", out_w), ("out_h", out_h), ("x0", X0),
                        ("y0", Y0), ("h_start", h_start), ("h_step", h_step),
                        ("smooth", smooth), ("fill_width", W), ("fill_height", H),
                        ("fill_out_h", out_h), ("v_start", v_start), ("v_step", v_step),
                        ("fill_smooth", smooth), ("fill_first", skip)):
            ctx.set(getattr(c, name), v)
        frame = TIMING.h_total * TIMING.v_total * 5 // 2
        await ctx.tick().repeat(frame + 50)
        late, frames = ctx.get(c.late), ctx.get(c.frames)
        await ctx.tick().repeat(3 * frame)
        assert ctx.get(c.late) == late
        assert ctx.get(c.frames) - frames == 3
        assert ctx.get(c.restarts) == 0
    sim.add_testbench(tb)
    sim.run()

    assert len(frames_out) >= 3
    for f in frames_out[1:]:
        for (x, y), rgb in f.items():
            inside = X0 <= x < X0 + out_w and Y0 <= y < Y0 + out_h
            if inside:
                v = want[y - Y0][x - X0]
                expect = (v, 255 - v, 7)
            else:
                expect = (0, 0, 0)
            assert rgb == expect, (case, x, y, rgb, expect)
