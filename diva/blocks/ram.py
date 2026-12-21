"""Block RAM on Wishbone, byte-writable, supporting initialised contents."""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.memory import Memory
from amaranth.lib.wiring import In
from amaranth_soc import wishbone

__all__ = ["WishboneRAM"]


class WishboneRAM(wiring.Component):
    """`size` bytes (a power of two); `init`, words. Each access is acked the cycle after."""
    def __init__(self, *, size, init=()):
        self.size = size
        self.depth = size // 4
        self.init = list(init)
        if len(self.init) > self.depth:
            raise ValueError(f"{len(self.init) * 4} bytes of contents for a {size}-byte RAM")
        super().__init__({"bus": In(wishbone.Signature(
            addr_width=(self.depth - 1).bit_length(), data_width=32, granularity=8))})

    def elaborate(self, platform):
        m = Module()
        bus = self.bus
        m.submodules.mem = mem = Memory(shape=32, depth=self.depth, init=self.init)
        rd = mem.read_port()
        wr = mem.write_port(granularity=8)
        go = bus.cyc & bus.stb & ~bus.ack
        m.d.comb += [
            rd.addr.eq(bus.adr),
            wr.addr.eq(bus.adr),
            wr.data.eq(bus.dat_w),
            wr.en.eq(Mux(go & bus.we, bus.sel, 0)),
            bus.dat_r.eq(rd.data),
        ]
        m.d.sync += bus.ack.eq(go)
        return m
