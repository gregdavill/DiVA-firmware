"""Tone mapping and composition into the raster."""

import pytest
from amaranth import *
from amaranth.sim import Simulator

from diva.blocks.display.timing import VideoTiming, TimingGenerator
from diva.blocks.video.display import ToneMap, Compositor


def tonemap_model(raw, lo, gain, lut):
    q = ((raw - lo) * gain) >> ToneMap.GAIN_SHIFT
    return lut[max(0, min(1023, q))]


def test_tonemap():
    """Settings and the LUT change only at a frame's first pixel after a commit."""
    dut = ToneMap()
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    lut = [n >> 2 for n in range(1024)]
    inv = [255 - (n >> 2) for n in range(1024)]
    raws = [0, 999, 1000, 1001, 1500, 5000, 30000, 65535, 2000, 1234]
    got = []

    async def sink(ctx):
        async for _, _, v, d in ctx.tick().sample(dut.o_valid, dut.o_data):
            if v:
                got.append((d.value, d.first, d.last))
    sim.add_process(sink)

    async def frame(ctx, first=True):
        for n, r in enumerate(raws):
            ctx.set(dut.i.payload, {"value": r, "first": first and n == 0,
                                    "last": n == len(raws) - 1})
            ctx.set(dut.i.valid, 1)
            await ctx.tick()
        ctx.set(dut.i.valid, 0)
        await ctx.tick().repeat(8)

    async def commit(ctx, swap=0):
        ctx.set(dut.commit, 1)
        ctx.set(dut.swap, swap)
        await ctx.tick()
        ctx.set(dut.commit, 0)
        await ctx.tick().repeat(4)
        assert ctx.get(dut.pending)

    async def tb(ctx):
        ctx.set(dut.space, 100)
        ctx.set(dut.lo, 1000)
        ctx.set(dut.gain, 1 << 12)
        await commit(ctx)
        await frame(ctx)                     # 1: taken at its first
        await ctx.tick().repeat(4)
        assert not ctx.get(dut.pending)
        ctx.set(dut.lo, 1000)
        ctx.set(dut.gain, 300)
        await commit(ctx)
        await frame(ctx, first=False)        # 2: no first, still the old settings
        await frame(ctx)                     # 3: the new ones
        # A LUT written meanwhile goes to the other bank: shown after a swap, from a first.
        for n in range(1024):
            ctx.set(dut.lut_we, 1)
            ctx.set(dut.lut_addr, n)
            ctx.set(dut.lut_data, inv[n])
            await ctx.tick()
        ctx.set(dut.lut_we, 0)
        await frame(ctx)                     # 4: not swapped yet
        await commit(ctx, swap=1)
        await frame(ctx)                     # 5: inverted
        await ctx.tick().repeat(4)
        assert ctx.get(dut.bank) == 1 and not ctx.get(dut.pending)
        # No room downstream: nothing is taken.
        ctx.set(dut.space, ToneMap.LATENCY + 2)
        ctx.set(dut.i.valid, 1)
        assert not ctx.get(dut.i.ready)
    sim.add_testbench(tb)
    sim.run()

    def expect(lo, gain, table, first=True):
        return [(tonemap_model(r, lo, gain, table), int(first and n == 0),
                 int(n == len(raws) - 1)) for n, r in enumerate(raws)]
    want = (expect(1000, 1 << 12, lut) + expect(1000, 1 << 12, lut, first=False)
            + expect(1000, 300, lut) + expect(1000, 300, lut) + expect(1000, 300, inv))
    assert got == want


TIMING = VideoTiming("small", 1e6, 24, 2, 2, 4, 16, 1, 1, 2)


