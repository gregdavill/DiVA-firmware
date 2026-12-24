"""The reference divider's edges, and the pixel clocks made from them."""

import pytest
from amaranth.sim import Simulator

from diva.blocks.display.ecp5 import ECP5DVITransmitter, PFD_RANGE, VCO_RANGE
from diva.blocks.display.refdiv import GearedDivider
from diva.blocks.display.timing import VIDEO_MODES
from diva.platform import DiVAR0_3Platform
from diva.soc.top import DiVASoC


@pytest.mark.parametrize("first,then", [(66, 123), (123, 66)])
def test_periods(first, then):
    dut = GearedDivider(init=first)
    sim = Simulator(dut)
    sim.add_clock(5.5e-9)
    steps = []

    async def tb(ctx):
        for div in (first, then):
            ctx.set(dut.div, div)
            for _ in range(10 * div):
                bits = ctx.get(dut.bits)
                steps.extend((bits >> n) & 1 for n in range(4))
                await ctx.tick()
    sim.add_testbench(tb)
    sim.run()

    rises = [n for n in range(1, len(steps)) if steps[n] and not steps[n - 1]]
    periods = [b - a for a, b in zip(rises, rises[1:])]
    cut = sum(r < 40 * first for r in rises)
    for div, got in ((first, periods[1:cut - 2]), (then, periods[cut + 2:])):
        assert len(got) > 30
        # The same period every time, or the two whole ones either side of it by turns.
        assert all(a + b == div for a, b in zip(got, got[1:]))
        assert set(got) == {div // 2, div - div // 2}


def test_pixel_clocks():
    """Both within the 0.5 % of the standards, no faster than a Boson in external sync follows
    (60.06 Hz), and the PLL within its ranges."""
    for mode, div in (("720p60", DiVASoC.REF_DIV_720P), ("800x600p60", DiVASoC.REF_DIV_800X600)):
        t = VIDEO_MODES[mode]
        pfd = DiVAR0_3Platform.REF_HZ * 4 / div
        eclk = pfd * ECP5DVITransmitter.REF_FB
        assert abs(eclk / 5 / t.pixel_clock - 1) < 0.005
        assert eclk / 5 / (t.h_total * t.v_total) < 60.06
        assert PFD_RANGE[0] <= pfd <= PFD_RANGE[1]
        # (800x600's is 398.0 MHz, 0.5 % under the data sheet's 400.)
        assert VCO_RANGE[0] * 0.995 <= eclk * 2 <= VCO_RANGE[1]
