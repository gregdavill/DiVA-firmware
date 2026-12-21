"""Memtest against a RAM, across clock domains, with and without a stuck bit."""

import pytest
from amaranth import *
from amaranth.lib import wiring
from amaranth.sim import Simulator

from diva.blocks.memtest import Memtest, xorshift32
from diva.blocks.ram import WishboneRAM


class Harness(Elaboratable):
    def __init__(self, stuck_word=None):
        self.ram = WishboneRAM(size=1024)
        self.test = Memtest(addr_width=8, domain="fast", ctrl_domain="sync")
        self.stuck_word = stuck_word

    def elaborate(self, platform):
        m = Module()
        m.domains.fast = ClockDomain()
        m.submodules.ram = DomainRenamer("fast")(self.ram)
        m.submodules.test = self.test
        bus, ram = self.test.bus, self.ram.bus
        wiring.connect(m, bus, ram)
        if self.stuck_word is not None:
            # Bit 4 of one word reads as 1.
            with m.If(bus.adr == self.stuck_word):
                m.d.comb += bus.dat_r.eq(ram.dat_r | 0x10)
        return m


def run(params_list, stuck_word=None):
    dut = Harness(stuck_word)
    t = dut.test
    sim = Simulator(dut)
    sim.add_clock(1 / 60e6, domain="sync")
    sim.add_clock(1 / 72e6, domain="fast")
    results = []

    async def tb(ctx):
        for params in params_list:
            for k, v in params.items():
                ctx.set(getattr(t.ctrl, k), v)
            ctx.set(t.ctrl.start, 1)
            await ctx.tick()
            ctx.set(t.ctrl.start, 0)
            await ctx.tick().repeat(2)
            assert ctx.get(t.ctrl.busy)
            for _ in range(20000):
                await ctx.tick()
                if not ctx.get(t.ctrl.busy):
                    break
            else:
                raise AssertionError("still busy")
            await ctx.tick().repeat(4)
            results.append((ctx.get(t.ctrl.errors), ctx.get(t.ctrl.first_error)))
    sim.add_testbench(tb)
    sim.run()
    return results, dut


def test_clean_pass_writes_the_sequence():
    res, dut = run([dict(write=1, read=1, base=16, length=100, seed=1234)])
    assert res == [(0, 0)]


def test_stuck_bit_found_and_located():
    seq, x = [], 1234
    for _ in range(100):
        x = xorshift32(x)
        seq.append(x)
    bad = 16 + next(i for i, v in enumerate(seq) if not v & 0x10 and i >= 30)
    res, _ = run([dict(write=1, read=1, base=16, length=100, seed=1234)], stuck_word=bad)
    assert res == [(1, bad)]


def test_read_only_pass_sees_another_seed():
    res, _ = run([
        dict(write=1, read=0, base=0, length=50, seed=7),
        dict(write=0, read=1, base=0, length=50, seed=7),
        dict(write=0, read=1, base=0, length=50, seed=8),
    ])
    assert res[0] == (0, 0) and res[1] == (0, 0)
    assert res[2][0] == 50
