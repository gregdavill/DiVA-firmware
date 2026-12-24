"""SPIFlash against a bit-level SPI flash model (mode 0, Fast Read and Fast Read Quad
I/O)."""

import random

import pytest
from amaranth.sim import Simulator

from diva.blocks.spi import Serialiser
from diva.blocks.spiflash import SPIFlash

COMMAND = (0x0B, 0xEB)
IMAGE = bytes(random.Random(2).getrandbits(8) for _ in range(4096))


class FlashModel:
    """Samples IO on SCK rising edges, shifts data out on falling edges; records each read's
    command and address, and in `transfers` the bytes of anything else, answered from `ANSWERS`
    after its header. Fails if a line is ever driven from both ends, or by nobody when it is
    sampled."""
    ANSWERS = {0x9F: (1, b"\x1f\x85\x01"), 0x35: (1, b"\x02"), 0x06: (1, b""),
               0x48: (5, bytes(range(0xC0, 0x100)))}

    def __init__(self, dut):
        self.dut = dut
        self.commands, self.transfers = [], []

    async def run(self, ctx):
        d = self.dut
        prev_cs, drive = 0, 0
        late = [0] * Serialiser.LATENCY       # on its way through the pins' registers
        n, cmd, addr, mode, out = 0, 0, 0, 0, []
        async for _, _, cs, clk, o, oe in ctx.tick().sample(d.cs, d.pulse, d.dq_o, d.dq_oe):
            assert cs or not clk, "a clock with chip select high"
            if cs and not prev_cs:
                n, cmd, addr, mode, out, sent = 0, 0, 0, 0, [], []
            if prev_cs and not cs and cmd in self.ANSWERS:
                assert n % 8 == 0 and n >= 8, "part of a byte"
                self.transfers.append(bytes(int("".join(map(str, sent[i:i + 8])), 2)
                                            for i in range(0, n, 8)))
            # `drive` is still the last cycle's: the flash lets go within a cycle of chip select.
            assert not oe & drive, "a line is driven from both ends"
            if cs and clk:                           # rising, in mid cycle: sample
                quad = n >= 8 and cmd == 0xEB
                need = 0b0001 if n < 8 or not quad else 0b1111 if n < 16 else 0
                if n < (16 if quad else 40):
                    assert oe & need == need, "nobody drives a line"
                if not quad and cmd != 0xEB:
                    assert oe & 0b1100 == 0b1100 and o & 0b1100 == 0b1100    # WP#, HOLD#
                sent.append(o & 1)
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
                    assert cmd in (0x0B, 0xEB) or cmd in self.ANSWERS
                data = (IMAGE * 2)[addr % len(IMAGE):][:256]
                if cmd in self.ANSWERS and n >= 8:
                    head, answer = self.ANSWERS[cmd]
                    if n == 8 * head:
                        out = [(b >> (7 - i) & 1) << 1 for b in answer for i in range(8)]
                elif n == 32 and not quad:
                    self.commands.append((cmd, addr))
                    out = [(b >> (7 - i) & 1) << 1 for b in data for i in range(8)]
                elif n == 16 and quad:
                    self.commands.append((cmd, addr))
                    assert mode & 0x30 != 0x20, "continuous read"
                    out = [x for b in data for x in (b >> 4, b & 15)]
            quad = cmd == 0xEB
            if not cs:
                drive = 0
            elif clk and out and n >= (20 if quad else 40 if cmd == 0x0B else 8):   # falling, at its end: shift out
                drive = 0b1111 if quad else 0b0010
                line = out.pop(0)
            late.append(line if drive else 0b0101)
            ctx.set(d.dq_i, late.pop(0))
            prev_cs = cs


async def csr_write(ctx, dut, offset, value):
    """A register over the peripheral's CSR bus, a byte a cycle."""
    ctx.set(dut.csr.w_stb, 1)
    for n in range(4):
        ctx.set(dut.csr.addr, offset + n)
        ctx.set(dut.csr.w_data, value >> 8 * n & 0xFF)
        await ctx.tick()
    ctx.set(dut.csr.w_stb, 0)
    await ctx.tick()


async def csr_read(ctx, dut, offset):
    value = 0
    ctx.set(dut.csr.r_stb, 1)
    for n in range(4):
        ctx.set(dut.csr.addr, offset + n)
        await ctx.tick()
        value |= ctx.get(dut.csr.r_data) << 8 * n
    ctx.set(dut.csr.r_stb, 0)
    return value


START, STOP, BUSY = 1 << 8, 1 << 9, 1 << 8


async def send(ctx, dut, value):
    """A byte through Tx; returns the one that came back."""
    await csr_write(ctx, dut, 0, value)
    while (rx := await csr_read(ctx, dut, 4)) & BUSY:
        pass
    return rx & 0xFF


