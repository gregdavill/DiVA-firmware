"""The I2C controller by its registers, through the system's kind of CSR bridge, on a bus with
nothing but its pull-ups."""

from amaranth import *
from amaranth.sim import Simulator
from amaranth_soc.csr.wishbone import WishboneCSRBridge

from diva.blocks.i2c import I2C

DIVIDER, TX, RX = 0, 4, 8
START, XFER, ACK, STOP = 1 << 8, 1 << 9, 1 << 10, 1 << 11
ACKED, BUSY, TIMEOUT, HELD, SCL, SDA = (1 << n for n in range(8, 14))


def test_registers():
    m = Module()
    m.submodules.dut = dut = I2C()
    m.submodules.bridge = bridge = WishboneCSRBridge(dut.csr, data_width=32)
    sim = Simulator(m)
    sim.add_clock(1e-6)

    now = [0]

    async def bus(ctx):
        async for _, _, scl_oe, sda_oe in ctx.tick().sample(dut.scl_oe, dut.sda_oe):
            ctx.set(dut.scl_i, not scl_oe)
            ctx.set(dut.sda_i, not sda_oe)
            now[0] += 1
    sim.add_process(bus)

    async def access(ctx, offset, value=None):
        wb = bridge.wb_bus
        ctx.set(wb.adr, offset >> 2)
        ctx.set(wb.dat_w, value or 0)
        ctx.set(wb.we, value is not None)
        ctx.set(wb.sel, 0xF)
        ctx.set(wb.cyc, 1)
        ctx.set(wb.stb, 1)
        ack = 0
        while not ack:
            _, _, ack, dat_r = await ctx.tick().sample(wb.ack, wb.dat_r)
        ctx.set(wb.cyc, 0)              # (the next may set them again, in the same cycle)
        ctx.set(wb.stb, 0)
        return dat_r

    async def write(ctx, offset, value):
        await access(ctx, offset, value)

    async def read(ctx, offset):
        return await access(ctx, offset)

    async def transfer(ctx, value):
        """Rx after it, and the cycles it took."""
        await write(ctx, TX, value)
        t0 = now[0]
        rx = await read(ctx, RX)            # straight after the write: busy already
        assert rx & BUSY
        while rx & BUSY:
            rx = await read(ctx, RX)
        return rx, now[0] - t0

    async def tb(ctx):
        assert await read(ctx, DIVIDER) == 150
        assert await read(ctx, RX) & ~(ACKED | 0xFF) == SCL | SDA
        await write(ctx, DIVIDER, 10)
        rx, _ = await transfer(ctx, 0xA5 | START | XFER)
        assert rx & ~SDA == 0xA5 | HELD                     # nobody acknowledged it
        rx, cycles = await transfer(ctx, 0x0F | XFER | ACK)
        assert rx & ~SDA == 0x0F | ACKED | HELD             # we did
        assert 9 * 40 <= cycles <= 9 * 44 + 20
        rx, _ = await transfer(ctx, STOP)
        assert rx & (HELD | TIMEOUT | SCL | SDA) == SCL | SDA
    sim.add_testbench(tb)
    sim.run()
