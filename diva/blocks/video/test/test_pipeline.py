"""The whole video pipeline across its four clock domains: the pattern through a burst memory
into the raster, checked against the pipeline's counters and pixel by pixel."""

import random

import pytest
from amaranth import *
from amaranth.sim import Simulator

from diva.blocks.display.timing import VideoTiming, TimingGenerator
from diva.blocks.video.pipeline import VideoPipeline, FRAME_BASE, FRAME_STRIDE, OVERLAY_BASE

TIMING = VideoTiming("small", 1e6, 32, 2, 2, 4, 20, 1, 1, 2)
W, H = 8, 6
# The overlay: OW × OH at (OX0, OY0), index (x + y) % 3: transparent, green, half blue.
OW, OH, OX0, OY0 = 6, 4, 0, 0
OV_PALETTE = {0: 0x00000000, 1: 0xFF00FF00, 2: 0x800000FF}


def ov_index(x, y):
    return (x + y) % 3


def ov_blend(idx, under):
    c = OV_PALETTE[idx]
    a = c >> 24
    a += a >> 7
    fg = ((c >> 16) & 0xff, (c >> 8) & 0xff, c & 0xff)
    return tuple(u + (((f - u) * a) >> 8) for f, u in zip(fg, under))


class Harness(Elaboratable):
    def __init__(self):
        self.video = VideoPipeline(TIMING)

    def elaborate(self, platform):
        m = Module()
        for d in ("hr", "sclk", "boson"):
            m.domains += ClockDomain(d)
        m.submodules.video = v = self.video
        m.submodules.gen = gen = DomainRenamer("sclk")(TimingGenerator(TIMING))
        ring = Signal(5, init=0b00101)
        m.d.sclk += ring.eq(ring.rotate_right(1))
        m.d.comb += gen.ce.eq(ring[0])
        m.d.comb += v.raster_i.eq(gen.out)
        return m


def memory(bus, mem, rng):
    async def proc(ctx):
        while True:
            ack = ctx.get(bus.cyc) and ctx.get(bus.stb) and rng.random() < 0.8
            if ack:
                adr = ctx.get(bus.adr)
                if ctx.get(bus.we):
                    mem[adr] = ctx.get(bus.dat_w)
                ctx.set(bus.dat_r, mem.get(adr, 0xDEADBEEF))
            ctx.set(bus.ack, ack)
            await ctx.tick("hr")
    return proc


