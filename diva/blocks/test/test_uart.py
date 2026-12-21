from amaranth import *
from amaranth.sim import Simulator

from diva.blocks.uart import UART


def test_loopback_and_framing():
    dut = UART(divider=7, tx_depth=8, rx_depth=4)
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    data = [0x00, 0xFF, 0x55, 0xA3, 0x8E, 0x01]
    got = []

    async def loop(ctx):
        async for _, _, tx in ctx.tick().sample(dut.tx):
            ctx.set(dut.rx, tx)
    sim.add_process(loop)

    async def tb(ctx):
        for b in data:
            while ctx.get(dut.tx_full):
                await ctx.tick()
            ctx.set(dut.tx_data, b)
            ctx.set(dut.tx_we, 1)
            await ctx.tick()
            ctx.set(dut.tx_we, 0)
            # Drain as we go: the RX FIFO holds 4.
            for _ in range(30):
                if ctx.get(dut.rx_valid):
                    got.append(ctx.get(dut.rx_data))
                    ctx.set(dut.rx_pop, 1)
                    await ctx.tick()
                    ctx.set(dut.rx_pop, 0)
                await ctx.tick()
        for _ in range(7 * 10 * 8):
            if ctx.get(dut.rx_valid):
                got.append(ctx.get(dut.rx_data))
                ctx.set(dut.rx_pop, 1)
                await ctx.tick()
                ctx.set(dut.rx_pop, 0)
            await ctx.tick()
        assert ctx.get(dut.overruns) == 0 and ctx.get(dut.framing) == 0
        # Overrun: 6 bytes into a 4-deep RX FIFO, none read.
        for b in data:
            ctx.set(dut.tx_data, b)
            ctx.set(dut.tx_we, 1)
            await ctx.tick()
        ctx.set(dut.tx_we, 0)
        await ctx.tick().repeat(7 * 10 * 8)
        assert ctx.get(dut.overruns) == 2
    sim.add_testbench(tb)
    sim.run()
    assert got == data


def test_framing_error():
    dut = UART(divider=5)
    sim = Simulator(dut)
    sim.add_clock(1e-6)

    async def tb(ctx):
        # A start bit, eight zeros and a zero stop bit (a break), then idle.
        ctx.set(dut.rx, 0)
        await ctx.tick().repeat(5 * 12)
        ctx.set(dut.rx, 1)
        await ctx.tick().repeat(20)
        assert ctx.get(dut.framing) == 1 and not ctx.get(dut.rx_valid)
    sim.add_testbench(tb)
    sim.run()
