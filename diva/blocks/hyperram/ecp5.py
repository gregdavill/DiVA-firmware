"""ECP5 HyperBus PHY and its clocks, based on LiteHyperBus's `ecp5phy_ddrx2` for pins
outside the DQS groups (DiVA's RWDS is not a DQS pin).

Clocks, from a PLL that the caller provides:

    hr2x    --ECLKSYNCB--> ECLK of the DQ/RWDS DDR registers --CLKDIVF /2--> hr
    hr2x_90 --ECLKSYNCB--> ECLK of the CK DDR registers      --CLKDIVF /2--> hr_90

`hr2x_90` is the PLL output that is stepped at run time: it moves CK against the data. Each
divider's ALIGNWD input (`slip_hr2x`, `slip_hr2x90`) slips its divided clock by one fast cycle on
a rising edge. Reads are captured with the same `hr2x`/`hr` clocks as writes; the DELAYF taps on
the inputs (`io_*`) and on CK (`clk_*`) take 25 ps steps.
"""

from amaranth import *
from amaranth.lib import io, wiring
from amaranth.lib.cdc import FFSynchronizer, ResetSynchronizer
from amaranth.lib.wiring import In

from .core import PHYSignature

__all__ = ["HyperRAMClocking", "ECP5HyperBusPHY", "DelayControl"]


class DelayControl:
    """DELAYF controls: `loadn` low resets the delay to 0 taps; a rising edge of `move` moves it
    one tap, more delay with `direction` 0."""
    def __init__(self, name):
        self.loadn     = Signal(name=f"{name}_loadn", init=1)
        self.move      = Signal(name=f"{name}_move")
        self.direction = Signal(name=f"{name}_direction")

    def synced(self, m, domain):
        """The controls synchronised into `domain`."""
        out = DelayControl(f"{self.loadn.name[:-6]}_{domain}")
        for a, b in ((self.loadn, out.loadn), (self.move, out.move),
                     (self.direction, out.direction)):
            m.submodules += FFSynchronizer(a, b, o_domain=domain, init=a.init)
        return out


class HyperRAMClocking(Elaboratable):
    """The `hr` (with a reset, released after `lock`) and `hr_90` domains from the PLL's
    `hr2x` and `hr2x_90` outputs. `eclk`/`eclk_90` drive the PHY's DDR registers."""
    def __init__(self, hr2x, hr2x_90, lock, *, freq=None):
        self.freq = freq
        self.hr2x = hr2x
        self.hr2x_90 = hr2x_90
        self.lock = lock
        self.eclk = Signal()
        self.eclk_90 = Signal()
        self.slip_hr2x = Signal()
        self.slip_hr2x90 = Signal()

    def elaborate(self, platform):
        m = Module()
        m.domains.hr = cd_hr = ClockDomain("hr")
        m.domains.hr_90 = cd_hr_90 = ClockDomain("hr_90", reset_less=True)

        for name, fast, eclk, slow, slip in (
                ("hr", self.hr2x, self.eclk, cd_hr.clk, self.slip_hr2x),
                ("hr_90", self.hr2x_90, self.eclk_90, cd_hr_90.clk, self.slip_hr2x90)):
            m.submodules[f"eclksync_{name}"] = Instance("ECLKSYNCB",
                i_ECLKI=fast, i_STOP=0, o_ECLKO=eclk)
            m.submodules[f"clkdiv_{name}"] = Instance("CLKDIVF",
                p_DIV="2.0", i_CLKI=eclk, i_RST=~self.lock, i_ALIGNWD=slip, o_CDIVX=slow)

        m.submodules.hr_reset = ResetSynchronizer(~self.lock, domain="hr")
        if self.freq is not None and platform is not None:
            platform.add_clock_constraint(cd_hr.clk, self.freq)
            platform.add_clock_constraint(cd_hr_90.clk, self.freq)
        return m


