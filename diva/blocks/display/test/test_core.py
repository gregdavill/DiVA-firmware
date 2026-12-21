import pytest
from amaranth import *
from amaranth.sim import Simulator

from diva.blocks.display.core import TMDS_CLOCK_WORD, DVICore
from diva.blocks.display.pattern import BAR_COLOURS, ColourBars
from diva.blocks.display.timing import VIDEO_720P60, VideoTiming
from diva.blocks.display.tmds import TMDSReferenceEncoder, tmds_decode


TINY = VideoTiming("tiny", 0, 24, 2, 3, 3, 4, 1, 1, 2)


def expected_raster(t):
    """One frame of (de, hsync, vsync, r, g, b) in raster order, as the core should produce it."""
    bar_width = t.h_active // len(BAR_COLOURS)
    total = t.h_total * t.v_total
    # vsync starts on the hsync leading edge of its first line and lasts v_sync lines.
    vs_start = (t.v_active + t.v_front) * t.h_total + t.h_active + t.h_front
    frame = []
    for v in range(t.v_total):
        for h in range(t.h_total):
            de = h < t.h_active and v < t.v_active
            hs = (t.h_active + t.h_front <= h < t.h_active + t.h_front + t.h_sync) == t.h_sync_pos
            vs = (((v * t.h_total + h) - vs_start) % total < t.v_sync * t.h_total) == t.v_sync_pos
            if not de:
                rgb = None
            elif h in (0, t.h_active - 1) or v in (0, t.v_active - 1):
                rgb = (0xff, 0xff, 0xff)
            else:
                rgb = BAR_COLOURS[min(h // bar_width, len(BAR_COLOURS) - 1)]
            frame.append((de, int(hs), int(vs), rgb))
    return frame


class _BarsCore(Elaboratable):
    """``DVICore`` with a ``ColourBars`` closing its ``timing`` -> ``pixels`` loop, as an app would."""
    def __init__(self, t):
        self.core = DVICore(t)
        self.bars = ColourBars(t)

    def elaborate(self, platform):
        m = Module()
        m.submodules.core = core = self.core
        m.submodules.bars = bars = self.bars
        m.d.comb += [bars.i.eq(core.timing), core.pixels.eq(bars.o)]
        return m


def simulate(t, cycles):
    dut = _BarsCore(t)
    lanes = [[] for _ in range(4)]
    ce_pattern = []

    async def testbench(ctx):
        for _ in range(cycles):
            await ctx.tick()
            ce_pattern.append(ctx.get(dut.core.timing.valid))
            for n in range(4):
                word = ctx.get(dut.core.lanes[n])
                lanes[n].extend((word >> b) & 1 for b in range(4))

    sim = Simulator(dut)
    sim.add_clock(1 / 185.625e6)
    sim.add_testbench(testbench)
    sim.run()
    return lanes, ce_pattern


def to_symbols(bits, offset):
    return [sum(b << i for i, b in enumerate(bits[k:k + 10]))
            for k in range(offset, len(bits) - 9, 10)]


@pytest.fixture(scope="module")
def tiny_run():
    t = TINY
    cycles = int(3 * t.h_total * t.v_total * 2.5)
    return simulate(t, cycles)


def test_pixel_strobe_is_2_of_5(tiny_run):
    _, ce = tiny_run
    for k in range(0, len(ce) - 5, 5):
        assert sum(ce[k:k + 5]) == 2


def test_clock_lane(tiny_run):
    lanes, _ = tiny_run
    bits = lanes[3][100:]
    offsets = [k for k in range(10) if to_symbols(bits, k)[:50] == [TMDS_CLOCK_WORD] * 50]
    assert len(offsets) == 1
    assert set(to_symbols(bits, offsets[0])) == {TMDS_CLOCK_WORD}


def test_end_to_end_decode(tiny_run):
    t = TINY
    lanes, _ = tiny_run
    skip = 100  # pipeline start-up
    offset = next(k for k in range(10) if to_symbols(lanes[3][skip:], k)[0] == TMDS_CLOCK_WORD)
    symbols = [to_symbols(lanes[n][skip:], offset) for n in range(3)]

    decoded = []
    for s0, s1, s2 in zip(*symbols):
        d0, d1, d2 = tmds_decode(s0), tmds_decode(s1), tmds_decode(s2)
        if d0[0] == "ctl":
            assert d1 == ("ctl", 0) and d2 == ("ctl", 0), "channels disagree on blanking"
            decoded.append((False, d0[1] & 1, d0[1] >> 1, None))
        else:
            assert d1[0] == "data" and d2[0] == "data", "channels disagree on active video"
            decoded.append((True, None, None, (d2[1], d1[1], d0[1])))

    frame = expected_raster(t)
    total = len(frame)
    # Locate the decoded stream within the (cyclic) raster.
    def matches(start):
        for i, got in enumerate(decoded):
            de, hs, vs, rgb = frame[(start + i) % total]
            if got[0] != de:
                return False
            if de and got[3] != rgb:
                return False
            if not de and (got[1], got[2]) != (hs, vs):
                return False
        return True
    starts = [s for s in range(total) if matches(s)]
    assert len(decoded) > 2 * total
    assert len(starts) == 1, f"decoded stream does not match the raster (candidates {starts})"

    # Symbols must be bit-exact with the reference encoder once the first blanking period has
    # reset its running disparity.
    start = starts[0]
    first_blank = next(i for i, d in enumerate(decoded) if not d[0])
    colour_of = [lambda rgb: rgb[2], lambda rgb: rgb[1], lambda rgb: rgb[0]]
    for n in range(3):
        ref = TMDSReferenceEncoder()
        for i in range(first_blank, len(decoded)):
            de, hs, vs, rgb = frame[(start + i) % total]
            c = (vs << 1 | hs) if n == 0 else 0
            expected = ref(colour_of[n](rgb) if de else 0, c, de)
            assert symbols[n][i] == expected, f"lane {n} symbol {i}"


def test_720p_parameters():
    t = VIDEO_720P60
    assert (t.h_total, t.v_total) == (1650, 750)
    assert t.refresh == pytest.approx(60.0)
    # 10 bits per pixel, DDR on ECLK, SCLK = ECLK / 2.
    eclk = t.pixel_clock * 10 / 2
    assert eclk == pytest.approx(371.25e6)
    assert eclk / 2 == pytest.approx(185.625e6)
