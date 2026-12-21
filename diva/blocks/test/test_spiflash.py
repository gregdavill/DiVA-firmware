"""SPIFlash against a bit-level SPI flash model (mode 0, Fast Read)."""

import random

from amaranth.sim import Simulator

from diva.blocks.spiflash import SPIFlash

IMAGE = bytes(random.Random(2).getrandbits(8) for _ in range(4096))


class FlashModel:
    """Samples MOSI on SCK rising edges, shifts MISO out on falling edges; counts commands."""
    def __init__(self, dut):
        self.dut = dut
        self.commands = []

    async def run(self, ctx):
        d = self.dut
        prev_clk, prev_cs = 0, 0
        rx, nbits, out = 0, 0, []
        async for _, _, cs, clk, mosi in ctx.tick().sample(d.cs, d.clk, d.mosi):
            if cs and not prev_cs:
                rx, nbits, out = 0, 0, []
            if cs and clk and not prev_clk:          # rising: sample
                rx = rx << 1 | mosi
                nbits += 1
                if nbits == 32:
                    cmd, addr = rx >> 24, rx & 0xFFFFFF
                    self.commands.append((cmd, addr))
                    assert cmd == 0x0B
                    out = [b >> (7 - i) & 1 for b in (IMAGE * 2)[addr % len(IMAGE):][:256]
                           for i in range(8)]
            if cs and prev_clk and not clk and nbits >= 40 and out:   # falling: shift out
                ctx.set(d.miso, out.pop(0))
            prev_clk, prev_cs = clk, cs


def run(body):
    dut = SPIFlash(addr_width=22)
    model = FlashModel(dut)
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    sim.add_process(model.run)
    out = {}

    async def tb(ctx):
        async def read(adr, write=None):
            ctx.set(dut.bus.adr, adr)
            ctx.set(dut.bus.we, write is not None)
            ctx.set(dut.bus.dat_w, write or 0)
            ctx.set(dut.bus.sel, 0xF)
            ctx.set(dut.bus.cyc, 1)
            ctx.set(dut.bus.stb, 1)
            for _ in range(500):
                _, _, ack, dat = await ctx.tick().sample(dut.bus.ack, dut.bus.dat_r)
                if ack:
                    break
            else:
                raise AssertionError("no ack")
            ctx.set(dut.bus.cyc, 0)
            ctx.set(dut.bus.stb, 0)
            await ctx.tick()
            return dat
        await body(read, ctx, dut, out)
    sim.add_testbench(tb)
    sim.run_until(0.05)
    return model, out


def word(byte_addr):
    return int.from_bytes(IMAGE[byte_addr:byte_addr + 4], "little")


def test_sequential_reads_share_a_command():
    async def body(read, ctx, dut, out):
        out["words"] = [await read(0x40 + n) for n in range(8)]   # a cache line
    model, out = run(body)
    assert out["words"] == [word(0x100 + 4 * n) for n in range(8)]
    assert model.commands == [(0x0B, 0x100)]


def test_random_reads_and_reopen():
    rng = random.Random(3)
    adrs = [rng.randrange(1000) for _ in range(6)]

    async def body(read, ctx, dut, out):
        out["words"] = [await read(a) for a in adrs]
        await read(5, write=0x1234)                    # dropped
        for _ in range(SPIFlash.IDLE_RELEASE + 4):     # let it close
            await ctx.tick()
        out["after_idle"] = [await read(adrs[-1] + 1)]
    model, out = run(body)
    assert out["words"] == [word(4 * a) for a in adrs]
    assert out["after_idle"] == [word(4 * (adrs[-1] + 1))]
    assert [a for _, a in model.commands] == [4 * a for a in adrs] + [4 * (adrs[-1] + 1)]


def test_bitbang_takes_the_pins():
    async def body(read, ctx, dut, out):
        await read(0)
        ctx.set(dut.bb_en, 1)
        ctx.set(dut.bb_cs, 1)
        ctx.set(dut.bb_clk, 1)
        ctx.set(dut.bb_mosi, 1)
        await ctx.tick()
        out["pins"] = (ctx.get(dut.cs), ctx.get(dut.clk), ctx.get(dut.mosi))
        out["read"] = await read(1)
        ctx.set(dut.bb_en, 0)
        ctx.set(dut.bb_cs, 0)
        await ctx.tick()
        out["after"] = await read(1)
    model, out = run(body)
    assert out["pins"] == (1, 1, 1)
    assert out["read"] == 0
    assert out["after"] == word(4)
    assert model.commands[-1] == (0x0B, 4)    # the open read was closed, so a new command


def test_sequential_read_at_the_release():
    """A sequential read arriving on any cycle around the idle release (the race where the
    release closed chip select under a read carrying on) reads the right word."""
    gaps = range(SPIFlash.IDLE_RELEASE - 6, SPIFlash.IDLE_RELEASE + 4)

    async def body(read, ctx, dut, out):
        out["words"] = []
        for n, gap in enumerate(gaps):
            base = 0x60 * n
            await read(base)
            for _ in range(gap):
                await ctx.tick()
            out["words"].append(await read(base + 1))
    _, out = run(body)
    assert out["words"] == [word(4 * (0x60 * n + 1)) for n in range(len(gaps))]
