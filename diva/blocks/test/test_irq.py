"""The camera UART's receive interrupt: from the bytes on the line to the CPU's interrupt."""

from amaranth import *
from amaranth.sim import Simulator

from diva.blocks.irq import InterruptController
from diva.blocks.video.boson import BAUD, RX_IRQ_LEVEL, BosonControl

BIT = 4         # cycles


class Harness(Elaboratable):
    def __init__(self):
        self.boson = BosonControl(sync_hz=BAUD * BIT)
        self.irq = InterruptController()

    def elaborate(self, platform):
        m = Module()
        m.submodules.boson = self.boson
        m.submodules.irq = self.irq
        m.d.comb += self.irq.boson.eq(self.boson.rx_event)
        return m


async def write(ctx, bus, addr, value):
    ctx.set(bus.w_stb, 1)
    for n in range(4):
        ctx.set(bus.addr, addr + n)
        ctx.set(bus.w_data, value >> (8 * n) & 0xFF)
        await ctx.tick()
    ctx.set(bus.w_stb, 0)
    await ctx.tick().repeat(3)


async def read(ctx, bus, addr):
    value = 0
    ctx.set(bus.r_stb, 1)
    for n in range(4):
        ctx.set(bus.addr, addr + n)
        await ctx.tick()
        value |= ctx.get(bus.r_data) << (8 * n)
    ctx.set(bus.r_stb, 0)
    await ctx.tick()
    return value


def test_boson_receive_interrupt():
    dut = Harness()
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    PENDING, ENABLE, CLEAR, BOSON, RX = 0x0, 0x4, 0x8, 8, 0x8

    async def send(ctx, data):
        for byte in data:
            for bit in (0, *(byte >> n & 1 for n in range(8)), 1):
                ctx.set(dut.boson.uart_rx, bit)
                await ctx.tick().repeat(BIT)
        await ctx.tick().repeat(4 * BIT)

    async def tb(ctx):
        irq, boson = dut.irq.csr, dut.boson.csr
        await write(ctx, irq, ENABLE, BOSON)
        await send(ctx, range(RX_IRQ_LEVEL - 1))
        assert not ctx.get(dut.irq.irq)
        await send(ctx, [RX_IRQ_LEVEL - 1])
        assert ctx.get(dut.irq.irq)
        # Cleared with the bytes still there: pending again.
        await write(ctx, irq, CLEAR, BOSON)
        assert ctx.get(dut.irq.irq)
        got = []
        while (v := await read(ctx, boson, RX)) & 0x100:
            got.append(v & 0xFF)
        assert got == list(range(RX_IRQ_LEVEL))
        assert ctx.get(dut.irq.irq)
        await write(ctx, irq, CLEAR, BOSON)
        assert not ctx.get(dut.irq.irq) and await read(ctx, irq, PENDING) == 0
    sim.add_testbench(tb)
    sim.run()
