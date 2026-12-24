"""A reference for the video PLL, divided from a fast clock at run time through the I/O cells' 4:1
gearing (ODDRX2F), so that its edges fall on either edge of the ECLK: 1.39 ns steps at 360 MHz.

The gearing's output reaches only a pad, so it goes out of a spare ball and back in there."""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.cdc import FFSynchronizer
from amaranth.lib.wiring import In, Out


__all__ = ["GearedDivider", "ECP5ReferenceDivider"]


class GearedDivider(wiring.Component):
    """Four steps a cycle (``bits``, the first in bit 0) of a square wave with a period of ``div`` half
    steps (16 or more). An even ``div`` has every period the same; an odd one takes turns between
    the whole numbers of steps either side. The phase is kept exactly, so there is no slower
    pattern."""
    def __init__(self, width=8, *, init):
        super().__init__({"div": In(width, init=init), "bits": Out(4)})
        self.init = init

    def elaborate(self, platform):
        m = Module()
        width = len(self.div)
        div = Signal(width, init=self.init)
        half = Signal(width, init=self.init >> 1)
        m.d.sync += [div.eq(self.div), half.eq(div >> 1)]

        def ahead(phase, steps, name):
            """`phase` (registered) after `steps`, modulo `div`: the two candidates and which."""
            wrap = Signal(width, name=f"{name}_wrap", init=self.init - 2 * steps)
            m.d.sync += wrap.eq(div - 2 * steps)
            return phase >= wrap, (phase - wrap)[:width], (phase + 2 * steps)[:width]

        phase = Signal(width)
        over, wrapped, plain = ahead(phase, 4, "next")
        m.d.sync += phase.eq(Mux(over, wrapped, plain))
        for n in range(4):
            at = Signal(width, name=f"at{n}")
            over, wrapped, plain = ahead(phase, n, f"at{n}")
            m.d.sync += at.eq(Mux(over, wrapped, plain) if n else phase)
            m.d.sync += self.bits[n].eq(at < half)
        return m


class ECP5ReferenceDivider(Elaboratable):
    """``out`` is ``fast`` (a PLL's output, `freq`) x 4 / ``div``, by way of ``pad`` (a spare ball
    requested with ``dir="-"``). ``div`` is in any domain, held.

    ``fast`` comes over the edge clock bridge, so the ball can be on the other side from its PLL:
    each side has two CLKDIVFs, and the HyperRAM's take both on the system PLL's."""
    STEP = 8                    # `init_domain` cycles between the start-up's steps

    def __init__(self, pad, fast, lock, *, freq, init, init_domain="sync"):
        self.pad = pad
        self.fast = fast
        self.lock = lock
        self.freq = freq
        self.init = init
        self.init_domain = init_domain
        self.div = Signal(8, init=init)
        self.out = Signal()

    def elaborate(self, platform):
        m = Module()
        m.domains.gear = cd_gear = ClockDomain("gear", reset_less=True, local=True)
        eclk = Signal()

        # The start-up of TN-02035: the dividers' reset is released while ECLK is stopped.
        lock, stop, rst = Signal(), Signal(), Signal(init=1)
        m.submodules.lock_sync = FFSynchronizer(self.lock, lock, o_domain=self.init_domain)
        count = Signal(range(4 * self.STEP))
        init = m.d[self.init_domain]
        with m.If(~lock):
            init += [count.eq(0), stop.eq(0), rst.eq(1)]
        with m.Elif(count != 4 * self.STEP - 1):
            init += [count.eq(count + 1),
                     stop.eq((count >= self.STEP) & (count < 3 * self.STEP)),
                     rst.eq(count < 2 * self.STEP)]

        bridged = Signal()
        m.submodules.bridge = Instance("ECLKBRIDGECS",
            i_CLK0=self.fast, i_SEL=0, o_ECSOUT=bridged)
        m.submodules.eclksync = Instance("ECLKSYNCB",
            i_ECLKI=bridged, i_STOP=stop, o_ECLKO=eclk)
        m.submodules.clkdiv = Instance("CLKDIVF",
            p_DIV="2.0", i_CLKI=eclk, i_RST=rst, i_ALIGNWD=0, o_CDIVX=cd_gear.clk)

        m.submodules.divider = divider = DomainRenamer("gear")(GearedDivider(init=self.init))
        m.submodules.div_sync = FFSynchronizer(self.div, divider.div, o_domain="gear",
                                               init=self.init)
        q = Signal()
        m.submodules.oddr = Instance("ODDRX2F",
            i_SCLK=cd_gear.clk, i_ECLK=eclk, i_RST=rst,
            **{f"i_D{n}": divider.bits[n] for n in range(4)}, o_Q=q)
        m.submodules.pad = Instance("BB", i_I=q, i_T=0, o_O=self.out, io_B=self.pad.io)

        if platform is not None:
            platform.add_clock_constraint(cd_gear.clk, self.freq / 2)
        return m
