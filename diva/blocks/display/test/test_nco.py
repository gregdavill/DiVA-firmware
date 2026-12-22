"""The NCO's edges: each where the ideal one is, rounded up to the next half cycle."""

import pytest
from amaranth.sim import Simulator

from diva.blocks.display.nco import NCO


@pytest.mark.parametrize("p,q", [(4, 31), (2, 29), (10, 97)])
def test_edges(p, q):
    dut = NCO()
    sim = Simulator(dut)
    sim.add_clock(8e-9)
    levels = []

    async def tb(ctx):
        ctx.set(dut.inc, round(2**32 * p / q))
        await ctx.tick().repeat(8)
        await ctx.delay(1e-9)
        for _ in range(12 * q):
            for _ in range(4):              # four looks a cycle: 1 and 3 ns into each half
                levels.append(ctx.get(dut.out))
                await ctx.delay(2e-9)
    sim.add_testbench(tb)
    sim.run()

    rises = [n for n in range(1, len(levels)) if levels[n] and not levels[n - 1]]
    assert all(n % 2 == rises[0] % 2 for n in rises)          # only at the clock's edges
    halves = [n // 2 for n in rises]
    # Against an ideal wave of 2q/p half cycles: the error spans less than one half cycle.
    late = [h - k * 2 * q / p for k, h in enumerate(halves)]
    assert max(late) - min(late) < 1
    assert len(rises) in (12 * p, 12 * p - 1, 12 * p + 1)
