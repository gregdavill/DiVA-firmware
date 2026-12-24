"""Wishbone initiator driven over USB *control* transfers (LiteX eptri protocol).

A vendor control-transfer debug bridge, bit-compatible with LiteX/valentyusb's
`USBWishboneBridge` so the standard host tools (`wishbone-tool`, `litex_server
--usb`) talk to it unchanged. Unlike the bulk-endpoint `StreamWishboneBridge`,
this is a LUNA `USBRequestHandler` on EP0 — no dedicated data endpoints.

Protocol (4 bytes, little-endian) — the SETUP packet is the "attention" word:

    write:  bmRequestType=0x43  wValue=addr[15:0]  wIndex=addr[31:16]  wLength=4
            -> OUT data stage carries the 32-bit value; IN ZLP status.
    read:   bmRequestType=0xC3  wValue=addr[15:0]  wIndex=addr[31:16]  wLength=4
            -> IN data stage returns the 32-bit value; OUT ZLP status.

`0x43`/`0xC3` are vendor-type requests (so the standard handler ignores them); the
top bit selects read. The 32-bit byte address is `wValue | wIndex<<16`; the bottom
two bits are dropped to form the word address presented on `wb.adr` (Wishbone is
word-addressed; all four byte lanes are selected).
"""

from amaranth import *
from amaranth.lib.wiring import In, Out
from amaranth_soc import wishbone

from usb_protocol.types import USBRequestType
from luna.gateware.usb.usb2.request import USBRequestHandler
from luna.gateware.stream import stream_eq
from luna.gateware.stream.generator import StreamSerializer

__all__ = ["VendorWishboneBridge"]


class VendorWishboneBridge(USBRequestHandler):
    """Serve the LiteX-eptri Wishbone debug protocol; drive `wb` (Wishbone initiator)."""

    def __init__(self, *, addr_width):
        super().__init__()
        self.wb = wishbone.Signature(addr_width=addr_width, data_width=32,
                                     granularity=8).create()

    def elaborate(self, platform):
        m = Module()

        interface = self.interface
        setup     = interface.setup

        # 32-bit read result -> 4 little-endian IN bytes.
        m.submodules.tx = tx = StreamSerializer(data_length=4, domain="usb")

        is_vendor = (setup.type == USBRequestType.VENDOR)
        addr_word = Cat(setup.value, setup.index)[2:]   # byte addr -> word addr

        rdata    = Signal(32)
        wdata    = Signal(32)
        byte_idx = Signal(2)

        m.d.comb += [
            self.wb.adr.eq(addr_word),
            self.wb.sel.eq((1 << len(self.wb.sel)) - 1),
            self.wb.dat_w.eq(wdata),
        ]

        # The bus access can take a while (the CDC, and the CPU holding the bus): an IN token
        # for the data (read) or status (write) stage that comes while it is in flight is
        # NAKed, so the host retries it. Unanswered, the host counts a bus error, gives up the
        # transfer after three, and the next one finds this FSM a stage behind.
        nak_in = interface.handshakes_out.nak.eq(
            interface.data_requested | interface.status_requested)

        # A new SETUP abandons the transfer under way (the host gave up on it). A bus cycle is
        # never cut short (the CDC completes what it has started): a SETUP during one is
        # noted, and taken once the cycle is done.
        restart = Signal()
        with m.If(setup.received):
            m.d.usb += restart.eq(1)        # cleared by IDLE, which takes the SETUP

        with m.FSM(domain="usb"):

            with m.State("IDLE"):
                m.d.usb += restart.eq(0)
                with m.If((setup.received | restart) & is_vendor):
                    with m.If(setup.is_in_request):
                        m.next = "READ"
                    with m.Else():
                        m.d.usb += byte_idx.eq(0)
                        m.next = "WRITE_RX"

            # --- read: bus cycle, then stream the 4 bytes out --------------
            with m.State("READ"):
                m.d.comb += interface.claim.eq(1)
                m.d.comb += [self.wb.cyc.eq(1), self.wb.stb.eq(1), self.wb.we.eq(0), nak_in]
                with m.If(self.wb.ack):
                    m.d.usb += rdata.eq(self.wb.dat_r)
                    m.next = "READ_SEND"

            with m.State("READ_SEND"):
                m.d.comb += interface.claim.eq(1)
                m.d.comb += [
                    Cat(tx.data).eq(rdata),                  # little-endian bytes
                    *stream_eq(interface.tx, tx.stream),
                    tx.start.eq(interface.data_requested),
                ]
                with m.If(interface.status_requested):       # host's OUT ZLP
                    m.d.comb += interface.handshakes_out.ack.eq(1)
                    m.next = "IDLE"
                with m.If(restart):
                    m.next = "IDLE"

            # --- write: capture 4 OUT bytes, then one bus cycle -----------
            with m.State("WRITE_RX"):
                m.d.comb += interface.claim.eq(1)
                with m.If(interface.rx.valid):
                    m.d.usb += wdata.word_select(byte_idx, 8).eq(interface.rx.payload)
                    m.d.usb += byte_idx.eq(byte_idx + 1)
                with m.If(interface.rx_ready_for_response):
                    m.d.comb += interface.handshakes_out.ack.eq(1)
                    m.next = "WRITE_WB"
                with m.If(setup.received):
                    m.next = "IDLE"

            with m.State("WRITE_WB"):
                m.d.comb += interface.claim.eq(1)
                m.d.comb += [self.wb.cyc.eq(1), self.wb.stb.eq(1), self.wb.we.eq(1), nak_in]
                with m.If(self.wb.ack):
                    m.next = "WRITE_STATUS"

            with m.State("WRITE_STATUS"):
                m.d.comb += interface.claim.eq(1)
                with m.If(interface.status_requested):       # device IN ZLP
                    m.d.comb += self.send_zlp()
                    m.next = "IDLE"
                with m.If(restart):
                    m.next = "IDLE"

        return m
