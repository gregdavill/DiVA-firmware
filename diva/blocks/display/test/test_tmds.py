import random

import pytest
from amaranth.sim import Simulator

from diva.blocks.display.tmds import CONTROL_TOKENS, TMDSEncoder, TMDSReferenceEncoder, tmds_decode


def make_stimulus(n, seed=0):
    """Pixels with random de bursts, including all-zero/all-one runs that stress disparity."""
    rng = random.Random(seed)
    stim = []
    while len(stim) < n:
        de = rng.random() < 0.8
        run = rng.randint(1, 64)
        kind = rng.choice(["rand", "rand", "const", "alt"])
        const = rng.choice([0x00, 0xff, 0x10, 0xef, 0x55, rng.randrange(256)])
        for i in range(run):
            if kind == "rand":
                d = rng.randrange(256)
            elif kind == "const":
                d = const
            else:
                d = const if i & 1 else const ^ 0xff
            stim.append((d, rng.randrange(4), int(de)))
    return stim[:n]


def run_encoder(stims, gaps):
    """Drive one channel per stimulus, with ``gaps(i)`` (at least one) idle cycles after pixel i.
    Returns each channel's symbols and the latencies seen."""
    dut = TMDSEncoder(len(stims))
    outputs = [[] for _ in stims]
    sent, latencies = [], set()
    cycle = 0

    async def testbench(ctx):
        async def tick():
            nonlocal cycle
            if ctx.get(dut.o_valid):
                latencies.add(cycle - sent[len(outputs[0])])
                for n, out in enumerate(outputs):
                    out.append(ctx.get(dut.o[n]))
            await ctx.tick()
            cycle += 1

        for i, pixel in enumerate(zip(*stims)):
            ctx.set(dut.valid, 1)
            for n, (d, c, de) in enumerate(pixel):
                ctx.set(dut.i[n], {"data": d, "c": c, "de": de})
            sent.append(cycle)
            await tick()
            ctx.set(dut.valid, 0)
            for n, (d, c, de) in enumerate(pixel):
                # Junk on the data lines while not valid must not affect the result.
                ctx.set(dut.i[n], {"data": (d * 37 + 11) & 0xff, "c": c ^ 3, "de": 1 - de})
            for _ in range(gaps(i)):
                await tick()
        for _ in range(dut.LATENCY + 3):
            await tick()

    sim = Simulator(dut)
    sim.add_clock(1e-8)
    sim.add_testbench(testbench)
    sim.run()
    return outputs, latencies


@pytest.mark.parametrize("gap_pattern", ["densest", "hdmi_2_of_5", "random"])
def test_matches_reference(gap_pattern):
    stims = [make_stimulus(4000, seed=seed) for seed in (1, 5, 7)]
    rng = random.Random(2)
    gaps = {
        "densest":     lambda i: 1,
        "hdmi_2_of_5": lambda i: 1 if i % 2 == 0 else 2,  # 2 pixels every 5 cycles
        "random":      lambda i: rng.randint(1, 4),
    }[gap_pattern]
    outputs, latencies = run_encoder(stims, gaps)
    assert latencies == {TMDSEncoder.LATENCY}
    for n, (stim, got) in enumerate(zip(stims, outputs)):
        ref = TMDSReferenceEncoder()
        expected = [ref(*s) for s in stim]
        assert len(got) == len(expected)
        for i, (g, e) in enumerate(zip(got, expected)):
            assert g == e, (f"channel {n} pixel {i}: got {g:010b}, expected {e:010b}, "
                            f"stim {stim[i]}")


def test_reference_roundtrip_and_dc_balance():
    ref = TMDSReferenceEncoder()
    stim = make_stimulus(20000, seed=3)
    disparity = 0
    for d, c, de in stim:
        sym = ref(d, c, de)
        assert tmds_decode(sym) == (("data", d) if de else ("ctl", c))
        if de:
            disparity += 2 * bin(sym).count("1") - 10
            assert -8 <= ref.cnt <= 8
        else:
            disparity = 0
    # Control tokens are balanced-ish; data periods must stay bounded.
    assert abs(disparity) <= 16
