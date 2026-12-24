"""Frames through the HyperRAM: pattern → FrameWriter → memory → FrameReader → Unpack."""

import random

import pytest
from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.fifo import SyncFIFOBuffered
from amaranth.sim import Simulator
from amaranth_soc import wishbone

from diva.blocks.video.framebuffer import BufferManager, FrameWriter, FrameReader, Unpack
from diva.blocks.video.monitor import FrameMonitor
from diva.blocks.video.pattern import RawPattern

AW = 21
BASE, STRIDE = 0x1000, 0x400


class Loop(Elaboratable):
    def __init__(self, burst=8):
        self.pattern = RawPattern()
        self.writer = FrameWriter(addr_width=AW, burst=burst, base=BASE, stride=STRIDE,
                                  max_pixels=1024)
        self.reader = FrameReader(addr_width=AW, burst=burst, base=BASE, stride=STRIDE,
                                  max_pixels=1024)
        self.manager = BufferManager()
        self.unpack = Unpack(max_pixels=1024)
        self.monitor = FrameMonitor(max_pixels=1024)
        self.arbiter = wishbone.Arbiter(addr_width=AW, data_width=32, granularity=8,
                                        features={"cti", "bte"})
        self.fifo = SyncFIFOBuffered(width=34, depth=32)
        self.total = Signal(range(1025))
        self.sink_ready = Signal(init=1)

    def elaborate(self, platform):
        m = Module()
        for name in ("pattern", "writer", "reader", "manager", "unpack", "monitor", "arbiter",
                     "fifo"):
            m.submodules[name] = getattr(self, name)
        w, r, mg, u, f = self.writer, self.reader, self.manager, self.unpack, self.fifo
        wiring.connect(m, self.pattern.o, w.i)
        self.arbiter.add(w.bus)
        self.arbiter.add(r.bus)
        m.d.comb += [
            w.total.eq(self.total), r.total.eq(self.total), u.total.eq(self.total),
            self.monitor.total.eq(self.total),
            w.buffer.eq(mg.fill), mg.commit.eq(w.commit),
            mg.take.eq(r.take), r.buffer.eq(mg.display), r.have.eq(mg.have),
            f.w_en.eq(r.o.valid), f.w_data.eq(r.o.payload.as_value()),
            r.space.eq(f.depth - f.level),
            u.i.valid.eq(f.r_rdy), u.i.payload.eq(f.r_data), f.r_en.eq(u.i.ready),
            u.o.ready.eq(self.sink_ready),
            self.monitor.valid.eq(u.o.valid), self.monitor.ready.eq(u.o.ready),
            self.monitor.first.eq(u.o.payload.first), self.monitor.last.eq(u.o.payload.last),
        ]
        return m


def memory(bus, mem, rng):
    """A Wishbone memory that takes bursts (an ack a cycle), with random wait states. A
    background testbench: it answers within the cycle, as a combinational target would."""
    async def proc(ctx):
        while True:
            ack = ctx.get(bus.cyc) and ctx.get(bus.stb) and rng.random() < 0.7
            if ack:
                adr = ctx.get(bus.adr)
                if ctx.get(bus.we):
                    mem[adr] = ctx.get(bus.dat_w)
                ctx.set(bus.dat_r, mem.get(adr, 0xDEADBEEF))
            ctx.set(bus.ack, ack)
            await ctx.tick()
    return proc


