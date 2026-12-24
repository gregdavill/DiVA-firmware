"""A peripheral whose registers a SystemRDL file describes.

`RdlPeripheral` wraps `RdlBuilder` + `csr.Bridge` into a `wiring.Component` with a CSR bus,
`csr`: a window as wide as the RDL's registers need, for a `csr.Decoder`. The registers are
reached as `self.regs.<name>` (snake_case of the RDL instance names), and `rdl_type` is the name
of the RDL's addrmap.

A peripheral with logic of its own subclasses it, naming its RDL file in `diva/rdl/blocks`, with
its other ports in `members`::

    class Timer(RdlPeripheral):
        def __init__(self):
            super().__init__("timer.rdl", {"irq": Out(1)})

        def elaborate(self, platform):
            m = super().elaborate(platform)
            m.d.comb += self.irq.eq(self.regs.ctrl.f.enable.data & ...)
            return m

One with none is used as it is, its registers read and driven by the parent module::

    m.submodules.usb_regs = usb = RdlPeripheral("usb.rdl")
    to_boson = usb.regs.ctrl.f.boson.data                 # stored value of an `rw` field
    m.d.comb += usb.regs.status.f.boson.r_data.eq(...)    # read value of an `r` field
"""

from pathlib import Path

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In
from amaranth_soc import csr

from diva.blocks.rdl.builder import RdlBuilder

__all__ = ["RdlPeripheral"]

RDL_BLOCKS = Path(__file__).parents[2] / "rdl" / "blocks"


class RdlPeripheral(wiring.Component):
    def __init__(self, rdl_path, members=None, *, data_width=8, parameters=None, top=None):
        """`rdl_path`: in `diva/rdl/blocks`, unless absolute. `members`: the component's
        ports besides `csr`. `top`: the addrmap to build (by its definition's name), else the
        file's last."""
        rdl = RdlBuilder(self, RDL_BLOCKS / rdl_path, data_width=data_width,
                         parameters=parameters, top=top)
        self.rdl_type = rdl.rdl_type
        self._bridge = csr.Bridge(rdl.as_memory_map())
        super().__init__({"csr": In(self._bridge.bus.signature.flip()), **(members or {})})
        self.csr.memory_map = self._bridge.bus.memory_map

    def elaborate(self, platform):
        m = Module()
        m.submodules.bridge = self._bridge
        wiring.connect(m, wiring.flipped(self.csr), self._bridge.bus)
        return m
