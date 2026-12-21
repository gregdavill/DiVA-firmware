"""Wishbone across a clock domain crossing, one access at a time.

The initiator side registers an access and flips `req`; the target side, seeing the
flip through a synchroniser, runs the cycle with the registered fields (stable since
before the flip) and flips `ack` back with the read data registered. The initiator
sees that flip, presents `dat_r` and acks. One access is in flight at a time, so
throughput is a few cycles of each clock per access: for a debug or control path,
not a data path.
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.cdc import FFSynchronizer
from amaranth.lib.wiring import In, Out
from amaranth_soc import wishbone

__all__ = ["WishboneCDC"]


class WishboneCDC(wiring.Component):
    """`bus` (a target, in `i_domain`) -> `sub_bus` (an initiator, in `o_domain`)."""

    def __init__(self, *, addr_width, data_width=32, granularity=8,
                 i_domain="usb", o_domain="sync"):
        sig = wishbone.Signature(addr_width=addr_width, data_width=data_width,
                                 granularity=granularity)
        self._i = i_domain
        self._o = o_domain
        super().__init__({"bus": In(sig), "sub_bus": Out(sig)})

    def elaborate(self, platform):
        m = Module()
        i, o = self._i, self._o
        bus, sub = self.bus, self.sub_bus

        # Fields held from the request until the next one.
        adr   = Signal.like(bus.adr)
        dat_w = Signal.like(bus.dat_w)
        sel   = Signal.like(bus.sel)
        we    = Signal()
        dat_r = Signal.like(bus.dat_r)

        req_i = Signal()        # flipped by the initiator side per access
        ack_o = Signal()        # flipped by the target side when the access is done
        req_o = Signal()        # req_i, in o_domain
        ack_i = Signal()        # ack_o, in i_domain
        m.submodules.req_sync = FFSynchronizer(req_i, req_o, o_domain=o)
        m.submodules.ack_sync = FFSynchronizer(ack_o, ack_i, o_domain=i)

        # Initiator side.
        pending = Signal()
        with m.If(bus.cyc & bus.stb & ~bus.ack & ~pending):
            m.d[i] += [
                adr.eq(bus.adr), dat_w.eq(bus.dat_w), sel.eq(bus.sel), we.eq(bus.we),
                req_i.eq(~req_i), pending.eq(1),
            ]
        with m.If(pending & (ack_i == req_i)):
            m.d[i] += pending.eq(0)
            m.d.comb += [bus.ack.eq(1), bus.dat_r.eq(dat_r)]

        # Target side.
        busy = Signal()
        m.d.comb += [
            sub.adr.eq(adr), sub.dat_w.eq(dat_w), sub.sel.eq(sel), sub.we.eq(we),
            sub.cyc.eq(busy), sub.stb.eq(busy),
        ]
        with m.If(~busy & (req_o != ack_o)):
            m.d[o] += busy.eq(1)
        with m.If(busy & sub.ack):
            m.d[o] += [busy.eq(0), dat_r.eq(sub.dat_r), ack_o.eq(~ack_o)]

        return m