def run(W, H, frames, request_every, pixel_cycles=1, sink_gaps=False, seed=1):
    dut = Loop()
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    mem = {}
    rng = random.Random(seed)
    sim.add_testbench(memory(dut.arbiter.bus, mem, rng), background=True)
    got = []

    async def sink(ctx):
        o = dut.unpack.o
        async for _, _, valid, ready, v, first, last in ctx.tick().sample(
                o.valid, o.ready, o.payload.value, o.payload.first, o.payload.last):
            if valid and ready:
                got.append((v, first, last))
    sim.add_process(sink)

    async def tb(ctx):
        p = dut.pattern
        ctx.set(dut.total, W * H)
        ctx.set(p.width, W)
        ctx.set(p.height, H)
        ctx.set(p.frame_cycles, W * H * (pixel_cycles + 1) + 200)
        ctx.set(p.pixel_cycles, pixel_cycles)
        ctx.set(p.enable, 1)
        for n in range(frames * (W * H * (pixel_cycles + 1) + 200)):
            if n % request_every == request_every - 1:
                ctx.set(dut.reader.request, 1)
            if sink_gaps:
                ctx.set(dut.sink_ready, rng.random() < 0.8)
            await ctx.tick()
            ctx.set(dut.reader.request, 0)
        out = {k: ctx.get(getattr(dut.writer, k)) for k in ("written", "dropped")}
        out.update({k: ctx.get(getattr(dut.monitor, k)) for k in ("good", "bad", "stray")})
        out["abandoned"] = ctx.get(dut.reader.abandoned)
        return out
    result = {}

    async def wrap(ctx):
        result.update(await tb(ctx))
    sim.add_testbench(wrap)
    sim.run()
    return result, got, mem


def frames_of(got):
    frames, cur = [], None
    for v, first, last in got:
        if first:
            cur = []
        if cur is not None:
            cur.append(v)
        if last and cur is not None:
            frames.append(cur)
            cur = None
    return frames


@pytest.mark.parametrize("W,H", [(16, 8), (15, 5)])
def test_frames_round_trip(W, H):
    expect = [(y << 8) | x for y in range(H) for x in range(W)]
    res, got, mem = run(W, H, frames=4, request_every=600, sink_gaps=True)
    assert res["written"] >= 3 and res["dropped"] == 0
    assert res["bad"] == 0 and res["stray"] == 0 and res["good"] >= 2
    assert all(f == expect for f in frames_of(got))
    # Nothing outside the three buffers was written.
    assert all(BASE <= a < BASE + 3 * STRIDE for a in mem)


def test_display_faster_than_camera_repeats_frames():
    res, got, _ = run(16, 8, frames=6, request_every=300)
    assert res["good"] > res["written"]       # frames shown again while the camera fills
    assert res["bad"] == 0


def test_request_mid_frame_restarts_cleanly():
    # Requests faster than the reader can deliver a frame through a slow sink: frames are
    # abandoned, but every frame that completes is whole and correct.
    W, H = 16, 8
    expect = [(y << 8) | x for y in range(H) for x in range(W)]
    res, got, _ = run(W, H, frames=4, request_every=90, sink_gaps=True)
    assert res["abandoned"] > 0
    assert all(f == expect for f in frames_of(got))


def test_manager_never_writes_the_displayed_buffer():
    dut = BufferManager()
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    rng = random.Random(3)

    async def tb(ctx):
        for _ in range(500):
            c, t = rng.random() < 0.3, rng.random() < 0.3
            ctx.set(dut.commit, c)
            ctx.set(dut.take, t)
            fill, disp = ctx.get(dut.fill), ctx.get(dut.display)
            assert fill != disp and fill in (0, 1, 2) and disp in (0, 1, 2)
            await ctx.tick()
            if c:   # what was filled is displayed now (if taken) or is the ready one
                if t:
                    assert ctx.get(dut.display) == fill
                else:
                    assert ctx.get(dut.fresh)
    sim.add_testbench(tb)
    sim.run()


def test_cadence_counters():
    """skipped: a commit over an unshown frame; repeated: a take with nothing new."""
    from amaranth.sim import Simulator
    from diva.blocks.video.framebuffer import BufferManager
    dut = BufferManager()
    sim = Simulator(dut)
    sim.add_clock(1e-6)

    async def tb(ctx):
        async def pulse(sig):
            ctx.set(sig, 1)
            await ctx.tick()
            ctx.set(sig, 0)
        await pulse(dut.take)       # nothing committed yet: not a repeat
        await pulse(dut.commit)
        await pulse(dut.take)       # shows it
        await pulse(dut.take)       # nothing new: repeated 1
        await pulse(dut.commit)
        await pulse(dut.commit)     # the first unshown: skipped 1
        await pulse(dut.take)
        ctx.set(dut.commit, 1)      # both in one cycle: straight to display, neither
        ctx.set(dut.take, 1)
        await ctx.tick()
        assert (ctx.get(dut.skipped), ctx.get(dut.repeated)) == (1, 1)
    sim.add_testbench(tb)
    sim.run()
