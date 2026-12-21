"""DiVA SoC top level.

The clocks, 720p60 DVI colour bars, full-speed USB with a DFU runtime interface and the LiteX-eptri
Wishbone bridge on EP0 (`wishbone-tool` or `python -m diva.sw.wb` to peek and poke), and
the system bus (`system.py`).
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.cdc import FFSynchronizer
from usb_protocol.emitters import DeviceDescriptorCollection
from luna.usb2 import USBDevice

from diva.blocks.display import VIDEO_720P60, VIDEO_480P60, ColourBars, ECP5DVITransmitter
from diva.blocks.reentry import BootloaderReentry
from diva.platform import HDMI_INVERT
from diva.blocks.usb.ctrl_wishbone_bridge import VendorWishboneBridge
from diva.blocks.usb.dfu import DFURuntimeHandler
from diva.blocks.wishbone_cdc import WishboneCDC
from diva.soc.system import DiVASystem, git_rev

__all__ = ["DiVASoC"]

# DFU functional descriptor: bmAttributes 0x0d (WillDetach, ManifestationTolerant,
# CanDnload), wDetachTimeOut 0, wTransferSize 256, bcdDFUVersion 1.1.
_DFU_FUNCTIONAL_DESC = b"\x09\x21\x0d\x00\x00\x00\x01\x10\x01"


class DiVASoC(Elaboratable):
    vid          = 0x1209
    pid          = 0x5af1
    manufacturer = "GetLabs"
    product      = "Boson DiVA r0.3"
    attach_delay = 0.5      # s off the bus after start-up, so the host sees a clean replug
    detach_delay = 0.1      # s off the bus after DFU_DETACH before reconfiguring

    VIDEO_MODES = {"720p": VIDEO_720P60, "480p": VIDEO_480P60}

    def __init__(self, *, video="720p"):
        self.video = self.VIDEO_MODES[video]

    def usb_descriptors(self):
        descriptors = DeviceDescriptorCollection()
        with descriptors.DeviceDescriptor() as d:
            d.idVendor           = self.vid
            d.idProduct          = self.pid
            d.iManufacturer      = self.manufacturer
            d.iProduct           = self.product
            d.bNumConfigurations = 1
        with descriptors.ConfigurationDescriptor() as c:
            with c.InterfaceDescriptor() as i:
                i.bInterfaceNumber   = 0
                i.bInterfaceClass    = 0xfe     # application specific
                i.bInterfaceSubclass = 0x01     # DFU
                i.bInterfaceProtocol = 0x01     # runtime
                i.iInterface         = "DFU runtime"
                i.add_subordinate_descriptor(_DFU_FUNCTIONAL_DESC)
        return descriptors

    def elaborate(self, platform):
        m = Module()
        platform.create_clocks(m)
        sync_hz = int(platform.SYNC_HZ)
        usb_hz  = int(platform.USB_HZ)

        # --- USB -----------------------------------------------------------------------

        usb_sw = platform.request("usb_sw", 0)
        m.d.comb += [usb_sw.sel.o.eq(1), usb_sw.oe.o.eq(1)]

        m.submodules.usb = usb = USBDevice(bus=platform.request("usb", 0))
        control_ep = usb.add_standard_control_endpoint(self.usb_descriptors())

        dfu = DFURuntimeHandler(if_num=0)
        control_ep.add_request_handler(dfu)

        # --- System bus -----------------------------------------------------------------

        m.submodules.system = system = DiVASystem(git_rev=git_rev())

        bridge = VendorWishboneBridge(addr_width=30)
        control_ep.add_request_handler(bridge)
        m.submodules.wb_cdc = wb_cdc = WishboneCDC(addr_width=30, i_domain="usb",
                                                   o_domain="sync")
        wiring.connect(m, bridge.wb, wb_cdc.bus)
        wiring.connect(m, wb_cdc.sub_bus, system.bus)

        buttons = [platform.request("button", n) for n in range(2)]
        m.submodules.button_sync = FFSynchronizer(Cat(b.i for b in buttons), system.buttons)

        led = platform.request("rgb_led", 0)
        m.d.comb += [led.r.o.eq(system.led[0]), led.g.o.eq(system.led[1]),
                     led.b.o.eq(system.led[2])]

        # --- Video ----------------------------------------------------------------------

        # DVI (720p60 by default): the second PLL makes the 5x bit clock (ECLK) from `vref`,
        # 11.25 MHz x 33 = 371.25 MHz for 720p (74.25 MHz pixels exactly); the pixel stream
        # runs in `sclk` (ECLK / 2 = 2.5x the pixel clock).
        m.submodules.hdmi = hdmi = ECP5DVITransmitter(
            platform.request("hdmi", 0, dir="-"), self.video,
            clkin_freq=platform.VREF_HZ, init_domain="vref", max_stages=1, invert=HDMI_INVERT)
        m.submodules.bars = bars = DomainRenamer("sclk")(ColourBars(self.video))
        m.d.comb += [
            bars.i.eq(hdmi.core.timing),
            hdmi.core.pixels.eq(bars.o),
        ]

        # --- Reconfiguration -----------------------------------------------------------

        m.submodules.reentry = reentry = BootloaderReentry()

        # A reboot (from DFU_DETACH or the Reboot register) drops off the bus, waits
        # `detach_delay` so the host finishes the request, then reconfigures.
        detached = Signal()
        m.submodules.detach_sync = FFSynchronizer(dfu.detached, detached)
        to_bootloader = Signal()
        to_app        = Signal()
        with m.If(detached | system.bootloader):
            m.d.sync += to_bootloader.eq(1)
        with m.If(system.reboot):
            m.d.sync += to_app.eq(1)
        leaving = to_bootloader | to_app

        detach_cycles = int(sync_hz * self.detach_delay)
        detach_count = Signal(range(detach_cycles + 1))
        with m.If(leaving & (detach_count != detach_cycles)):
            m.d.sync += detach_count.eq(detach_count + 1)
        fire = detach_count == detach_cycles - 1
        m.d.comb += [
            reentry.bootloader.eq(fire & to_bootloader),
            reentry.reboot.eq(fire & ~to_bootloader),
        ]

        # Attach once `attach_delay` has passed; leave the bus when a reboot is pending.
        leaving_usb = Signal()
        m.submodules.leaving_sync = FFSynchronizer(leaving, leaving_usb, o_domain="usb")
        attach_cycles = int(usb_hz * self.attach_delay)
        attach_count = Signal(range(attach_cycles + 1))
        with m.If(attach_count != attach_cycles):
            m.d.usb += attach_count.eq(attach_count + 1)
        m.d.comb += [
            usb.connect.eq((attach_count == attach_cycles) & ~dfu.detached & ~leaving_usb),
            usb.full_speed_only.eq(1),
        ]

        return m