def run(body, quad=0, cycles=50000):
    dut = SPIFlash(addr_width=22)
    model = FlashModel(dut)
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    sim.add_process(model.run)
    out = {"model": model}

    async def tb(ctx):
        await csr_write(ctx, dut, 8, quad)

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
    sim.run_until(cycles * 1e-6)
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
def test_registers(quad):
    """Bytes through the registers: chip select by their flags, with reads before and after."""
    async def body(read, ctx, dut, out):
        out["words"] = [await read(0)]
        await send(ctx, dut, 0x9F | START)          # (closes the read)
        out["id"] = [await send(ctx, dut, f) for f in (0, 0, STOP)]
        out["words"].append(await read(1))
        await send(ctx, dut, 0x48)                  # (`start` is not needed for the first)
        for b in (0, 1, 0, 0):
            await send(ctx, dut, b)
        out["security"] = [await send(ctx, dut, 0xFF) for _ in range(5)]
        await send(ctx, dut, 0x35 | START)          # with the last left open
        out["status"] = await send(ctx, dut, STOP)
        out["words"].append(await read(2))
    model, out = run(body, quad)
    assert out["id"] == [0x1F, 0x85, 0x01] and out["status"] == 2
    assert out["security"] == [0xC0, 0xC1, 0xC2, 0xC3, 0xC4]
    assert model.transfers == [b"\x9f\0\0\0", b"\x48\0\1\0\0" + b"\xff" * 5, b"\x35\0"]
    assert out["words"] == [word(0), word(4), word(8)]
    assert model.commands == [(COMMAND[quad], a) for a in (0, 4, 8)]


@pytest.mark.parametrize("quad", [0, 1])
def test_a_byte_beside_reads(quad):
    """A command of one byte at any time in a read, waiting for its data or for the next: both
    get through. The one that runs from the flash itself is such a one."""
    async def body(read, ctx, dut, out):
        out["words"] = []
        for gap in range(0, 130, 3):
            words = []

            ctx.set(dut.bus.adr, 0x10 + gap)
            ctx.set(dut.bus.cyc, 1)
            ctx.set(dut.bus.stb, 1)
            for n in range(gap):                    # part of a read, or all of it
                _, _, ack, dat = await ctx.tick().sample(dut.bus.ack, dut.bus.dat_r)
                if ack:
                    words.append(dat)
                    ctx.set(dut.bus.cyc, 0)
                    ctx.set(dut.bus.stb, 0)
            ctx.set(dut.csr.w_stb, 1)
            for n, b in enumerate((0x06, (START | STOP) >> 8, 0, 0)):
                ctx.set(dut.csr.addr, n)
                ctx.set(dut.csr.w_data, b)
                _, _, ack, dat = await ctx.tick().sample(dut.bus.ack, dut.bus.dat_r)
                if ack:
                    words.append(dat)
                    ctx.set(dut.bus.cyc, 0)
                    ctx.set(dut.bus.stb, 0)
            ctx.set(dut.csr.w_stb, 0)
            for _ in range(400):
                _, _, ack, dat = await ctx.tick().sample(dut.bus.ack, dut.bus.dat_r)
                if ack:
                    words.append(dat)
                    ctx.set(dut.bus.cyc, 0)
                    ctx.set(dut.bus.stb, 0)
            assert words == [word(4 * (0x10 + gap))], gap
        out["n"] = len(range(0, 130, 3))
    model, out = run(body, quad)
    assert model.transfers == [b"\x06"] * out["n"]


@pytest.mark.parametrize("quad", [0, 1])
def test_a_read_waits_for_a_transfer_but_not_for_ever(quad):
    async def body(read, ctx, dut, out):
        await send(ctx, dut, 0x9F | START)
        ctx.set(dut.bus.adr, 0x10)
        ctx.set(dut.bus.cyc, 1)
        ctx.set(dut.bus.stb, 1)
        out["id"] = []
        for flags in (0, 0, STOP):                      # slowly, with a read waiting
            await ctx.tick().repeat(SPIFlash.PATIENCE - 50)
            assert not ctx.get(dut.bus.ack)
            out["id"].append(await send(ctx, dut, flags))
        out["words"] = [await read(0x10)]
        await send(ctx, dut, 0x9F | START)              # and one that nobody ends
        await ctx.tick().repeat(3 * SPIFlash.PATIENCE)
        assert ctx.get(dut.cs)                          # (nor does anything without a read)
        cycles = 0
        ctx.set(dut.bus.adr, 0x20)
        ctx.set(dut.bus.cyc, 1)
        ctx.set(dut.bus.stb, 1)
        ack = 0
        while not ack:
            _, _, ack, dat = await ctx.tick().sample(dut.bus.ack, dut.bus.dat_r)
            cycles += 1
        out["words"].append(dat)
        assert SPIFlash.PATIENCE < cycles < SPIFlash.PATIENCE + 200
    model, out = run(body, quad)
    assert out["id"] == [0x1F, 0x85, 0x01] and out["words"] == [word(0x40), word(0x80)]
    assert model.transfers == [b"\x9f\0\0\0", b"\x9f"]


