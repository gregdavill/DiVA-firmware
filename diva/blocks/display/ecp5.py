"""ECP5 DDRX2 (ODDRX2F) clocking and output PHY for DVI.

Clock tree (TN-02035 "GDDRX2_TX.ECLK.Aligned"):

    clkin --> EHXPLLL [--> EHXPLLL] --CLKOP--> ECLKSYNCB --ECLK--+--> ODDRX2F.ECLK (x4)
                                                                 +--> CLKDIVF /2 --SCLK--> fabric,
                                                                                   ODDRX2F.SCLK

ODDRX2F is only available on the left and right banks (2, 3, 6, 7), and all lanes of one
interface must share an ECLK, so put all four TMDS pairs in one left/right bank.

"""

from dataclasses import dataclass
from fractions import Fraction

from amaranth import *
from amaranth.lib import io
from amaranth.lib.cdc import FFSynchronizer


from .core import DVICore


__all__ = ["PLLStage", "ecp5_pll_config", "ECP5PLLStage", "DDRX2Clocking", "ECP5DVITransmitter"]


# ECP5 family data sheet FPGA-DS-02012 v3.4, table 3.23; divider ranges as used by prjtrellis.
PFD_RANGE    = (10e6, 400e6)
VCO_RANGE    = (400e6, 800e6)
FOUT_RANGE   = (3.125e6, 400e6)
CLKI_DIVS    = range(1, 129)
CLKFB_DIVS   = range(1, 81)
CLKOP_DIVS   = range(1, 129)


@dataclass(frozen=True)
class PLLStage:
    f_in:      float
    clki_div:  int
    clkfb_div: int
    clkop_div: int

    @property
    def f_out(self):
        return self.f_in * self.clkfb_div / self.clki_div

    @property
    def f_vco(self):
        return self.f_out * self.clkop_div


def _single_stage(f_in, f_out):
    """Best single EHXPLLL (internal CLKOP feedback) for f_out; returns (error, stage)."""
    best = None
    for clki in CLKI_DIVS:
        if not PFD_RANGE[0] <= f_in / clki <= PFD_RANGE[1]:
            continue
        ratio = Fraction(f_out / f_in).limit_denominator(1 << 20) * clki
        for fb in {max(1, int(ratio)), int(ratio) + 1}:
            if fb not in CLKFB_DIVS:
                continue
            fo = f_in * fb / clki
            if not FOUT_RANGE[0] <= fo <= FOUT_RANGE[1]:
                continue
            ops = [op for op in CLKOP_DIVS if VCO_RANGE[0] <= fo * op <= VCO_RANGE[1]]
            if not ops:
                continue
            # Prefer the highest VCO frequency (lowest jitter).
            stage = PLLStage(f_in, clki, fb, max(ops))
            err = abs(fo - f_out)
            if best is None or err < best[0]:
                best = (err, stage)
    return best


def ecp5_pll_config(f_in, f_out, *, max_stages=2, tolerance=1.0):
    """PLL stages producing f_out from f_in, trying a second cascaded PLL if a single one can't get
    within ``tolerance`` Hz. Returns a list of :class:`PLLStage`."""
    best = _single_stage(f_in, f_out)
    if best is not None and best[0] <= tolerance or max_stages == 1:
        if best is None:
            raise ValueError(f"no single-PLL solution for {f_out / 1e6} MHz")
        return [best[1]]
    candidates = [] if best is None else [(best[0], [best[1]])]
    seen = set()
    for clki in CLKI_DIVS:
        if not PFD_RANGE[0] <= f_in / clki <= PFD_RANGE[1]:
            continue
        for fb in CLKFB_DIVS:
            f_mid = f_in * fb / clki
            if f_mid in seen or not FOUT_RANGE[0] <= f_mid <= FOUT_RANGE[1]:
                continue
            seen.add(f_mid)
            ops = [op for op in CLKOP_DIVS if VCO_RANGE[0] <= f_mid * op <= VCO_RANGE[1]]
            if not ops:
                continue
            second = _single_stage(f_mid, f_out)
            if second is None:
                continue
            candidates.append((second[0], [PLLStage(f_in, clki, fb, max(ops)), second[1]]))
    if not candidates:
        raise ValueError(f"no PLL solution for {f_out / 1e6} MHz from {f_in / 1e6} MHz")
    return min(candidates, key=lambda c: (c[0], len(c[1])))[1]


