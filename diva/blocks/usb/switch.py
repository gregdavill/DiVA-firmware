"""Which device has the USB connector: the FPGA, or the camera (through the board's switch).

A change of hands is a clean replug to the host: the FPGA stays on the bus for `linger_delay` (the
request may be the host's own, and has yet to be answered), then drops off it for `detach_delay` before the connector goes to the camera, and when it comes back the FPGA attaches
`attach_delay` later. It starts with the FPGA, which attaches the same way.
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out

__all__ = ["USBSwitch"]


class USBSwitch(wiring.Component):
    """In `usb`. `to_boson`: give the camera the connector. `sel` (registered) is the switch's
    select, high for the FPGA; `connect` lets the FPGA's USB device attach."""

    to_boson: In(1)
    sel:      Out(1, init=1)
    connect:  Out(1)

    def __init__(self, *, freq, attach_delay=0.5, detach_delay=0.1, linger_delay=0.02):
        self._attach = int(freq * attach_delay)
        self._detach = int(freq * detach_delay)
        self._linger = int(freq * linger_delay)
        super().__init__()

    def elaborate(self, platform):
        m = Module()
        count = Signal(range(max(self._attach, self._detach, self._linger)))

        with m.FSM(domain="usb"):
            with m.State("ATTACHING"):
                m.d.usb += count.eq(count + 1)
                with m.If(self.to_boson):
                    m.d.usb += count.eq(0)
                    m.next = "DETACHING"
                with m.Elif(count == self._attach - 1):
                    m.next = "FPGA"
            with m.State("FPGA"):
                m.d.comb += self.connect.eq(1)
                with m.If(self.to_boson):
                    m.d.usb += count.eq(0)
                    m.next = "LINGERING"
            with m.State("LINGERING"):
                m.d.comb += self.connect.eq(1)
                m.d.usb += count.eq(count + 1)
                with m.If(~self.to_boson):
                    m.next = "FPGA"
                with m.Elif(count == self._linger - 1):
                    m.d.usb += count.eq(0)
                    m.next = "DETACHING"
            with m.State("DETACHING"):
                m.d.usb += count.eq(count + 1)
                with m.If(~self.to_boson):
                    m.d.usb += count.eq(0)
                    m.next = "ATTACHING"
                with m.Elif(count == self._detach - 1):
                    m.d.usb += self.sel.eq(0)
                    m.next = "BOSON"
            with m.State("BOSON"):
                with m.If(~self.to_boson):
                    m.d.usb += [self.sel.eq(1), count.eq(0)]
                    m.next = "ATTACHING"
        return m