@pytest.mark.parametrize("scale", [1, 2])
def test_pipeline(scale):
    dut = Harness()
    v = dut.video
    sim = Simulator(dut)
    sim.add_clock(1 / 60e6, domain="sync")
    sim.add_clock(1 / 72e6, domain="hr")
    sim.add_clock(1 / 185.625e6, domain="sclk")
    sim.add_clock(1 / 27e6, domain="boson")
    mem = {}
    rng = random.Random(7)
    sim.add_testbench(memory(v.write_bus, mem, rng), background=True)
    sim.add_testbench(memory(v.read_bus, mem, rng), background=True)
    plane = [ov_index(n % OW, n // OW) for n in range(OW * OH)] + [0] * 3
    ov_mem = {OVERLAY_BASE + n // 4: sum(plane[n + k] << (8 * k) for k in range(4))
              for n in range(0, OW * OH, 4)}
    sim.add_testbench(memory(v.overlay_bus, ov_mem, rng), background=True)

    frames = []

    async def sink(ctx):
        cur = {}
        async for _, _, o in ctx.tick("sclk").sample(v.raster_o):
            if o.valid and o.de:
                cur[(o.x, o.y)] = (o.r, o.g, o.b)
                if o.x == TIMING.h_active - 1 and o.y == TIMING.v_active - 1:
                    frames.append(cur)
                    cur = {}
    sim.add_process(sink)

    X0, Y0 = 4, 3
    frame_s = TIMING.h_total * TIMING.v_total / (185.625e6 / 2.5)
    counts = {}

    async def tb(ctx):
        c = v.ctrl
        ctx.set(c.width, W)
        ctx.set(c.height, H)
        ctx.set(c.x0, X0)
        ctx.set(c.y0, Y0)
        # Whole multiples, nearest pixel: the start rounds (half a step on, less half a pixel).
        step = 65536 // scale
        ctx.set(c.out_w, W * scale)
        ctx.set(c.out_h, H * scale)
        ctx.set(c.h_step, step)
        ctx.set(c.v_step, step)
        ctx.set(c.h_start, (step - 65536) // 2 + 32768)
        ctx.set(c.v_start, (step - 65536) // 2 + 32768)
        ctx.set(c.smooth, 0)
        ctx.set(c.gain, 64)
        ctx.set(c.hist_shift, 8)
        ctx.set(c.frame_cycles, int(frame_s * 72e6 * 1.1))  # the camera a bit slower
        await ctx.tick().repeat(10)
        # A palette entry written from `sync`: row 2 drawn red.
        ctx.set(c.pal_we, 1)
        ctx.set(c.pal_addr, 2)
        ctx.set(c.pal_data, 0xFF0000)
        await ctx.tick()
        ctx.set(c.pal_we, 0)
        for idx, argb in OV_PALETTE.items():
            ctx.set(c.ov_pal_we, 1)
            ctx.set(c.ov_pal_addr, idx)
            ctx.set(c.ov_pal_data, argb)
            await ctx.tick()
        ctx.set(c.ov_pal_we, 0)
        ctx.set(c.ov_width, OW)
        ctx.set(c.ov_height, OH)
        ctx.set(c.ov_x0, OX0)
        ctx.set(c.ov_y0, OY0)
        ctx.set(c.ov_enable, 1)
        ctx.set(c.enable, 1)
        await ctx.delay(10 * frame_s)
        for name in ("ingest_good", "ingest_bad", "written", "dropped", "read_frames",
                     "abandoned", "shown", "late", "restarts", "hist_frames", "hist_missed",
                     "hist_min", "hist_max", "hist_max_at", "ov_frames", "ov_late"):
            counts[name] = ctx.get(getattr(c, name))
        # The histogram (shift 8): bin y holds the W pixels of row y.
        bins = []
        for n in range(8):
            ctx.set(c.hist_addr, n)
            await ctx.tick().repeat(3)
            bins.append(ctx.get(c.hist_count))
        counts["bins"] = bins
        # A tone change (with a bank swap) is pending until the next frame's start.
        counts["pending_before"] = ctx.get(c.tone_pending)
        ctx.set(c.tone_swap, 1)
        ctx.set(c.tone_commit, 1)
        await ctx.tick()
        ctx.set(c.tone_commit, 0)
        await ctx.tick().repeat(8)
        counts["pending_after"] = ctx.get(c.tone_pending)
        await ctx.delay(2 * frame_s)
        counts["pending_later"] = ctx.get(c.tone_pending)
        counts["bank"] = ctx.get(c.tone_bank)
    sim.add_testbench(tb)
    sim.run()

    assert counts["ingest_bad"] == 0 and counts["dropped"] == 0
    assert counts["written"] >= 7
    assert counts["abandoned"] == 0 and counts["restarts"] == 0
    assert counts["shown"] >= 7
    # Late lines only in the frames drawn before the first frame was written.
    assert counts["late"] <= 3 * H * scale         # (output lines, as the scaler counts)
    assert all(FRAME_BASE <= a < FRAME_BASE + 3 * FRAME_STRIDE for a in mem)
    assert counts["hist_frames"] >= 7 and counts["hist_missed"] == 0
    assert (counts["hist_min"], counts["hist_max"]) == (0, (H - 1) << 8 | (W - 1))
    assert counts["hist_max_at"] == W * H - 1
    assert counts["bins"] == [W] * H + [0] * (8 - H)

    assert counts["ov_frames"] >= 8 and counts["ov_late"] <= OH
    assert (counts["pending_before"], counts["pending_after"]) == (0, 1)
    assert (counts["pending_later"], counts["bank"]) == (0, 1)

    def picture(x, y):
        if X0 <= x < X0 + W * scale and Y0 <= y < Y0 + H * scale:
            row = (y - Y0) // scale                 # x/y pattern, gain 64: grey = y
            return (0xFF, 0, 0) if row == 2 else (row, row, row)
        return (0, 0, 0)                            # the raster's own colour (none here)

    def want(x, y):
        if OX0 <= x < OX0 + OW and OY0 <= y < OY0 + OH:
            return ov_blend(ov_index(x - OX0, y - OY0), picture(x, y))
        return picture(x, y)
    good = [f for f in frames if all(f[k] == want(*k) for k in f)]
    assert len(good) >= 6 and frames[-1] in good
