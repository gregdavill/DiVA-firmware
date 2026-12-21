"""The raster from TimingGenerator: geometry, and vsync edges on hsync leading edges."""

import pytest
from amaranth.sim import Simulator

from diva.blocks.display.timing import TimingGenerator, VideoTiming, VIDEO_480P60

# Small rasters (both sync polarities) so a few frames simulate quickly.
TINY_POS = VideoTiming("tiny+", 1e6, 16, 3, 4, 5, 6, 2, 3, 4)
TINY_NEG = VideoTiming("tiny-", 1e6, 16, 3, 4, 5, 6, 2, 3, 4, h_sync_pos=False, v_sync_pos=False)


def run(timing, frames=3):
    dut = TimingGenerator(timing)
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    total = timing.h_total * timing.v_total
    trace = []

    async def tb(ctx):
        ctx.set(dut.ce, 1)
        await ctx.tick()
        for _ in range(frames * total + 1):
            _, _, valid, de, hs, vs = await ctx.tick().sample(
                dut.out.valid, dut.out.de, dut.out.hsync, dut.out.vsync)
            if valid:
                trace.append((de, hs, vs))
    sim.add_testbench(tb)
    sim.run()
    return trace


@pytest.mark.parametrize("t", [TINY_POS, TINY_NEG], ids=lambda t: t.name)
def test_vsync_edges_on_hsync_leading_edges(t):
    trace = run(t)
    hs_on = [hs == t.h_sync_pos for _, hs, _ in trace]
    vs_on = [vs == t.v_sync_pos for _, _, vs in trace]
    hs_lead = {i for i in range(1, len(trace)) if hs_on[i] and not hs_on[i - 1]}
    vs_edges = [i for i in range(1, len(trace)) if vs_on[i] != vs_on[i - 1]]
    assert len(vs_edges) >= 4
    assert all(i in hs_lead for i in vs_edges)
    # The pulse lasts v_sync lines.
    starts = [i for i in vs_edges if vs_on[i]]
    ends = [i for i in vs_edges if not vs_on[i]]
    assert ends[0] - starts[0] == t.v_sync * t.h_total


@pytest.mark.parametrize("t", [TINY_POS, VIDEO_480P60], ids=lambda t: t.name)
def test_geometry(t):
    trace = run(t, frames=2)
    de = [d for d, _, _ in trace]
    total = t.h_total * t.v_total
    # Frame period, and active pixels per frame.
    rises = [i for i in range(1, len(de)) if de[i] and not de[i - 1]]
    frame_starts = [i for i in rises if not any(de[i - t.h_total + t.h_active:i])
                    or (i - t.h_total >= 0 and not de[i - t.h_total])]
    assert sum(de[rises[0]:rises[0] + total]) == t.h_active * t.v_active
    # Line period.
    assert rises[1] - rises[0] == t.h_total
