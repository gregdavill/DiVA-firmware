"""HyperRAMCore against a word-level HyperRAM model (four beats per `hr` cycle, no PHY)."""

import random

import pytest
from amaranth.sim import Simulator

from diva.blocks.hyperram import HyperRAMCore

WRITE_DATA_CYCLE = 7   # cycles after the first command cycle that write data goes out
READ_DATA_CYCLE = 8    # ... and that the model starts returning read data


class HyperRAMModel:
    """Decodes the command from the first two clocked cycles, takes write data
    `WRITE_DATA_CYCLE` cycles after the first, and returns read data from cycle
    `READ_DATA_CYCLE`, starting `offset` beats into that cycle, with RWDS high on each
    halfword's first beat. Memory is a dict of halfword address -> (hi, lo) bytes."""

    def __init__(self, dut, *, offset=2, respond=True):
        self.dut, self.phy = dut, dut.phy
        self.offset = offset
        self.respond = respond
        self.mem = {}
        self.regs = {0x0: 0x0C81, 0x1: 0x0001, 0x800: 0x8F1F, 0x801: 0xFFC1}
        self.commands = []

    async def run(self, ctx):
        phy = self.phy
        n = None     # cycles since the command started, while selected
        ca = 0
        beats = []   # (dq, rwds) still to send, one per beat
        while True:
            _, _, cs_n, clk_en, dq_o, rwds_o = await ctx.tick().sample(
                phy.cs_n, phy.clk_en, phy.dq_o, phy.rwds_o)
            if cs_n:
                n, beats = None, []
            elif n is None and clk_en:
                n, ca = 0, dq_o << 16
            elif n is not None:
                n += 1
            if n == 1:
                ca |= dq_o >> 16
                read = bool(ca >> 47 & 1)
                regs = bool(ca >> 46 & 1)
                half = (ca >> 16 & ((1 << 29) - 1)) << 3 | (ca & 7)
                self.commands.append((read, half, ca))
                if regs and not read:
                    self.regs[half] = dq_o & 0xFFFF   # no latency: straight after the command
                if read and self.respond:
                    beats = [(0, 0)] * self.offset
                    for k in range(600):   # as many halfwords as a burst may take
                        if regs:
                            v = self.regs.get(half + k, 0xEEEE)
                            hi, lo = v >> 8, v & 0xFF
                        else:
                            hi, lo = self.mem.get(half + k, (0xEE, 0xEE))
                        beats += [(hi, 1), (lo, 0)]
            if n is not None and n >= WRITE_DATA_CYCLE and clk_en and not self.commands[-1][0] \
                    and not self.commands[-1][2] >> 46 & 1:
                half = self.commands[-1][1] + 2 * (n - WRITE_DATA_CYCLE)
                b = [(dq_o >> s) & 0xFF for s in (24, 16, 8, 0)]
                m = [(rwds_o >> s) & 1 for s in (3, 2, 1, 0)]
                for h in range(2):
                    old = list(self.mem.get(half + h, (0, 0)))
                    for j in range(2):
                        if not m[2 * h + j]:
                            old[j] = b[2 * h + j]
                    self.mem[half + h] = tuple(old)
            # Inputs for the next cycle.
            dq = rwds = 0
            if n is not None and n + 1 >= READ_DATA_CYCLE and beats:
                cur, beats = beats[:4], beats[4:]
                cur += [(0, 0)] * (4 - len(cur))
                for (d, r), s in zip(cur, (24, 16, 8, 0)):
                    dq |= d << s
                    rwds |= r << (s // 8)
            ctx.set(phy.dq_i, dq)
            ctx.set(phy.rwds_i, rwds)


def run(model_kw, body):
    dut = HyperRAMCore(addr_width=21)
    model = HyperRAMModel(dut, **model_kw)
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    sim.add_process(model.run)
    results = {}

    async def tb(ctx):
        bus = dut.bus

        async def access(adr, data=None, sel=0xF):
            ctx.set(bus.adr, adr)
            ctx.set(bus.we, data is not None)
            ctx.set(bus.dat_w, data or 0)
            ctx.set(bus.sel, sel)
            ctx.set(bus.cyc, 1)
            ctx.set(bus.stb, 1)
            for _ in range(100):
                _, _, ack, dat_r = await ctx.tick().sample(bus.ack, bus.dat_r)
                if ack:
                    break
            else:
                raise AssertionError("no ack")
            ctx.set(bus.cyc, 0)
            ctx.set(bus.stb, 0)
            await ctx.tick()
            return dat_r

        async def burst(adr, data=None, n=None, pause_at=None):
            """An incrementing burst of `n` words (or len(data)); returns the words read."""
            n = len(data) if data is not None else n
            out = []
            ctx.set(bus.we, data is not None)
            ctx.set(bus.sel, 0xF)
            ctx.set(bus.cyc, 1)
            k = 0
            while k < n:
                ctx.set(bus.stb, k != pause_at)
                ctx.set(bus.adr, adr + k)
                ctx.set(bus.cti, 0b111 if k == n - 1 else 0b010)
                ctx.set(bus.dat_w, data[k] if data is not None else 0)
                _, _, ack, dat_r = await ctx.tick().sample(bus.ack, bus.dat_r)
                if k == pause_at:
                    pause_at = None
                    for _ in range(30):
                        await ctx.tick()
                    continue
                if ack:
                    out.append(dat_r)
                    k += 1
            ctx.set(bus.cyc, 0)
            ctx.set(bus.stb, 0)
            ctx.set(bus.cti, 0)
            await ctx.tick()
            return out

        access.burst = burst
        await body(access, results, ctx, dut)
    sim.add_testbench(tb)
    sim.run_until(5e-3)
    return model, results


def test_command_address():
    async def body(access, results, ctx, dut):
        await access(0x12345, 0xA1B2C3D4)
        await access(0x00007)
    model, _ = run({}, body)
    (r0, h0, ca0), (r1, h1, ca1) = model.commands
    assert (r0, h0) == (False, 0x12345 * 2)
    assert (r1, h1) == (True, 7 * 2)
    assert ca0 >> 45 & 1 and ca1 >> 45 & 1   # linear burst
    assert not ca0 >> 46 & 1                 # memory space


def test_round_trip_and_byte_selects():
    rng = random.Random(1)
    words = {rng.randrange(1 << 21): rng.getrandbits(32) for _ in range(12)}

    async def body(access, results, ctx, dut):
        for adr, val in words.items():
            await access(adr, val)
        await access(100, 0x11223344)
        await access(100, 0xAABBCCDD, sel=0b0101)
        results["read"] = {adr: await access(adr) for adr in words}
        results["masked"] = await access(100)
    model, results = run({}, body)
    assert results["read"] == words
    assert results["masked"] == 0x11BB33DD
    # Bytes 3, 2 of a word are halfword 2n; bytes 1, 0 are halfword 2n+1.
    assert model.mem[200] == (0x11, 0xBB) and model.mem[201] == (0x33, 0xDD)


@pytest.mark.parametrize("offset", [0, 1, 3])
def test_misaligned_reads_are_wrong(offset):
    # Only a halfword boundary mid-cycle (offset 2) reads right: what calibration finds.
    async def body(access, results, ctx, dut):
        await access(5, 0xCAFEF00D)
        results["read"] = await access(5)
    _, results = run({"offset": offset}, body)
    assert results["read"] != 0xCAFEF00D


def test_read_timeout_acks_and_counts():
    async def body(access, results, ctx, dut):
        results["read"] = await access(3)
        await access(4)
        results["timeouts"] = ctx.get(dut.timeouts)
    _, results = run({"respond": False}, body)
    assert results["timeouts"] == 2


def test_register_space():
    async def body(access, results, ctx, dut):
        await access(0x800, 0x1234)              # memory: word 0x800
        ctx.set(dut.reg_space, 1)
        results["id0"] = await access(0x0)
        results["cr0"] = await access(0x800)
        await access(0x801, 0xABCD8F17)          # CR1: bits 15:0
        results["cr1"] = await access(0x801)
        ctx.set(dut.reg_space, 0)
        results["mem"] = await access(0x800)
    model, results = run({}, body)
    assert results["id0"] & 0xFFFF == 0x0C81
    assert results["cr0"] & 0xFFFF == 0x8F1F
    assert model.regs[0x801] == 0x8F17
    assert results["cr1"] & 0xFFFF == 0x8F17
    assert results["mem"] == 0x1234               # memory untouched by register accesses
    reg_cmds = [c for c in model.commands if c[2] >> 46 & 1]
    assert [(r, h) for r, h, _ in reg_cmds] == [(True, 0), (True, 0x800), (False, 0x801),
                                               (True, 0x801)]


def test_bursts():
    rng = random.Random(4)
    short = [rng.getrandbits(32) for _ in range(16)]
    long = [rng.getrandbits(32) for _ in range(200)]

    async def body(access, results, ctx, dut):
        await access.burst(0x100, short)
        results["short"] = await access.burst(0x100, n=16)
        await access.burst(0x1000, long)
        results["long"] = await access.burst(0x1000, n=200)
        results["single"] = await access(0x105)
    model, results = run({}, body)
    assert results["short"] == short
    assert results["long"] == long
    assert results["single"] == short[5]
    starts = [h // 2 for _, h, _ in model.commands]
    # One command per burst, the 200-word bursts split at MAX_BURST.
    cap = HyperRAMCore.MAX_BURST
    assert starts == [0x100, 0x100, 0x1000, 0x1000 + cap, 0x1000, 0x1000 + cap, 0x105]


def test_paused_bursts_lose_nothing():
    data = list(range(0x1000, 0x1000 + 40))

    async def body(access, results, ctx, dut):
        await access.burst(0x200, data, pause_at=10)
        results["read"] = await access.burst(0x200, n=40, pause_at=25)
        results["after"] = await access(0x200 + 40)   # never written: the model's fill
    model, results = run({}, body)
    assert results["read"] == data
    assert results["after"] == 0xEEEEEEEE

