"""A CSR register file described by a SystemRDL file.

`RdlRegisters` wraps `RdlBuilder` + `csr.Bridge` into a reusable `wiring.Component`
exposing a single CSR `bus`. The registers themselves are reached as
`self.regs.<name>` and their word addresses as `self.addrs.<name>` (snake_case of
the RDL instance names). Drive read-only fields and read writable fields from the
parent module::

    rf = RdlRegisters(Path(...)/ "registers.rdl", addr_width=4)
    m.submodules.rf = rf
    csr_dec.add(rf.bus, name="regs", addr=0)
    m.d.comb += rf.regs.id.f.value.r_data.eq(BOARD_ID)   # read value of an `r` field
    colour = rf.regs.leds.f.rgb.data                     # stored value of an `rw` field
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import Out
from amaranth_soc import csr

from diva.blocks.rdl.builder import RdlBuilder

__all__ = ["RdlRegisters"]


class RdlRegisters(wiring.Component):
    def __init__(self, rdl_path, *, addr_width, data_width=32, parameters=None, top=None):
        """`top`: the addrmap to build (by its definition's name), else the file's last."""
        rdl = RdlBuilder(self, rdl_path, addr_width=addr_width, data_width=data_width,
                         parameters=parameters, top=top)
        self._bridge = csr.Bridge(rdl.as_memory_map())

        super().__init__({"bus": Out(self._bridge.bus.signature)})
        self.bus.memory_map = self._bridge.bus.memory_map

    def elaborate(self, platform):
        m = Module()
        m.submodules.bridge = self._bridge
        wiring.connect(m, wiring.flipped(self.bus), self._bridge.bus)
        return m
