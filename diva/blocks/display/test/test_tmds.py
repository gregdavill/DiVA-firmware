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


def run_encoder(stim, gaps, lookahead=True, stall=0.0):
    """Drive the amaranth encoder, inserting `gaps(i)` idle (valid=0) cycles before pixel i.
    With `stall` > 0 the sink randomly drops `o.ready`, so the pipeline has to hold."""
    dut = TMDSEncoder(lookahead=lookahead)
    rng = random.Random(len(stim))
    outputs = []

    async def testbench(ctx):
        def cycle():
            ctx.set(dut.o.ready, int(rng.random() >= stall))
            if ctx.get(dut.o.valid) and ctx.get(dut.o.ready):
                outputs.append(ctx.get(dut.o.payload))

        for i, (d, c, de) in enumerate(stim):
            for _ in range(gaps(i)):
                # Junk on the data lines while not valid must not affect the result.
                ctx.set(dut.i.valid, 0)
                ctx.set(dut.i.payload, {"data": (d * 37 + 11) & 0xff, "c": c ^ 3, "de": 1 - de})
                cycle()
                await ctx.tick()
            ctx.set(dut.i.valid, 1)
            ctx.set(dut.i.payload, {"data": d, "c": c, "de": de})
            while True:
                cycle()
                accepted = ctx.get(dut.i.ready)
                await ctx.tick()
                if accepted:
                    break
        ctx.set(dut.i.valid, 0)
        for _ in range(dut.latency + 3):
            ctx.set(dut.o.ready, 1)
            if ctx.get(dut.o.valid):
                outputs.append(ctx.get(dut.o.payload))
            await ctx.tick()

    sim = Simulator(dut)
    sim.add_clock(1e-8)
    sim.add_testbench(testbench)
    sim.run()
    return outputs


@pytest.mark.parametrize("lookahead", [True, False])
@pytest.mark.parametrize("gap_pattern", ["dense", "hdmi_2_of_5", "random"])
def test_matches_reference(gap_pattern, lookahead):
    stim = make_stimulus(4000, seed=1)
    rng = random.Random(2)
    gaps = {
        "dense":       lambda i: 0,
        "hdmi_2_of_5": lambda i: 1 if i % 2 == 0 else 2,  # 2 pixels every 5 cycles
        "random":      lambda i: rng.randint(0, 3),
    }[gap_pattern]
    got = run_encoder(stim, gaps, lookahead)
    ref = TMDSReferenceEncoder()
    expected = [ref(*s) for s in stim]
    assert len(got) == len(expected)
    for i, (g, e) in enumerate(zip(got, expected)):
        assert g == e, f"pixel {i}: got {g:010b}, expected {e:010b}, stim {stim[i]}"


@pytest.mark.parametrize("lookahead", [True, False])
def test_matches_reference_with_backpressure(lookahead):
    """A stalling sink must hold every stage (and the disparity) without loss or duplication."""
    stim = make_stimulus(3000, seed=5)
    rng = random.Random(6)
    got = run_encoder(stim, lambda i: rng.randint(0, 2), lookahead, stall=0.4)
    ref = TMDSReferenceEncoder()
    expected = [ref(*s) for s in stim]
    assert got == expected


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


def test_matches_litex():
    """Cycle-compare against LiteX's migen TMDSEncoder (4-cycle latency, no valid)."""
    migen = pytest.importorskip("migen")
    from litex.soc.cores.code_tmds import TMDSEncoder as LiteXTMDSEncoder

    stim = make_stimulus(3000, seed=4)
    dut = LiteXTMDSEncoder()
    outputs = []

    def gen():
        for d, c, de in stim:
            yield dut.d.eq(d)
            yield dut.c.eq(c)
            yield dut.de.eq(de)
            yield
            outputs.append((yield dut.out))
        for _ in range(6):
            yield
            outputs.append((yield dut.out))

    migen.run_simulation(dut, gen())
    # migen samples after the clock edge, so outputs[k] holds the symbol for stim[k - 4].
    litex = outputs[4:4 + len(stim)]
    ours = run_encoder(stim, lambda i: 0)
    assert ours == litex
