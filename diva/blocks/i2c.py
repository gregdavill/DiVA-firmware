"""An I2C bus: the controller (i2c_controller.py) with its registers (diva/rdl/blocks/i2c.rdl)."""

from amaranth import *
from amaranth.lib.wiring import In, Out

from diva.blocks.i2c_controller import I2CController
from diva.blocks.rdl import RdlPeripheral

__all__ = ["I2C"]


class I2C(RdlPeripheral):
    """The lines are open drain: driven low while `*_oe`."""

    def __init__(self):
        super().__init__("i2c.rdl", {
            "scl_oe": Out(1),
            "sda_oe": Out(1),
            "scl_i":  In(1, init=1),
            "sda_i":  In(1, init=1),
        })

    def elaborate(self, platform):
        m = super().elaborate(platform)
        m.submodules.controller = controller = I2CController()
        tx, rx = self.regs.tx.f, self.regs.rx.f
        transfer = controller.transfer
        m.d.comb += [
            self.scl_oe.eq(controller.scl_oe), self.sda_oe.eq(controller.sda_oe),
            controller.scl_i.eq(self.scl_i), controller.sda_i.eq(self.sda_i),
            controller.divider.eq(self.regs.divider.f.cycles.data),

            transfer.valid.eq(tx.data.w_stb),
            transfer.payload.byte.eq(tx.xfer.w_data),
            *(transfer.payload[name].eq(getattr(tx, name).w_data)
              for name in ("data", "start", "ack", "stop", "clear")),

            rx.data.r_data.eq(controller.data),
            rx.ack.r_data.eq(controller.acked),
            rx.busy.r_data.eq(~transfer.ready),
            rx.timeout.r_data.eq(controller.timeout),
            rx.held.r_data.eq(controller.scl_oe),
            rx.scl.r_data.eq(controller.scl), rx.sda.r_data.eq(controller.sda),
        ]
        return m
