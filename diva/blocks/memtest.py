"""Memory test engine: write a xorshift32 sequence over a range of words, then read it back and
counts the words that differ.

The engine runs in `domain` (next to the memory's controller, so a test runs at the memory's
speed rather than across any CDC its other initiators use); `start` and the results cross from
and to `ctrl_domain`. Set `base`, `length` (words), `seed` and the `write`/`read` passes, then
pulse `start`; `busy` stays high until it has finished, and `errors` and `first_error` (the word
address of the first mismatch) then hold until the next start. A pass may be left out: write
once, then read many times, to look for decay or disturbance.
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.cdc import FFSynchronizer
from amaranth.lib.wiring import In, Out
from amaranth_soc import wishbone

__all__ = ["Memtest", "MemtestControl", "xorshift32"]


class MemtestControl(wiring.Signature):
    """The control side, as its initiator (e.g. a register block) sees it."""
    def __init__(self, addr_width):
        super().__init__({
            "start":       Out(1),
            "write":       Out(1),
            "read":        Out(1),
            "base":        Out(addr_width),
            "length":      Out(addr_width + 1),
            "seed":        Out(32),
            "busy":        In(1),
            "errors":      In(32),
            "first_error": In(addr_width),
        })


def xorshift32(x):
    """The sequence, for reference: next word after `x` (32-bit)."""
    x ^= (x << 13) & 0xFFFFFFFF
    x ^= x >> 17
    x ^= (x << 5) & 0xFFFFFFFF
    return x


def _xorshift(x):
    a = x ^ (x << 13)[:32]
    b = a ^ (a >> 17)
    return b ^ (b << 5)[:32]


class Memtest(wiring.Component):
    def __init__(self, *, addr_width, domain="sync", ctrl_domain="sync"):
        self._domain = domain
        self._ctrl = ctrl_domain
        super().__init__({
            "bus":         Out(wishbone.Signature(addr_width=addr_width, data_width=32,
                                                  granularity=8)),
            "ctrl":        In(MemtestControl(addr_width)),   # in ctrl_domain
        })

    def elaborate(self, platform):
        m = Module()
        d = self._domain
        aw = len(self.ctrl.base)
        cross = self._domain != self._ctrl

        # Start: a toggle into the engine's domain, and one back when the test is over. The
        # parameters are held by the initiator while busy, so they cross as they are.
        req, done = Signal(), Signal()
        req_e, req_seen, done_c = Signal(), Signal(), Signal()
        with m.If(self.ctrl.start & ~self.ctrl.busy):
            m.d[self._ctrl] += req.eq(~req)
        params = Cat(self.ctrl.write, self.ctrl.read, self.ctrl.base, self.ctrl.length, self.ctrl.seed)
        p = Signal.like(params)
        if cross:
            m.submodules.req_sync = FFSynchronizer(req, req_e, o_domain=d)
            m.submodules.params_sync = FFSynchronizer(params, p, o_domain=d)
            m.submodules.done_sync = FFSynchronizer(done, done_c, o_domain=self._ctrl)
        else:
            m.d.comb += [req_e.eq(req), p.eq(params), done_c.eq(done)]
        m.d.comb += self.ctrl.busy.eq(req != done_c)
        write, read = p[0], p[1]
        base = p[2:2 + aw]
        length = p[2 + aw:2 + aw + aw + 1]
        seed = p[2 + 2 * aw + 1:]

        errors, first = Signal(32), Signal(aw)
        if cross:
            m.submodules.errors_sync = FFSynchronizer(errors, self.ctrl.errors, o_domain=self._ctrl)
            m.submodules.first_sync = FFSynchronizer(first, self.ctrl.first_error,
                                                     o_domain=self._ctrl)
        else:
            m.d.comb += [self.ctrl.errors.eq(errors), self.ctrl.first_error.eq(first)]

        bus = self.bus
        x = Signal(32)
        adr = Signal(aw)
        left = Signal(aw + 1)
        reading = Signal()
        m.d.comb += [bus.adr.eq(adr), bus.dat_w.eq(x), bus.sel.eq(0b1111)]

        def begin_pass(m, is_read):
            m.d[d] += [x.eq(_xorshift(seed | (seed == 0))), adr.eq(base), left.eq(length),
                       reading.eq(is_read)]

        with m.FSM(domain=d):
            with m.State("IDLE"):
                with m.If(req_e != req_seen):
                    m.d[d] += [req_seen.eq(req_e), errors.eq(0), first.eq(0)]
                    with m.If(length == 0):
                        m.d[d] += done.eq(req_e)
                    with m.Elif(write):
                        begin_pass(m, 0)
                        m.next = "ACCESS"
                    with m.Elif(read):
                        begin_pass(m, 1)
                        m.next = "ACCESS"
                    with m.Else():
                        m.d[d] += done.eq(req_e)
            with m.State("ACCESS"):
                m.d.comb += [bus.cyc.eq(1), bus.stb.eq(1), bus.we.eq(~reading)]
                with m.If(bus.ack):
                    with m.If(reading & (bus.dat_r != x)):
                        m.d[d] += errors.eq(errors + 1)
                        with m.If(errors == 0):
                            m.d[d] += first.eq(adr)
                    m.d[d] += [x.eq(_xorshift(x)), adr.eq(adr + 1), left.eq(left - 1)]
                    with m.If(left == 1):
                        with m.If(~reading & read):
                            m.next = "TURN"
                        with m.Else():
                            m.next = "DONE"
                    with m.Else():
                        m.next = "GAP"
            with m.State("GAP"):        # drop the strobe between accesses (classic cycles)
                m.next = "ACCESS"
            with m.State("TURN"):
                begin_pass(m, 1)
                m.next = "ACCESS"
            with m.State("DONE"):
                m.d[d] += done.eq(req_seen)
                m.next = "IDLE"
        return m
