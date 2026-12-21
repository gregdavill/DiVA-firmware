"""The camera side: BosonRx from pin waveforms, RawPattern, and FrameMonitor watching them."""

from amaranth import *
from amaranth.lib import wiring
from amaranth.sim import Simulator

from diva.blocks.video.boson import BosonRx
from diva.blocks.video.monitor import FrameMonitor
from diva.blocks.video.pattern import RawPattern


class Watched(Elaboratable):
    """A source, a monitor on its output, and a sink that is ready unless told otherwise."""
    def __init__(self, source):
        self.source = source
        self.monitor = FrameMonitor(max_pixels=4096)
        self.stall = Signal()

    def elaborate(self, platform):
        m = Module()
        m.submodules.source = self.source
        m.submodules.monitor = mon = self.monitor
        o = self.source.o
        m.d.comb += [
            o.ready.eq(~self.stall),
            mon.valid.eq(o.valid), mon.ready.eq(o.ready),
            mon.first.eq(o.payload.first), mon.last.eq(o.payload.last),
        ]
        return m


def collect(ctx, o, out):
    """Process body: append (value, first, last) for each transfer."""
    async def proc(ctx):
        async for _, _, valid, ready, value, first, last in ctx.tick().sample(
                o.valid, o.ready, o.payload.value, o.payload.first, o.payload.last):
            if valid and ready:
                out.append((value, first, last))
    return proc


def test_pattern_frames_are_exact():
    dut = Watched(RawPattern())
    p, mon = dut.source, dut.monitor
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    got = []
    sim.add_process(collect(None, p.o, got))

    async def tb(ctx):
        ctx.set(p.width, 8)
        ctx.set(p.height, 4)
        ctx.set(p.frame_cycles, 200)
        ctx.set(p.pixel_cycles, 2)
        ctx.set(mon.total, 32)
        ctx.set(p.enable, 1)
        await ctx.tick().repeat(700)
        assert ctx.get(mon.good) == 4 and ctx.get(mon.bad) == 0 and ctx.get(mon.stray) == 0
        assert ctx.get(p.skipped) == 0
    sim.add_testbench(tb)
    sim.run()
    frame = [((y << 8) | x, int(x == 0 and y == 0), int(x == 7 and y == 3))
             for y in range(4) for x in range(8)]
    assert got[:96] == frame * 3


def test_boson_rx():
    dut = Watched(BosonRx(max_pixels=4096))
    rx, mon = dut.source, dut.monitor
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    got = []
    sim.add_process(collect(None, rx.o, got))
    W, H = 6, 3

    async def tb(ctx):
        ctx.set(rx.width, W)
        ctx.set(rx.height, H)
        ctx.set(mon.total, W * H)

        async def frame(pixels, stall_at=None):
            ctx.set(rx.vsync, 1)
            await ctx.tick().repeat(3)
            ctx.set(rx.vsync, 0)
            await ctx.tick().repeat(3)
            for n in range(pixels):
                ctx.set(rx.data, 0x1000 + n)
                ctx.set(rx.valid, 1)
                ctx.set(dut.stall, n == stall_at or n == (stall_at or -9) + 1)
                await ctx.tick()
                if n % W == W - 1:          # a line gap, like hsync
                    ctx.set(rx.valid, 0)
                    ctx.set(dut.stall, 0)
                    await ctx.tick().repeat(2)
            ctx.set(rx.valid, 0)
            ctx.set(dut.stall, 0)
            await ctx.tick().repeat(4)

        await frame(W * H)            # good
        await frame(W * H - 2)        # short
        await frame(W * H + 3)        # long
        await frame(W * H, stall_at=7)   # the sink holds off: a pixel is lost
        await frame(W * H)            # good
        ctx.set(rx.vsync, 1)
        await ctx.tick().repeat(4)
        assert ctx.get(rx.frames) == 6
        assert ctx.get(rx.short) == 1
        assert ctx.get(rx.long) == 1
        assert ctx.get(rx.overflow) == 1
        # The monitor's view: good, short (cut by the next first), long (sent as W*H: good),
        # one missing pixel (bad), good.
        assert (ctx.get(mon.good), ctx.get(mon.bad)) == (3, 2)
    sim.add_testbench(tb)
    sim.run()
    good = [(0x1000 + n, int(n == 0), int(n == W * H - 1)) for n in range(W * H)]
    assert got[:W * H] == good
    assert got[-W * H:] == good


def test_boson_rx_telemetry():
    """Two telemetry rows ahead of the picture: written out, and the picture counted after."""
    dut = Watched(BosonRx(max_pixels=4096))
    rx, mon = dut.source, dut.monitor
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    got, tele = [], {}
    sim.add_process(collect(None, rx.o, got))
    W, H, T = 6, 3, 2

    async def telem(ctx):
        async for _, _, we, adr, data in ctx.tick().sample(rx.telem_we, rx.telem_addr,
                                                             rx.telem_data):
            if we:
                tele[adr] = data
    sim.add_process(telem)

    async def tb(ctx):
        ctx.set(rx.width, W)
        ctx.set(rx.height, H)
        ctx.set(rx.telem_rows, T)
        ctx.set(mon.total, W * H)
        for _ in range(2):
            ctx.set(rx.vsync, 1)
            await ctx.tick().repeat(3)
            ctx.set(rx.vsync, 0)
            await ctx.tick().repeat(3)
            for n in range(W * (H + T)):
                ctx.set(rx.data, 0x1000 + n)
                ctx.set(rx.valid, 1)
                await ctx.tick()
            ctx.set(rx.valid, 0)
            await ctx.tick().repeat(4)
        ctx.set(rx.vsync, 1)
        await ctx.tick().repeat(4)
        assert (ctx.get(rx.short), ctx.get(rx.long), ctx.get(rx.overflow)) == (0, 0, 0)
        assert (ctx.get(mon.good), ctx.get(mon.bad)) == (2, 0)
    sim.add_testbench(tb)
    sim.run()
    assert tele == {n: 0x1000 + n for n in range(W * T)}
    picture = [(0x1000 + W * T + n, int(n == 0), int(n == W * H - 1)) for n in range(W * H)]
    assert got == picture * 2


def test_boson_rx_drops_port_repeats():
    """A frame whose core frame number (telemetry word 43) repeats the last is dropped."""
    dut = BosonRx(max_pixels=4096)
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    got = []
    sim.add_process(collect(None, dut.o, got))
    W, H = 48, 2

    async def tb(ctx):
        ctx.set(dut.width, W)
        ctx.set(dut.height, H)
        ctx.set(dut.telem_rows, 1)
        ctx.set(dut.o.ready, 1)
        ctx.set(dut.drop_repeats, 1)
        for number in (5, 5, 6, 6, 6, 7):
            ctx.set(dut.vsync, 1)
            await ctx.tick().repeat(3)
            ctx.set(dut.vsync, 0)
            await ctx.tick().repeat(3)
            for n in range(W * (H + 1)):
                ctx.set(dut.data, number if n == 43 else 0x100 * number + n)
                ctx.set(dut.valid, 1)
                await ctx.tick()
            ctx.set(dut.valid, 0)
            await ctx.tick().repeat(4)
        ctx.set(dut.vsync, 1)
        await ctx.tick().repeat(4)
        assert ctx.get(dut.repeats) == 3
        assert ctx.get(dut.frames) == 7
    sim.add_testbench(tb)
    sim.run()
    firsts = [v for v, first, _ in got if first]
    assert firsts == [0x100 * k + W for k in (5, 6, 7)]
    assert len(got) == 3 * W * H