class ECP5HyperBusPHY(wiring.Component):
    """`phy` from a `HyperRAMCore` (in `hr`), and `pads` requested with ``dir="-"``.

    `io_delay` and `clk_delay` (`DelayControl`, in any domain: they are synchronised here) tune
    the input and CK delays."""
    phy: In(PHYSignature())

    def __init__(self, pads, clocking):
        self.pads = pads
        self.clocking = clocking
        self.io_delay = DelayControl("io_delay")
        self.clk_delay = DelayControl("clk_delay")
        super().__init__()

    def elaborate(self, platform):
        m = Module()
        pads, phy, ck = self.pads, self.phy, self.clocking
        rst = ResetSignal("hr")
        dly_io = self.io_delay.synced(m, "hr")
        dly_clk = self.clk_delay.synced(m, "hr")

        def delayf(name, a, z, ctrl):
            m.submodules[name] = Instance("DELAYF",
                p_DEL_MODE="USER_DEFINED", p_DEL_VALUE=0,
                i_A=a, i_LOADN=ctrl.loadn, i_MOVE=ctrl.move, i_DIRECTION=ctrl.direction,
                o_Z=z)

        # The non-DDR signals are delayed to line up with the DDR registers' latency.
        def delayed(sig, n=3):
            for k in range(n):
                nxt = Signal.like(sig, name=f"{sig.name}_d{k + 1}")
                m.d.hr += nxt.eq(sig)
                sig = nxt
            return sig

        m.submodules.rst_buf = rst_buf = io.Buffer("o", pads.rst)
        m.d.comb += rst_buf.o.eq(0)
        # Chip select: its last delay stage is the register in the pin's IO cell, so its timing
        # against CK is fixed at the pin, not left to the fabric route (which nothing times).
        m.submodules.cs_buf = cs_buf = io.FFBuffer("o", pads.cs, o_domain="hr")
        m.d.comb += cs_buf.o.eq(~delayed(phy.cs_n, 2))
        dq_oe, rwds_oe = delayed(phy.dq_oe), delayed(phy.rwds_oe)

        # CK and CK#, from the 90-degree clocks; masked while chip select is high.
        clk_en = Signal()
        m.d.comb += clk_en.eq(phy.clk_en & ~phy.cs_n)
        for name, port, idle in (("clk", pads.clk, 0), ("clk_n", pads.clk_n, 1)):
            q, z = Signal(name=f"{name}_q"), Signal(name=f"{name}_z")
            en = clk_en if idle == 0 else ~clk_en
            m.submodules[f"{name}_oddr"] = Instance("ODDRX2F",
                i_SCLK=ClockSignal("hr_90"), i_ECLK=ck.eclk_90, i_RST=rst,
                i_D0=idle, i_D1=en, i_D2=idle, i_D3=en, o_Q=q)
            delayf(f"{name}_delay", q, z, dly_clk)
            m.submodules[f"{name}_ob"] = Instance("OB", i_I=z, o_O=port.io)

        # DQ and RWDS: ODDRX2F out, BB, DELAYF -> IDDRX2F in.
        def ddr_io(name, port_bit, o, i, oe):
            q, pin_in, d = (Signal(name=f"{name}_{s}") for s in ("q", "in", "dly"))
            m.submodules[f"{name}_oddr"] = Instance("ODDRX2F",
                i_SCLK=ClockSignal("hr"), i_ECLK=ck.eclk, i_RST=rst,
                i_D0=o[0], i_D1=o[1], i_D2=o[2], i_D3=o[3], o_Q=q)
            m.submodules[f"{name}_bb"] = Instance("BB",
                i_I=q, i_T=~oe, o_O=pin_in, io_B=port_bit)
            delayf(f"{name}_delay", pin_in, d, dly_io)
            m.submodules[f"{name}_iddr"] = Instance("IDDRX2F",
                i_SCLK=ClockSignal("hr"), i_ECLK=ck.eclk, i_RST=rst, i_D=d,
                o_Q0=i[0], o_Q1=i[1], o_Q2=i[2], o_Q3=i[3])

        for n in range(8):
            beats_o = [phy.dq_o[24 + n], phy.dq_o[16 + n], phy.dq_o[8 + n], phy.dq_o[n]]
            beats_i = [phy.dq_i[24 + n], phy.dq_i[16 + n], phy.dq_i[8 + n], phy.dq_i[n]]
            ddr_io(f"dq{n}", pads.dq.io[n], beats_o, beats_i, dq_oe)
        ddr_io("rwds", pads.rwds.io[0], [phy.rwds_o[3], phy.rwds_o[2], phy.rwds_o[1], phy.rwds_o[0]],
               [phy.rwds_i[3], phy.rwds_i[2], phy.rwds_i[1], phy.rwds_i[0]], rwds_oe)
        return m
