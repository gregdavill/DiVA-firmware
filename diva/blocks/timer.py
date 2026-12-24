"""The CPU's machine timer: a free-running count of `sync` cycles and a compare."""

from amaranth import *
from amaranth.lib.wiring import Out

from diva.blocks.rdl import RdlPeripheral

__all__ = ["Timer"]


class Timer(RdlPeripheral):
    def __init__(self):
        super().__init__("timer.rdl", {
            "uptime": Out(32),
            "irq":    Out(1),
        })

    def elaborate(self, platform):
        m = super().elaborate(platform)
        r = self.regs
        diff = Signal(signed(32))
        m.d.sync += self.uptime.eq(self.uptime + 1)
        m.d.comb += [
            r.uptime.f.value.r_data.eq(self.uptime),
            diff.eq(self.uptime - r.cmp.f.value.data),
        ]
        m.d.sync += self.irq.eq(r.ctrl.f.enable.data & (diff >= 0))
        return m
