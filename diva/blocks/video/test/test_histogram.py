import random

from amaranth.sim import Simulator

from diva.blocks.video.histogram import Histogram


def model(values, lo, shift):
    bins = [0] * 256
    for v in values:
        b = (v - lo) >> shift if v >= lo else 0
        bins[min(255, max(0, b))] += 1
    return bins


def test_histogram():
    dut = Histogram(cpu_domain="sync")
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    rng = random.Random(5)
    frames = [
        [rng.randrange(1000, 9000) for _ in range(500)],
        [5000] * 300 + [rng.randrange(0, 65536) for _ in range(200)],   # runs of one bin
        [rng.choice((1200, 1201, 8000)) for _ in range(500)],
        [9000] + [1000] * 499, [1000] * 499 + [9000],       # the hottest first, and last
    ]
    results = []

    async def tb(ctx):
        ctx.set(dut.lo, 1000)
        ctx.set(dut.shift, 5)
        for f, values in enumerate(frames):
            for n, v in enumerate(values):
                ctx.set(dut.valid, f == 1 or rng.random() < 0.7 or n == 0)   # gaps, and none
                ctx.set(dut.value, v)
                ctx.set(dut.first, n == 0)
                ctx.set(dut.last, n == len(values) - 1)
                while True:
                    valid = ctx.get(dut.valid)
                    await ctx.tick()
                    if valid:
                        break
                    ctx.set(dut.valid, 1)
            ctx.set(dut.valid, 0)
            await ctx.tick().repeat(300)          # the gap: publish and clear
            assert ctx.get(dut.frames) == f + 1
            counts = []
            for b in range(256):
                ctx.set(dut.cpu_addr, b)
                await ctx.tick().repeat(2)
                counts.append(ctx.get(dut.cpu_count))
            results.append((counts, ctx.get(dut.min), ctx.get(dut.max),
                            ctx.get(dut.max_at)))
        # A frame that starts while a bank is being cleared is not counted.
        for n in range(3):
            ctx.set(dut.valid, 1)
            ctx.set(dut.first, n == 0)
            ctx.set(dut.last, n == 2)
            await ctx.tick()
        ctx.set(dut.valid, 1)
        ctx.set(dut.first, 1)
        ctx.set(dut.last, 0)
        await ctx.tick().repeat(3)
        ctx.set(dut.valid, 1)
        ctx.set(dut.first, 1)
        await ctx.tick()
        ctx.set(dut.valid, 0)
        assert ctx.get(dut.missed) >= 1
    sim.add_testbench(tb)
    sim.run()
    for values, (counts, lo, hi, at) in zip(frames, results):
        assert counts == model(values, 1000, 5)
        assert (lo, hi) == (min(values), max(values))
        assert at == values.index(max(values))
