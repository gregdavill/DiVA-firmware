"""SPIFlash against a bit-level SPI flash model (mode 0, Fast Read and Fast Read Quad
I/O)."""

import random

import pytest
from amaranth.sim import Simulator

from diva.blocks.spiflash import SPIFlash

COMMAND = (0x0B, 0xEB)
IMAGE = bytes(random.Random(2).getrandbits(8) for _ in range(4096))


class FlashModel:
    """Samples IO on SCK rising edges, shifts data out on falling edges; records each read's
    command, address and mode bits (None on one line). Fails if a line is ever driven from both
    ends, or by nobody when it is sampled."""
    def __init__(self, dut):
        self.dut = dut
        self.commands = []

    async def run(self, ctx):
        d = self.dut
        prev_clk, prev_cs, drive = 0, 0, 0
        n, cmd, addr, mode, out = 0, 0, 0, 0, []
        async for _, _, cs, clk, o, oe in ctx.tick().sample(d.cs, d.clk, d.dq_o, d.dq_oe):
            if cs and not prev_cs:
                n, cmd, addr, mode, out = 0, 0, 0, 0, []
            # `drive` is still the last cycle's: the flash lets go within a cycle of chip select.
            assert not oe & drive, "a line is driven from both ends"
            if cs and clk and not prev_clk:          # rising: sample
                quad = n >= 8 and cmd == 0xEB
                need = 0b0001 if n < 8 or not quad else 0b1111 if n < 16 else 0
                if n < (16 if quad else 40):
                    assert oe & need == need, "nobody drives a line"
                if not quad and cmd != 0xEB:
                    assert oe & 0b1100 == 0b1100 and o & 0b1100 == 0b1100    # WP#, HOLD#
                if n < 8:
                    cmd = cmd << 1 | o & 1
                elif quad and n < 14:
                    addr = addr << 4 | o
                elif quad and n < 16:
                    mode = mode << 4 | o
                elif not quad and n < 32:
                    addr = addr << 1 | o & 1
                n += 1
                if n == 8:
                    assert cmd in (0x0B, 0xEB)
                data = (IMAGE * 2)[addr % len(IMAGE):][:256]
                if n == 32 and not quad:
                    self.commands.append((cmd, addr))
                    out = [(b >> (7 - i) & 1) << 1 for b in data for i in range(8)]
                elif n == 16 and quad:
                    self.commands.append((cmd, addr))
                    assert mode & 0x30 != 0x20, "continuous read"
                    out = [x for b in data for x in (b >> 4, b & 15)]
            quad = cmd == 0xEB
            if not cs:
                drive = 0
            elif prev_clk and not clk and n >= (20 if quad else 40) and out:   # falling: shift out
                drive = 0b1111 if quad else 0b0010
                ctx.set(d.dq_i, out.pop(0))
            prev_clk, prev_cs = clk, cs


def run(body, quad=0):
    dut = SPIFlash(addr_width=22)
    model = FlashModel(dut)
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    sim.add_process(model.run)
    out = {}

    async def tb(ctx):
        ctx.set(dut.quad, quad)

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


@pytest.mark.parametrize("quad", [0, 1])
def test_sequential_reads_share_a_command(quad):
    async def body(read, ctx, dut, out):
        out["words"] = [await read(0x40 + n) for n in range(8)]   # a cache line
    model, out = run(body, quad)
    assert out["words"] == [word(0x100 + 4 * n) for n in range(8)]
    assert model.commands == [(COMMAND[quad], 0x100)]


@pytest.mark.parametrize("quad", [0, 1])
def test_random_reads_and_reopen(quad):
    rng = random.Random(3)
    adrs = [rng.randrange(1000) for _ in range(6)]

    async def body(read, ctx, dut, out):
        out["words"] = [await read(a) for a in adrs]
        await read(5, write=0x1234)                    # dropped
        for _ in range(SPIFlash.IDLE_RELEASE + 4):     # let it close
            await ctx.tick()
        out["after_idle"] = [await read(adrs[-1] + 1)]
    model, out = run(body, quad)
    assert out["words"] == [word(4 * a) for a in adrs]
    assert out["after_idle"] == [word(4 * (adrs[-1] + 1))]
    assert [a for _, a in model.commands] == [4 * a for a in adrs] + [4 * (adrs[-1] + 1)]


@pytest.mark.parametrize("quad", [0, 1])
def test_bitbang_takes_the_pins(quad):
    async def body(read, ctx, dut, out):
        await read(0)
        ctx.set(dut.bb_en, 1)                          # (chip select high first)
        await ctx.tick()
        await ctx.tick()
        ctx.set(dut.bb_cs, 1)
        ctx.set(dut.bb_clk, 1)
        ctx.set(dut.bb_mosi, 1)
        await ctx.tick()
        out["pins"] = (ctx.get(dut.cs), ctx.get(dut.clk), ctx.get(dut.dq_o), ctx.get(dut.dq_oe))
        out["read"] = await read(1)
        ctx.set(dut.bb_en, 0)
        ctx.set(dut.bb_cs, 0)
        await ctx.tick()
        out["after"] = await read(1)
    model, out = run(body, quad)
    assert out["pins"] == (1, 1, 0b1101, 0b1101)
    assert out["read"] == 0
    assert out["after"] == word(4)
    assert model.commands[-1] == (COMMAND[quad], 4)    # the open read was closed, so a new command


@pytest.mark.parametrize("quad", [0, 1])
def test_sequential_read_at_the_release(quad):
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
    _, out = run(body, quad)
    assert out["words"] == [word(4 * (0x60 * n + 1)) for n in range(len(gaps))]


def test_quad_line_fill_time():
    """A cold cache line: 8 command, 8 address and mode, 4 dummy and 64 data clocks, and the
    controller's own 21 cycles."""
    async def body(read, ctx, dut, out):
        ctx.set(dut.bus.cyc, 1)
        ctx.set(dut.bus.stb, 1)
        cycles = 0
        for n in range(8):
            ctx.set(dut.bus.adr, 0x40 + n)
            ack = 0
            while not ack:
                _, _, ack = await ctx.tick().sample(dut.bus.ack)
                cycles += 1
        out["cycles"] = cycles
    _, out = run(body, quad=1)
    assert out["cycles"] == 2 * (8 + 8 + 4 + 64) + 21


def test_changing_mode():
    """`quad` changed while a read is open: the read carries on as it began; the next command
    follows the new setting."""
    async def body(read, ctx, dut, out):
        out["words"] = []
        for n, quad in enumerate((1, 0, 1)):
            out["words"].append(await read(0x100 * n))
            ctx.set(dut.quad, quad)
            out["words"].append(await read(0x100 * n + 1))
        out["words"].append(await read(0x300))
    model, out = run(body)
    assert out["words"] == [word(4 * (0x100 * n + i)) for n in range(3) for i in (0, 1)] + [word(0xC00)]
    assert model.commands == [(0x0B, 0), (0xEB, 0x400), (0x0B, 0x800), (0xEB, 0xC00)]
