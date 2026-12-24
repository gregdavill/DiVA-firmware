"""The whole video pipeline across its four clock domains: the pattern through a burst memory
into the raster, checked against the pipeline's counters and pixel by pixel."""

import random

import pytest
from amaranth import *
from amaranth.sim import Simulator

from diva.blocks.display.timing import VideoTiming, TimingGenerator
from diva.blocks.video.pipeline import VideoPipeline, FRAME_BASE, FRAME_STRIDE, OVERLAY_BASE
from diva.soc.memory_map import memory_map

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


def _register(video, name):
    """A register by its name in the memory map: its peripheral's bus, its offset, its fields."""
    for p in memory_map().peripherals.values():
        for r in p.registers.values():
            if r.name == name:
                return video.peripherals[p.name].csr, r.address - p.base, r.fields
    raise KeyError(name)


async def csr_write(ctx, video, name, **values):
    """Write a register over its peripheral's CSR bus, a byte a cycle."""
    bus, offset, fields = _register(video, name)
    word = sum((v & fields[f].mask) << fields[f].lsb for f, v in values.items())
    ctx.set(bus.w_stb, 1)
    for n in range(4):
        ctx.set(bus.addr, offset + n)
        ctx.set(bus.w_data, word >> (8 * n) & 0xFF)
        await ctx.tick()
    ctx.set(bus.w_stb, 0)
    await ctx.tick()


async def csr_read(ctx, video, name):
    """Read a register's fields the same way."""
    bus, offset, fields = _register(video, name)
    word = 0
    ctx.set(bus.r_stb, 1)
    for n in range(4):
        ctx.set(bus.addr, offset + n)
        await ctx.tick()
        word |= ctx.get(bus.r_data) << (8 * n)
    ctx.set(bus.r_stb, 0)
    return {f.name: word >> f.lsb & f.mask for f in fields.values()}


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
        async def write(name, **fields):
            await csr_write(ctx, v, name, **fields)

        async def read(name):
            return await csr_read(ctx, v, name)

        await write("VideoSize", width=W, height=H)
        await write("VideoWindow", x0=X0, y0=Y0)
        # Whole multiples, nearest pixel: the start rounds (half a step on, less half a pixel).
        step = 65536 // scale
        start = (step - 65536) // 2 + 32768
        await write("ScaleOut", out_w=W * scale, out_h=H * scale)
        await write("ScaleHStep", step=step)
        await write("ScaleVStep", step=step)
        await write("ScaleHStart", start=start)
        await write("ScaleVStart", start=start)
        await write("VideoCtrl", smooth=0)
        await write("ToneRange", lo=0, gain=64)
        await write("HistCtrl", lo=0, shift=8)
        await write("VideoPatternPeriod",
                    cycles=int(frame_s * 72e6 * 1.1))       # the camera a bit slower
        # A palette entry written from `sync`: row 2 drawn red.
        await write("VideoPalette", addr=2, rgb=0xFF0000)
        await write("OverlayPalAddr", addr=min(OV_PALETTE))
        for _, argb in sorted(OV_PALETTE.items()):          # (the address moves on by itself)
            await write("OverlayPalData", argb=argb)
        await write("OverlaySize", width=OW, height=OH)
        await write("OverlayPos", x0=OX0, y0=OY0)
        await write("OverlayCtrl", enable=1)
        await write("VideoCtrl", smooth=0, enable=1)
        await ctx.delay(10 * frame_s)
        for name in ("VideoIngest", "VideoWrite", "VideoRead", "VideoShow", "VideoRestarts",
                     "HistFrames", "HistRange", "HistPeak", "OverlayStatus"):
            for field, value in (await read(name)).items():
                counts[f"{name}.{field}"] = value
        # The histogram (shift 8): bin y holds the W pixels of row y.
        bins = []
        for n in range(8):
            await write("HistIndex", index=n)
            await ctx.tick().repeat(3)
            bins.append((await read("HistCount"))["count"])
        counts["bins"] = bins
        # A tone change (with a bank swap) is pending until the next frame's start.
        counts["pending_before"] = (await read("ToneStatus"))["pending"]
        await write("ToneCtrl", swap=1)
        await ctx.tick().repeat(8)
        counts["pending_after"] = (await read("ToneStatus"))["pending"]
        await ctx.delay(2 * frame_s)
        counts["later"] = await read("ToneStatus")
    sim.add_testbench(tb)
    sim.run()

    assert counts["VideoIngest.bad"] == 0 and counts["VideoWrite.dropped"] == 0
    assert counts["VideoWrite.written"] >= 7
    assert counts["VideoRead.abandoned"] == 0 and counts["VideoRestarts.restarts"] == 0
    assert counts["VideoShow.shown"] >= 7
    # Late lines only in the frames drawn before the first frame was written.
    assert counts["VideoShow.late"] <= 3 * H * scale         # (output lines, as the scaler counts)
    assert all(FRAME_BASE <= a < FRAME_BASE + 3 * FRAME_STRIDE for a in mem)
    assert counts["HistFrames.frames"] >= 7 and counts["HistFrames.missed"] == 0
    assert (counts["HistRange.min"], counts["HistRange.max"]) == (0, (H - 1) << 8 | (W - 1))
    assert counts["HistPeak.index"] == W * H - 1
    assert counts["bins"] == [W] * H + [0] * (8 - H)

    assert counts["OverlayStatus.frames"] >= 8 and counts["OverlayStatus.late"] <= OH
    assert (counts["pending_before"], counts["pending_after"]) == (0, 1)
    assert counts["later"] == {"pending": 0, "bank": 1}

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
