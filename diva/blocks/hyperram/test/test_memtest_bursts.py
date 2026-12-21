"""The burst memory test engine against the controller and the HyperRAM model, end to end:
errors found where they should be, and the rate a burst stream reaches."""

import pytest
from amaranth import *
from amaranth.lib import wiring
from amaranth.sim import Simulator

from diva.blocks.hyperram import HyperRAMCore
from diva.blocks.memtest import Memtest

from .test_core import HyperRAMModel


class Harness(Elaboratable):
    def __init__(self, burst):
        self.core = HyperRAMCore(addr_width=21)
        self.test = Memtest(addr_width=21, burst=burst)

    def elaborate(self, platform):
        m = Module()
        m.submodules.core = self.core
        m.submodules.test = self.test
        if self.test._burst:
            wiring.connect(m, self.test.bus, self.core.bus)
        else:
            t, c = self.test.bus, self.core.bus
            m.d.comb += [c.adr.eq(t.adr), c.dat_w.eq(t.dat_w), c.sel.eq(t.sel), c.we.eq(t.we),
                         c.cyc.eq(t.cyc), c.stb.eq(t.stb), t.ack.eq(c.ack), t.dat_r.eq(c.dat_r)]
        return m


def run(burst, words, offset=2):
    dut = Harness(burst)
    model = HyperRAMModel(dut.core, offset=offset)
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    sim.add_process(model.run)
    out = {}

    async def tb(ctx):
        c = dut.test.ctrl
        ctx.set(c.write, 1)
        ctx.set(c.read, 1)
        ctx.set(c.base, 0x40)
        ctx.set(c.length, words)
        ctx.set(c.seed, 99)
        ctx.set(c.start, 1)
        await ctx.tick()
        ctx.set(c.start, 0)
        cycles = 1
        while True:
            await ctx.tick()
            cycles += 1
            if not ctx.get(c.busy):
                break
        out["cycles"] = cycles
        out["errors"] = ctx.get(c.errors)
    sim.add_testbench(tb)
    sim.run()
    return out, model


@pytest.mark.parametrize("burst", [0, 64])
def test_clean(burst):
    out, _ = run(burst, 300)
    assert out["errors"] == 0


def test_misaligned_reads_fail():
    out, _ = run(64, 100, offset=0)
    assert out["errors"] == 100


def test_burst_rate():
    words = 2048
    single, _ = run(0, words)
    burst, model = run(64, words)
    # Bytes per cycle, both passes; at 72 MHz, MB/s = rate * 72.
    rate = 2 * 4 * words / burst["cycles"]
    rate_single = 2 * 4 * words / single["cycles"]
    print(f"\nsingle: {rate_single * 72:.0f} MB/s, 64-word bursts: {rate * 72:.0f} MB/s")
    assert burst["errors"] == 0
    assert rate * 72 > 200 and rate > 5 * rate_single
    assert len(model.commands) == 2 * words // 64
