"""The SoC's interrupt controller: an event (a pulse in `sync`, or a level) sets its pending bit,
which the CPU clears (a level still high sets it again); `irq` is raised while a pending bit is enabled. The events are the fields of the
registers in `irq.rdl`."""

from amaranth import *
from amaranth.lib.wiring import In, Out

from diva.blocks.rdl import RdlPeripheral

__all__ = ["InterruptController"]


class InterruptController(RdlPeripheral):
    def __init__(self):
        super().__init__("irq.rdl", {
            "frame": In(1),
            "blit":  In(1),
            "hist":  In(1),
            "boson": In(1),
            "irq":   Out(1),
        })

    def elaborate(self, platform):
        m = super().elaborate(platform)
        r = self.regs
        raised = []
        for name in ("frame", "blit", "hist", "boson"):
            pending = Signal(name=f"{name}_pending")
            clear = getattr(r.clear.f, name)
            m.d.sync += pending.eq((pending & ~(clear.w_stb & clear.w_data))
                                   | getattr(self, name))
            m.d.comb += getattr(r.pending.f, name).r_data.eq(pending)
            raised.append(pending & getattr(r.enable.f, name).data)
        m.d.sync += self.irq.eq(Cat(raised).any())
        return m
