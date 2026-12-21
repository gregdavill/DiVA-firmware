"""Minimal USB DFU 1.1 *runtime* request handler."""

from enum import IntEnum

from amaranth import *

from usb_protocol.types import USBRequestType, USBStandardRequests, USBRequestRecipient
from luna.gateware.usb.usb2.request import USBRequestHandler
from luna.gateware.stream import stream_eq
from luna.gateware.stream.generator import StreamSerializer

__all__ = ["DFURuntimeHandler", "DFURequests", "DFUState"]


class DFURequests(IntEnum):
    DETACH     = 0
    GET_STATUS = 3
    GET_STATE  = 5


class DFUState(IntEnum):
    appIDLE   = 0
    appDETACH = 1


class DFURuntimeHandler(USBRequestHandler):
    """Handle DFU runtime control requests targeting interface `if_num`.

    Exposes:
        detached -- sticky; latches high once a DFU_DETACH request completes and
                    stays high (the design reconfigures, so it never clears).
    """

    def __init__(self, if_num):
        super().__init__()
        self.if_num   = if_num
        self.detached = Signal()

    def elaborate(self, platform):
        m = Module()

        interface = self.interface
        setup     = interface.setup

        # 6-byte DFU_GETSTATUS response: bStatus, bwPollTimeout[3], bState, iString.
        m.submodules.transmitter = transmitter = StreamSerializer(data_length=6, domain="usb")

        state        = Signal(8, init=DFUState.appIDLE)
        request_done = Signal()

        targeting_if = (
            (setup.recipient == USBRequestRecipient.INTERFACE)
            & (setup.index == self.if_num)
        )

        # Common return-to-idle / re-dispatch transition shared by every state.
        def transition():
            with m.If(request_done):
                m.next = "IDLE"
            with m.If(setup.received & targeting_if):
                m.next = "DISPATCH"

        with m.FSM(domain="usb"):
            with m.State("IDLE"):
                with m.If(setup.received & targeting_if):
                    m.next = "DISPATCH"

            with m.State("DISPATCH"):
                with m.If(setup.type == USBRequestType.STANDARD):
                    with m.Switch(setup.request):
                        with m.Case(USBStandardRequests.SET_INTERFACE):
                            m.next = "SET_INTERFACE"
                        with m.Default():
                            m.next = "IDLE"
                with m.Elif(setup.type == USBRequestType.CLASS):
                    with m.Switch(setup.request):
                        with m.Case(DFURequests.DETACH):
                            m.next = "DETACH"
                        with m.Case(DFURequests.GET_STATUS):
                            m.next = "GET_STATUS"
                        with m.Default():
                            m.next = "IDLE"
                with m.Else():
                    m.next = "IDLE"

            with m.State("SET_INTERFACE"):
                m.d.comb += interface.claim.eq(1)
                with m.If(interface.status_requested):
                    m.d.comb += self.send_zlp()
                    m.d.comb += request_done.eq(1)
                transition()

            with m.State("GET_STATUS"):
                m.d.comb += interface.claim.eq(1)
                m.d.comb += [
                    *stream_eq(interface.tx, transmitter.stream),
                    Cat(transmitter.data).eq(Cat(
                        C(0, 8),    # bStatus = OK
                        C(0, 24),   # bwPollTimeout
                        state,      # bState
                        C(0, 8),    # iString
                    )),
                    transmitter.start.eq(interface.data_requested),
                ]
                with m.If(interface.status_requested):
                    m.d.comb += interface.handshakes_out.ack.eq(1)
                    m.d.comb += request_done.eq(1)
                transition()

            with m.State("DETACH"):
                m.d.comb += interface.claim.eq(1)
                with m.If(interface.status_requested):
                    m.d.comb += self.send_zlp()
                    m.next = "DETACH_ACK"
                with m.If(setup.received & targeting_if):
                    m.next = "DISPATCH"

            # Only detach once the host has ACKed the status-stage ZLP; dropping
            # off the bus earlier can fail the host's control transfer.
            with m.State("DETACH_ACK"):
                m.d.comb += interface.claim.eq(1)
                with m.If(interface.handshakes_in.ack):
                    m.d.usb  += self.detached.eq(1)   # sticky
                    m.next = "IDLE"
                with m.If(interface.status_requested):   # host retried the status IN
                    m.d.comb += self.send_zlp()
                with m.If(setup.received & targeting_if):
                    m.next = "DISPATCH"

        return m
