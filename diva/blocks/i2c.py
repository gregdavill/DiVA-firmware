"""A bit-banged I2C bus: the lines are open drain, driven low (`*_oe`) while their register bit
is 0, and read back through synchronisers."""

from amaranth import *
from amaranth.lib.cdc import FFSynchronizer
from amaranth.lib.wiring import In, Out

from diva.blocks.rdl import RdlPeripheral

__all__ = ["BitbangI2C"]


class BitbangI2C(RdlPeripheral):
    def __init__(self):
        super().__init__("i2c.rdl", {
            "scl_oe": Out(1),
            "sda_oe": Out(1),
            "scl_i":  In(1, init=1),
            "sda_i":  In(1, init=1),
        })

    def elaborate(self, platform):
        m = super().elaborate(platform)
        o, i = getattr(self.regs, "out").f, getattr(self.regs, "in").f
        m.d.comb += [self.scl_oe.eq(~o.scl.data), self.sda_oe.eq(~o.sda.data)]
        m.submodules.sync = FFSynchronizer(Cat(self.scl_i, self.sda_i),
                                           Cat(i.scl.r_data, i.sda.r_data), init=0b11)
        return m