class ECP5PLLStage(Elaboratable):
    """One EHXPLLL using CLKOP only, with internal feedback: one stage of a (possibly cascaded)
    ECLK chain."""
    def __init__(self, stage, clkin, *, reset=C(0)):
        self.stage = stage
        self.clkin = clkin
        self.reset = reset
        self.clkop = Signal()
        self.lock = Signal()

    def elaborate(self, platform):
        m = Module()
        s = self.stage
        m.submodules.pll = Instance("EHXPLLL",
            a_FREQUENCY_PIN_CLKI=f"{s.f_in / 1e6:.6f}",
            a_FREQUENCY_PIN_CLKOP=f"{s.f_out / 1e6:.6f}",
            a_ICP_CURRENT="12",
            a_LPF_RESISTOR="8",
            a_MFG_ENABLE_FILTEROPAMP="1",
            a_MFG_GMCREF_SEL="2",
            p_PLLRST_ENA="ENABLED",
            p_INTFB_WAKE="DISABLED",
            p_STDBY_ENABLE="DISABLED",
            p_DPHASE_SOURCE="DISABLED",
            p_OUTDIVIDER_MUXA="DIVA",
            p_OUTDIVIDER_MUXB="DIVB",
            p_OUTDIVIDER_MUXC="DIVC",
            p_OUTDIVIDER_MUXD="DIVD",
            p_CLKI_DIV=s.clki_div,
            p_CLKOP_ENABLE="ENABLED",
            p_CLKOP_DIV=s.clkop_div,
            p_CLKOP_CPHASE=s.clkop_div - 1,
            p_CLKOP_FPHASE=0,
            p_FEEDBK_PATH="INT_OP",
            p_CLKFB_DIV=s.clkfb_div,
            i_CLKI=self.clkin,
            i_RST=self.reset,
            i_STDBY=0,
            i_PHASESEL0=0,
            i_PHASESEL1=0,
            i_PHASEDIR=1,
            i_PHASESTEP=1,
            i_PHASELOADREG=1,
            i_PLLWAKESYNC=0,
            i_ENCLKOP=0,
            o_CLKOP=self.clkop,
            o_LOCK=self.lock,
        )
        return m


class DDRX2Clocking(Elaboratable):
    """PLL(s) -> ECLKSYNCB -> ECLK, CLKDIVF -> SCLK, plus the GDDRX2 TX start-up sequence.

    The sequencer runs in ``init_domain`` (a free-running clock, e.g. the board oscillator) and
    follows the GDDR_SYNC behaviour from TN-02035: after PLL lock, stop ECLK, reset CLKDIVF and
    all ODDRX2Fs, release the reset while ECLK is stopped, then restart ECLK. That makes the
    dividers and every serializer start on the same ECLK edge. Creates the reset-less ``sclk``
    domain, whose clock only starts once the sequence releases CLKDIVF.

    ``f_in`` is the frequency of ``init_domain``'s clock, which feeds the first PLL. With
    ``max_stages=1`` a single EHXPLLL is used and the nearest reachable ECLK is accepted (read
    the achieved rate back from ``f_eclk``) -- for a board whose other PLL is spoken for.
    """
    STEP = 8  # init_domain cycles between sequence steps

    def __init__(self, f_in, f_eclk, *, init_domain="sync", max_stages=2, stages=None,
                 clkin=None, step=None):
        # `stages` and `clkin` (a fabric clock, e.g. an NCO's): a given PLL chain, fed from
        # that rather than `init_domain`'s clock.
        self.stages = stages or ecp5_pll_config(f_in, f_eclk, max_stages=max_stages)
        self.clkin = clkin
        if step is not None:
            self.STEP = step
        self.f_eclk = self.stages[-1].f_out
        self.f_sclk = self.f_eclk / 2
        self.margin = 1.0       # on the constraints: over 1 where the reference can be set faster
        self.init_domain = init_domain

        self.eclk = Signal()
        self.ddr_rst = Signal(init=1)
        self.ready = Signal()
        # Hold the serializers stopped until this is set (e.g. until the I/O bank is powered).
        self.start = Signal(init=1)

    def elaborate(self, platform):
        m = Module()

        clk = self.clkin if self.clkin is not None else ClockSignal(self.init_domain)
        reset = C(0)
        locks = []
        for n, stage in enumerate(self.stages):
            pll = m.submodules[f"pll{n}"] = ECP5PLLStage(stage, clk, reset=reset)
            clk = pll.clkop
            locks.append(pll.lock)
            # Hold the next PLL in reset until its reference is stable.
            reset = ~pll.lock

        stop = Signal()
        m.submodules.eclksync = Instance("ECLKSYNCB",
            i_ECLKI=clk,
            i_STOP=stop,
            o_ECLKO=self.eclk,
        )
        sclk = Signal()
        m.submodules.clkdiv = Instance("CLKDIVF",
            p_DIV="2.0",
            i_CLKI=self.eclk,
            i_RST=self.ddr_rst,
            i_ALIGNWD=0,
            o_CDIVX=sclk,
        )
        # No reset: SCLK does not run until CLKDIVF is released, and nothing in the datapath needs
        # one (see DVICore). Leaving it out keeps a die-spanning reset net off the critical path.
        m.domains.sclk = cd_sclk = ClockDomain("sclk", reset_less=True)
        m.d.comb += cd_sclk.clk.eq(sclk)

        # Start-up sequence.
        lock = Signal()
        m.submodules.lock_sync = FFSynchronizer(Cat(*locks).all(), lock, o_domain=self.init_domain)
        timer = Signal(range(self.STEP))
        init = m.d[self.init_domain]
        with m.FSM(domain=self.init_domain):
            with m.State("WAIT-LOCK"):
                init += [stop.eq(0), self.ddr_rst.eq(1), self.ready.eq(0), timer.eq(0)]
                with m.If(lock & self.start):
                    m.next = "STOP"
            for state, action, next_state in [
                ("STOP",          stop.eq(1),          "RESET"),
                ("RESET",         self.ddr_rst.eq(1),  "RELEASE-RESET"),
                ("RELEASE-RESET", self.ddr_rst.eq(0),  "RELEASE-STOP"),
                ("RELEASE-STOP",  stop.eq(0),          "READY"),
            ]:
                with m.State(state):
                    init += timer.eq(timer + 1)
                    with m.If(timer == self.STEP - 1):
                        init += [action, timer.eq(0)]
                        m.next = next_state
                    with m.If(~lock):
                        m.next = "WAIT-LOCK"
            with m.State("READY"):
                init += self.ready.eq(1)
                with m.If(~lock):
                    m.next = "WAIT-LOCK"

        if platform is not None:
            platform.add_clock_constraint(self.eclk, self.f_eclk * self.margin)
            platform.add_clock_constraint(sclk, self.f_sclk * self.margin)
        return m