class Raster(Elaboratable):
    def __init__(self, bg=None, **kwargs):
        self.gen = TimingGenerator(TIMING)
        self.comp = Compositor(TIMING, palette_domain="sync", fill_domain="sync", **kwargs)
        self.bg = bg

    def elaborate(self, platform):
        m = Module()
        m.submodules.gen = self.gen
        m.submodules.comp = self.comp
        phase = Signal(range(5))
        m.d.sync += phase.eq(Mux(phase == 4, 0, phase + 1))
        m.d.comb += self.gen.ce.eq((phase == 0) | (phase == 2))   # 2 pixels in 5 cycles
        m.d.sync += self.comp.i.eq(self.gen.out)    # a stage, as ColourBars adds (valid too)
        if self.bg:
            m.d.sync += [self.comp.i.r.eq(self.bg[0]), self.comp.i.g.eq(self.bg[1]),
                         self.comp.i.b.eq(self.bg[2])]
        c = self.comp
        m.d.comb += [c.fill_start.eq(c.request), c.fill_width.eq(c.width),
                     c.fill_height.eq(c.height)]
        return m


def value(sx, sy):
    return (sy * 16 + sx + 1) & 0xff


def argb(v):
    return ((v * 37) & 0xff) << 24 | v << 16 | (255 - v) << 8 | (v ^ 0x55)


def blend(v, under):
    c = argb(v)
    a = c >> 24
    a += a >> 7
    fg = ((c >> 16) & 0xff, (c >> 8) & 0xff, c & 0xff)
    return tuple(u + (((f - u) * a) >> 8) for f, u in zip(fg, under))


@pytest.mark.parametrize("scale,indexed,place", [(1, False, None), (2, False, None),
                                                 (1, True, None), (1, True, "origin"),
                                                 (2, False, "origin"), (1, True, "bottom"),
                                                 (2, False, "bottom")])
def test_compositor(scale, indexed, place):
    W, H, X0, Y0 = 8, 6, 4, 2
    if place == "origin":
        X0, Y0 = 0, 0
    elif place == "bottom":            # the window's last line is the raster's
        X0, Y0 = 24 - W * scale, TIMING.v_active - H * scale
    BG = (10, 200, 77)
    dut = Raster(bg=BG if indexed else None, indexed=indexed)
    c = dut.comp
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    frames_out = []

    async def source(ctx):
        g = c.g
        while True:
            await ctx.tick().until(c.request)
            for n in range(W * H):
                ctx.set(g.payload, {"value": value(n % W, n // W), "first": n == 0,
                                    "last": n == W * H - 1})
                ctx.set(g.valid, 1)
                while True:
                    _, _, ready = await ctx.tick().sample(g.ready)
                    if ready:
                        break
            ctx.set(g.valid, 0)
    sim.add_testbench(source, background=True)

    async def sink(ctx):
        cur = {}
        async for _, _, o in ctx.tick().sample(c.o):
            if o.valid and o.de:
                cur[(o.x, o.y)] = (o.r, o.g, o.b) if indexed else o.r
                if o.x == TIMING.h_active - 1 and o.y == TIMING.v_active - 1:
                    frames_out.append(cur)
                    cur = {}
    sim.add_process(sink)

    async def tb(ctx):
        if indexed:
            for v in range(256):
                ctx.set(c.pal_we, 1)
                ctx.set(c.pal_addr, v)
                ctx.set(c.pal_data, argb(v))
                await ctx.tick()
            ctx.set(c.pal_we, 0)
        ctx.set(c.enable, 1)
        ctx.set(c.width, W)
        ctx.set(c.height, H)
        ctx.set(c.x0, X0)
        ctx.set(c.y0, Y0)
        ctx.set(c.scale, scale)
        frame = TIMING.h_total * TIMING.v_total * 5 // 2
        await ctx.tick().repeat(frame + 50)
        late = ctx.get(c.late)        # the first frame: nothing had been requested yet
        frames = ctx.get(c.frames)
        await ctx.tick().repeat(3 * frame)
        assert ctx.get(c.late) == late
        assert ctx.get(c.frames) - frames == 3
        assert ctx.get(c.restarts) == 0
    sim.add_testbench(tb)
    sim.run()

    # The first frame is drawn before any was sent (late, magenta); the later ones are whole.
    assert len(frames_out) >= 3
    for f in frames_out[1:]:
        for (x, y), r in f.items():
            inside = X0 <= x < X0 + W * scale and Y0 <= y < Y0 + H * scale
            if indexed:
                want = blend(value(x - X0, y - Y0), BG) if inside else BG
            else:
                want = value((x - X0) // scale, (y - Y0) // scale) if inside else 0
            assert r == want, (x, y, r, want)
