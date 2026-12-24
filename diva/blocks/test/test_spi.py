"""The SPI serialiser, against a device that answers each clock from a list."""

import random

from amaranth.sim import Simulator

from diva.blocks.spi import PulsedClock, Serialiser, SINGLE_OE


def phase(data=0, clocks=8, *, wide=0, oe=SINGLE_OE, fast=0, capture=0, wide_in=0):
    return dict(data=data, clocks=clocks, wide=wide, oe=oe, fast=fast, capture=capture,
                wide_in=wide_in)


def run(phases, answers, *, gaps=None, cycles=600):
    """What is sent, a (cycle, dq_o, dq_oe) a clock, and received, an `rx` a phase."""
    dut = Serialiser()
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    sent, received = [], []

    async def device(ctx):
        late, answer = [0] * dut.LATENCY, iter(answers)
        now, n = next(answer), 0            # the line's value in a clock is there from its start
        ctx.set(dut.dq_i, 0)
        async for _, _, pulse, o, oe, done, rx in ctx.tick().sample(
                dut.pulse, dut.dq_o, dut.dq_oe, dut.rx_done, dut.rx):
            if pulse:
                sent.append((n, o, oe))
                now = next(answer, 0)
            if done:
                received.append(rx)
            late.append(now)
            ctx.set(dut.dq_i, late.pop(0))
            n += 1
    sim.add_process(device)

    async def tb(ctx):
        for i, p in enumerate(phases):
            for _ in range(gaps[i] if gaps else 0):
                await ctx.tick()
            ctx.set(dut.phases.payload, p)
            ctx.set(dut.phases.valid, 1)
            await ctx.tick().until(dut.phases.ready)
            ctx.set(dut.phases.valid, 0)
    sim.add_testbench(tb)
    sim.run_until(cycles * 1e-6)
    return sent, received


def test_quad_read_has_no_gaps():
    """A command on one line, an address on four, a turnaround, and two words in."""
    words = 0x12345678, 0x9ABCDEF0
    nibbles = [w >> 28 - 4 * i & 15 for w in words for i in range(8)]
    sent, received = run([phase(0xEB << 24, fast=1), phase(0x00C0D100, wide=1, oe=15, fast=1),
                          phase(clocks=4, oe=0, fast=1),
                          *[phase(oe=0, fast=1, capture=1, wide_in=1)] * 2],
                         [0] * 20 + nibbles)
    assert [n for n, *_ in sent] == list(range(sent[0][0], sent[0][0] + 36))
    assert [o & 1 for _, o, _ in sent[:8]] == [1, 1, 1, 0, 1, 0, 1, 1]
    assert all(o & 0b1100 == 0b1100 and oe == SINGLE_OE for _, o, oe in sent[:8])
    assert [(o, oe) for _, o, oe in sent[8:16]] == [(d, 15) for d in (0, 0, 12, 0, 13, 1, 0, 0)]
    assert all(oe == 0 for *_, oe in sent[16:])
    assert received == list(words)


def test_bytes_on_one_line():
    """Slow phases of 8 clocks, close together and apart, each answered."""
    rng = random.Random(6)
    out, back = ([rng.randrange(256) for _ in range(12)] for _ in range(2))
    sent, received = run([phase(b << 24, capture=1) for b in out],
                         [(b >> 7 - i & 1) << 1 for b in back for i in range(8)],
                         gaps=[rng.choice((0, 0, 1, 2, 30)) for _ in out])
    assert [o & 1 for _, o, _ in sent] == [b >> 7 - i & 1 for b in out for i in range(8)]
    assert all(b - a >= 2 for (a, *_), (b, *_) in zip(sent, sent[1:]))
    assert [r & 0xFF for r in received] == back


def test_abort():
    dut = Serialiser()
    sim = Simulator(dut)
    sim.add_clock(1e-6)

    async def tb(ctx):
        for after in range(1, 14):
            ctx.set(dut.phases.payload, phase(oe=0, fast=1, capture=1, wide_in=1))
            ctx.set(dut.phases.valid, 1)
            await ctx.tick()
            ctx.set(dut.phases.valid, 0)
            for _ in range(after):
                await ctx.tick()
            ctx.set(dut.abort, 1)
            await ctx.tick()
            ctx.set(dut.abort, 0)
            for _ in range(12):
                assert not ctx.get(dut.pulse) and not ctx.get(dut.rx_done)
                assert ctx.get(dut.phases.ready) and ctx.get(dut.dq_oe) == SINGLE_OE
                await ctx.tick()
    sim.add_testbench(tb)
    sim.run()


def test_pulsed_clock():
    """High in the second half of each cycle with `pulse`, and only then."""
    dut = PulsedClock()
    sim = Simulator(dut)
    sim.add_clock(1e-6, phase=0)            # `sync` rises at 0, 1 us, ...
    seen = []
    pulses = [0, 1, 1, 0, 1, 0, 0, 1, 1, 1, 0, 0]

    async def tb(ctx):
        await ctx.tick()
        for p in pulses:
            ctx.set(dut.pulse, p)
            await ctx.delay(0.25e-6)
            first = ctx.get(dut.o)
            await ctx.delay(0.5e-6)
            seen.append((first, ctx.get(dut.o)))
            await ctx.tick()
    sim.add_testbench(tb)
    sim.run()
    assert seen == [(0, p) for p in pulses]