class ECP5DVITransmitter(Elaboratable):
    """DVI transmitter with ODDRX2F serializers.

    ``pads`` is a resource requested with ``dir="-"`` that has ``clk`` (one pair) and ``d`` (three
    pairs, channels 0..2) differential subsignals, e.g. ``IO_TYPE=LVCMOS33D``. ``clkin_freq`` is
    the frequency of ``init_domain``, from which the ECLK PLL(s) are built (``max_stages`` as in
    :class:`DDRX2Clocking`). The caller closes ``core.timing`` -> ``core.pixels`` in the ``sclk``
    domain, e.g. through a :class:`ColourBars` for bring-up.

    ``invert`` is per lane, in the order of ``DVICore.lanes`` (channels 0..2, then the clock):
    true for a pair whose P and N are swapped on the board.
    """
    # With an NCO: one PLL at x16 (CLKOP / 2: the VCO at 32x), so a 12.5-25 MHz reference makes a
    # 200-400 MHz ECLK, 40-80 MHz pixels. (800x600 is at 39.72, its VCO at 397 MHz: 0.7 % under the
    # data sheet's 400.)
    NCO_FB = 16

    def __init__(self, pads, timing, *, clkin_freq, init_domain="sync", max_stages=2,
                 invert=(False, False, False, False), nco_clk=None):
        self.pads = pads
        self.timing = timing
        self.invert = tuple(invert)
        if nco_clk is not None:
            stage = PLLStage(timing.pixel_clock * 5 / self.NCO_FB, 1, self.NCO_FB, 2)
            self.clocking = DDRX2Clocking(clkin_freq, stage.f_out, init_domain=init_domain,
                                          stages=[stage], clkin=nco_clk, step=64)
            self.clocking.margin = 1.001        # for NcoInc set a little fast
        else:
            self.clocking = DDRX2Clocking(clkin_freq, timing.pixel_clock * 5,
                                          init_domain=init_domain, max_stages=max_stages)
        self.core = DVICore(timing)

    @property
    def pixel_clock(self):
        return self.clocking.f_eclk / 5

    def elaborate(self, platform):
        m = Module()
        m.submodules.clocking = clocking = self.clocking
        m.submodules.core = core = DomainRenamer("sclk")(self.core)

        outputs = [self.pads.d.p[0], self.pads.d.p[1], self.pads.d.p[2], self.pads.clk.p[0]]
        for n, pad in enumerate(outputs):
            q = Signal(name=f"q{n}")
            bits = core.lanes[n] ^ (0b1111 if self.invert[n] else 0)
            m.submodules[f"oddr{n}"] = Instance("ODDRX2F",
                i_D0=bits[0],
                i_D1=bits[1],
                i_D2=bits[2],
                i_D3=bits[3],
                i_ECLK=clocking.eclk,
                i_SCLK=ClockSignal("sclk"),
                i_RST=clocking.ddr_rst,
                o_Q=q,
            )
            # For LVCMOS33D only the true pin is instantiated; the complement is implied.
            m.submodules[f"ob{n}"] = Instance("OB", i_I=q, o_O=pad)
        return m