@pytest.mark.parametrize("quad", [0, 1])
@pytest.mark.parametrize("wren", [0, 1])
@pytest.mark.parametrize("busy", ["idle", "read", "transfer"])
def test_taken_for_a_reboot(quad, wren, busy):
    """At any time in a read, or in a transfer that nobody ends: a WREN of its own if asked for,
    and then nothing more, whatever else is asked for."""
    async def take(ctx, dut, model, after):
        if busy == "read":
            ctx.set(dut.bus.adr, 0x10)
            ctx.set(dut.bus.cyc, 1)
            ctx.set(dut.bus.stb, 1)
        elif busy == "transfer":
            await send(ctx, dut, 0x9F | START)
            await csr_write(ctx, dut, 0, 0)
        await ctx.tick().repeat(after)
        ctx.set(dut.wren, wren)
        ctx.set(dut.take, 1)
        for _ in range(400):
            await ctx.tick()
            if ctx.get(dut.taken):
                break
        else:
            raise AssertionError("not taken")
        await ctx.tick()                            # (for the model to have seen it)
        assert not ctx.get(dut.cs)
        sent = list(model.transfers)
        ctx.set(dut.bus.adr, 0x99)                  # the CPU carries on
        ctx.set(dut.bus.cyc, 1)
        ctx.set(dut.bus.stb, 1)
        await csr_write(ctx, dut, 0, 0x9F | START | STOP)
        for _ in range(300):
            await ctx.tick()
            assert ctx.get(dut.taken) and not ctx.get(dut.cs) and not ctx.get(dut.pulse)
        assert (sent[-1:] == [b"\x06"]) == bool(wren) and sent.count(b"\x06") == wren

    for after in range(1, 130, 9):
        async def body(read, ctx, dut, out):
            await take(ctx, dut, out["model"], after)
            out["done"] = True
        assert run(body, quad, cycles=2000)[1]["done"]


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
    """A cold cache line: 8 command, 8 address and mode, 4 dummy and 64 data clocks, one a cycle,
    and the controller's own 7 cycles. The next line's first two words are there already."""
    async def body(read, ctx, dut, out):
        ctx.set(dut.bus.cyc, 1)
        ctx.set(dut.bus.stb, 1)
        out["cycles"] = []
        for line in range(2):
            cycles = 0
            for n in range(8):
                ctx.set(dut.bus.adr, 0x40 + 8 * line + n)
                ack = 0
                while not ack:
                    _, _, ack = await ctx.tick().sample(dut.bus.ack)
                    cycles += 1
            out["cycles"].append(cycles)
    _, out = run(body, quad=1)
    assert out["cycles"][0] == (8 + 8 + 4 + 64) + 7
    assert out["cycles"][1] <= 64


def test_changing_mode():
    """`quad` changed while a read is open: the read carries on as it began; the next command
    follows the new setting."""
    async def body(read, ctx, dut, out):
        out["words"] = []
        for n, quad in enumerate((1, 0, 1)):
            out["words"].append(await read(0x100 * n))
            await csr_write(ctx, dut, 8, quad)
            out["words"].append(await read(0x100 * n + 1))
        out["words"].append(await read(0x300))
    model, out = run(body)
    assert out["words"] == [word(4 * (0x100 * n + i)) for n in range(3) for i in (0, 1)] + [word(0xC00)]
    assert model.commands == [(0x0B, 0), (0xEB, 0x400), (0x0B, 0x800), (0xEB, 0xC00)]


@pytest.mark.parametrize("quad", [0, 1])
def test_reading_ahead_with_gaps(quad):
    """Sequential reads with gaps of all lengths, so that the words read ahead stop and start at
    every point; now and then one elsewhere, or a write."""
    rng = random.Random(4)
    plan, adr = [], 0
    for _ in range(300):
        adr = rng.randrange(900) if rng.random() < 0.1 else adr + 1
        plan.append((adr, rng.choice((0, 0, 0, rng.randrange(20), rng.randrange(80)))))

    async def body(read, ctx, dut, out):
        out["words"] = []
        for adr, gap in plan:
            for _ in range(gap):
                await ctx.tick()
            if gap == 7:
                await read(adr, write=1)
            out["words"].append(await read(adr))
    _, out = run(body, quad)
    assert out["words"] == [word(4 * adr) for adr, _ in plan]
