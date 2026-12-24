"""DiVA SoC top level.

The clocks, 720p60 DVI colour bars, full-speed USB with a DFU runtime interface and the LiteX-eptri
Wishbone bridge on EP0 (`wishbone-tool` or `python -m diva.sw.wb` to peek and poke), the
system bus (`system.py`), and the HyperRAM on that bus (calibrate it with
`python -m diva.sw.hyperram`).
"""

from amaranth import *
from amaranth.lib import io, wiring
from amaranth.lib.cdc import FFSynchronizer, ResetSynchronizer
from usb_protocol.emitters import DeviceDescriptorCollection
from luna.usb2 import USBDevice

from amaranth_soc import wishbone

from diva.blocks.cpu import VexRiscv
from diva.blocks.memtest import Memtest
from diva.blocks.spiflash import SPIFlash, SPIFlashPins
from diva.blocks.hyperram import ECP5HyperBusPHY, HyperRAMClocking, HyperRAMCore
from diva.blocks.display import VIDEO_720P60, VIDEO_MODES, ColourBars, ECP5DVITransmitter
from diva.blocks.display.refdiv import ECP5ReferenceDivider
from diva.blocks.reentry import BootloaderReentry, RebootTimer
from diva.blocks.video.pipeline import VideoPipeline
from diva.platform import HDMI_INVERT
from diva.blocks.usb.ctrl_wishbone_bridge import VendorWishboneBridge
from diva.blocks.usb.dfu import DFURuntimeHandler
from diva.blocks.usb.switch import USBSwitch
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
    linger_delay = 0.02     # s still on the bus after a request to leave it, to answer the host
    detach_delay = 0.1      # s off the bus before reconfiguring, or giving the camera the USB

    # The rasters to start with, until the firmware sets one: those at the clock PixelDiv resets to.
    VIDEO_MODES = {"720p": VIDEO_720P60} | {
        name: t for name, t in VIDEO_MODES.items() if t.pixel_clock == VIDEO_720P60.pixel_clock}

    # The video PLL's reference is made in steps of 1 / 720 MHz (the system
    # PLL's VCO / 2, both edges), with a period of PixelDiv half steps: pixels at x17 / 5 of it.
    # 74.25 and 40 MHz exactly would take long patterns, whose slow jitter displays do not
    # hold, and 800x600 at 40 MHz (60.32 Hz) is faster than a Boson follows. These are within
    # 0.5 % of them and under 60.06 Hz.
    REF_DIV_720P = 66           # 33 steps: 74.182 MHz (-0.09 %)
    REF_DIV_800X600 = 123       # 61 and 62 steps by turns: 39.805 MHz (-0.49 %)

    def __init__(self, *, video="720p", boot_image=()):
        self.video = self.VIDEO_MODES[video]
        self.boot_image = boot_image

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
        clocks = platform.create_clocks(m)
        sync_hz = int(platform.SYNC_HZ)
        usb_hz  = int(platform.USB_HZ)

        # --- USB -----------------------------------------------------------------------

        m.submodules.usb = usb = USBDevice(bus=platform.request("usb", 0))
        control_ep = usb.add_standard_control_endpoint(self.usb_descriptors())

        dfu = DFURuntimeHandler(if_num=0)
        control_ep.add_request_handler(dfu)

        # --- System bus -----------------------------------------------------------------

        m.submodules.system = system = DiVASystem(git_rev=git_rev(), boot_image=self.boot_image)

        # The connector is the FPGA's, until the firmware gives it to the camera.
        m.submodules.usb_switch = usb_switch = USBSwitch(
            freq=usb_hz, attach_delay=self.attach_delay, detach_delay=self.detach_delay,
            linger_delay=self.linger_delay)
        if ("usb_sw", 0) in platform.resources:         # (r0.2 has no switch)
            usb_sw = platform.request("usb_sw", 0)
            m.submodules.usb_to_boson_sync = FFSynchronizer(
                system.usb_to_boson, usb_switch.to_boson, o_domain="usb")
            m.submodules.usb_on_boson_sync = FFSynchronizer(~usb_switch.sel, system.usb_on_boson)
            m.d.comb += [usb_sw.sel.o.eq(usb_switch.sel), usb_sw.oe.o.eq(1),
                         system.usb_has_switch.eq(1)]

        # The CPU boots from the boot RAM (0x0); its debug port is at 0xF00F_0000.
        m.submodules.cpu = cpu = VexRiscv(reset_vector=0)
        wiring.connect(m, cpu.ibus, system.ibus)
        wiring.connect(m, cpu.dbus, system.dbus)
        wiring.connect(m, system.debug, cpu.debug)
        # The CPU is held in reset once a reboot is pending: it runs from the flash, and a fetch
        # cutting into the re-entry's WREN would boot the application, not stay in the
        # bootloader.
        cpu_hold = Signal()
        m.d.comb += [
            cpu.timer_irq.eq(system.timer_irq),
            cpu.irq.eq(system.irq),
            cpu.reset.eq(system.cpu_reset | cpu_hold),
        ]

        # The configuration flash: XIP reads at 0x2000_0000, the FLASH register's bit-bang
        # port, and the bootloader re-entry's WREN when it reboots.
        m.submodules.flash = flash = SPIFlash()
        m.submodules.flash_pins = SPIFlashPins(flash)
        wiring.connect(m, system.flash, flash.bus)
        m.d.comb += [
            flash.bb_en.eq(system.flash_bb[0]), flash.bb_cs.eq(system.flash_bb[1]),
            flash.bb_clk.eq(system.flash_bb[2]), flash.bb_mosi.eq(system.flash_bb[3]),
            system.flash_miso.eq(flash.bb_miso),
        ]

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

        # DVI (720p60 by default): the second PLL makes the 5x bit clock (ECLK) from a reference
        # divided from 360 MHz by PixelDiv, at run time; the pixel stream runs in `sclk`
        # (ECLK / 2 = 2.5x the pixel clock).
        # `clock_ref` sorts before `hdmi`: nextpnr gives out a bank's edge clocks in the order of
        # the cells' names, and the bridge in it reaches ECLK0 only.
        m.submodules.clock_ref = ref_div = ECP5ReferenceDivider(
            platform.request("ref_loop", 0, dir="-"), clocks.ref, clocks.lock,
            freq=platform.REF_HZ, init=self.REF_DIV_720P)
        m.d.comb += ref_div.div.eq(system.pixel_div)
        ref_freq = platform.REF_HZ * 4 / self.REF_DIV_720P
        platform.add_clock_constraint(ref_div.out, ref_freq)
        m.submodules.hdmi = hdmi = ECP5DVITransmitter(
            platform.request("hdmi", 0, dir="-"), self.video, clkin_freq=sync_hz,
            invert=HDMI_INVERT, ref_clk=ref_div.out, ref_freq=ref_freq)
        m.submodules.bars = bars = DomainRenamer("sclk")(ColourBars(self.video))
        # The raster's timing from the registers, into `sclk`: the commit toggle crosses a
        # stage behind the (held) values, so they have settled when it arrives.
        raster_s = Signal(len(system.raster.as_value()))
        commit_d = Signal()
        commit_s = Signal()
        m.submodules.raster_sync = FFSynchronizer(system.raster.as_value(), raster_s,
                                                  o_domain="sclk")
        m.d.sync += commit_d.eq(system.raster_commit)
        m.submodules.raster_commit_sync = FFSynchronizer(commit_d, commit_s, o_domain="sclk",
                                                         stages=3)
        m.d.comb += [hdmi.core.params.eq(raster_s), hdmi.core.commit.eq(commit_s),
                     bars.raster.eq(hdmi.core.raster)]

        # The camera's pixel clock (27 MHz while a Boson is attached; none otherwise).
        # The camera's reset and external sync are left undriven, as the LiteX design left
        # them (driving reset low would hold the camera in reset).
        # The I2C bus, open drain: a line is driven (low) while its output bit is 0.
        i2c = platform.request("i2c", 0)
        m.d.comb += [
            i2c.scl.o.eq(0), i2c.scl.oe.eq(~system.i2c_scl_o),
            i2c.sda.o.eq(0), i2c.sda.oe.eq(~system.i2c_sda_o),
        ]
        m.submodules.i2c_sync = FFSynchronizer(Cat(i2c.scl.i, i2c.sda.i),
                                               Cat(system.i2c_scl_i, system.i2c_sda_i),
                                               init=0b11)
        # The HDMI connector's DDC bus, the same way (level shifted to 5 V on the board).
        ddc = platform.request("hdmi_i2c", 0)
        m.d.comb += [
            ddc.scl.o.eq(0), ddc.scl.oe.eq(~system.ddc_scl_o),
            ddc.sda.o.eq(0), ddc.sda.oe.eq(~system.ddc_sda_o),
        ]
        m.submodules.ddc_sync = FFSynchronizer(Cat(ddc.scl.i, ddc.sda.i),
                                               Cat(system.ddc_scl_i, system.ddc_sda_i),
                                               init=0b11)

        boson = platform.request("boson", 0, dir={"reset": "-", "ext_sync": "-"})
        # The camera's reset, open drain: pulled low only while BosonCtrl.reset is set.
        m.submodules.boson_reset = boson_reset = io.Buffer("o", boson.reset)
        m.d.comb += [boson_reset.o.eq(0), boson_reset.oe.eq(system.boson_reset)]
        # External sync: a pulse over the first 4 lines of each output frame, so the camera
        # runs at the display's rate. Undriven until enabled (the camera, in master mode,
        # drives it).
        m.submodules.ext_sync = ext_sync = io.Buffer("o", boson.ext_sync)
        sync_en = Signal(2)
        m.submodules.ext_sync_en = FFSynchronizer(system.boson_ext_sync, sync_en,
                                                  o_domain="sclk")
        pulse = Signal()
        t = hdmi.core.timing
        # The compares are registered (with the strobe they go with), so the pulse is a cycle late.
        mid, mid_end = Signal(11), Signal(11)       # the second pulse's lines (double rate)
        line, rise, fall = Signal(), Signal(), Signal()
        m.d.sclk += [
            mid.eq(hdmi.core.raster.v_total >> 1),
            mid_end.eq(mid + 4),
            line.eq(t.valid & (t.x == 0)),
            rise.eq((t.y == 0) | (sync_en[1] & (t.y == mid))),
            fall.eq((t.y == 4) | (t.y == mid_end)),
        ]
        with m.If(line):
            with m.If(rise):
                m.d.sclk += pulse.eq(1)
            with m.Elif(fall):
                m.d.sclk += pulse.eq(0)
        m.d.comb += [ext_sync.o.eq(pulse), ext_sync.oe.eq(sync_en[0])]
        m.domains.boson = cd_boson = ClockDomain("boson")
        m.d.comb += cd_boson.clk.eq(boson.clk.i)
        m.submodules.boson_rst = ResetSynchronizer(C(0), domain="boson")
        platform.add_clock_constraint(boson.clk.i, 27e6)

        # Camera (or pattern) → HyperRAM frame buffers → tone map → a window in the raster,
        # over the colour bars.
        m.submodules.video = video = VideoPipeline(self.video)
        m.d.comb += [
            boson.tx.o.eq(system.boson_tx), system.boson_rx.eq(boson.rx.i),
            video.cam_data.eq(boson.data.i[:16]), video.cam_vsync.eq(boson.vsync.i),
            video.cam_valid.eq(boson.valid.i),
            bars.i.eq(hdmi.core.timing),
            video.raster_i.eq(bars.o), video.raster.eq(hdmi.core.raster),
        ]

        m.d.comb += hdmi.core.pixels.eq(video.raster_o)
        wiring.connect(m, system.video, video.ctrl)

        # --- HyperRAM -------------------------------------------------------------------

        # 144 MHz CK from the system PLL (`create_clocks`); the controller runs in `hr`, 72 MHz.
        m.submodules.hr_clocking = hr_clk = HyperRAMClocking(
            hr2x=clocks.hr2x, hr2x_90=clocks.hr2x_90, lock=clocks.lock, freq=platform.HR_HZ)
        m.submodules.hr_cdc = hr_cdc = WishboneCDC(
            addr_width=system.hyperram.adr.shape().width, i_domain="sync", o_domain="hr")
        m.submodules.hr_core = hr_core = DomainRenamer("hr")(HyperRAMCore(
            addr_width=system.hyperram.adr.shape().width))
        m.submodules.hr_phy = hr_phy = ECP5HyperBusPHY(
            platform.request("hyperram", 0, dir="-"), hr_clk)
        # The memory test shares the controller with the system bus, in `hr`.
        aw = system.hyperram.adr.shape().width
        m.submodules.hr_test = hr_test = Memtest(addr_width=aw, domain="hr", ctrl_domain="sync",
                                                 burst=64)
        m.submodules.hr_arbiter = hr_arbiter = DomainRenamer("hr")(
            wishbone.Arbiter(addr_width=aw, data_width=32, granularity=8,
                             features={"cti", "bte"}))
        hr_arbiter.add(hr_cdc.sub_bus)
        hr_arbiter.add(hr_test.bus)
        hr_arbiter.add(video.write_bus)
        hr_arbiter.add(video.read_bus)
        hr_arbiter.add(video.overlay_bus)
        hr_arbiter.add(video.blit_bus)
        wiring.connect(m, system.hyperram, hr_cdc.bus)
        wiring.connect(m, hr_arbiter.bus, hr_core.bus)
        wiring.connect(m, system.hr_test, hr_test.ctrl)
        wiring.connect(m, hr_core.phy, hr_phy.phy)

        m.submodules.hr_reg_space_sync = FFSynchronizer(system.hr_reg_space, hr_core.reg_space,
                                                        o_domain="hr")
        ctl = system.hr_phy
        m.d.comb += [
            hr_phy.io_delay.loadn.eq(ctl[0]), hr_phy.io_delay.move.eq(ctl[1]),
            hr_phy.io_delay.direction.eq(ctl[2]),
            hr_phy.clk_delay.loadn.eq(ctl[3]), hr_phy.clk_delay.move.eq(ctl[4]),
            hr_phy.clk_delay.direction.eq(ctl[5]),
            hr_clk.slip_hr2x.eq(ctl[6]), hr_clk.slip_hr2x90.eq(ctl[7]),
            clocks.phase.sel.eq(ctl[8:10]), clocks.phase.dir.eq(ctl[10]),
            clocks.phase.step.eq(ctl[11]), clocks.phase.load.eq(ctl[12]),
            system.hr_locked.eq(clocks.lock),
            system.hr_lock_losses.eq(clocks.lock_losses),
            system.hr_timeouts.eq(hr_core.timeouts),
        ]

        # --- Reconfiguration -----------------------------------------------------------

        m.submodules.reentry = reentry = BootloaderReentry(own_pins=False)
        m.d.comb += [
            flash.override.eq(reentry.active), flash.ov_cs.eq(reentry.cs),
            flash.ov_clk.eq(reentry.clk), flash.ov_mosi.eq(reentry.mosi),
        ]

        # A reboot (from DFU_DETACH or the Reboot register) waits `linger_delay` so the host's
        # request finishes, drops off the bus for `detach_delay`, then reconfigures.
        detached = Signal()
        m.submodules.detach_sync = FFSynchronizer(dfu.detached, detached)
        to_bootloader = Signal()
        to_app        = Signal()
        with m.If(detached | system.bootloader):
            m.d.sync += to_bootloader.eq(1)
        with m.If(system.reboot):
            m.d.sync += to_app.eq(1)
        leaving = to_bootloader | to_app
        m.d.sync += cpu_hold.eq(leaving)

        m.submodules.reboot_timer = reboot_timer = RebootTimer(
            linger=int(sync_hz * self.linger_delay), detach=int(sync_hz * self.detach_delay))
        m.d.comb += [
            reboot_timer.leave.eq(leaving),
            reentry.bootloader.eq(reboot_timer.fire & to_bootloader),
            reentry.reboot.eq(reboot_timer.fire & ~to_bootloader),
        ]

        leaving_usb = Signal()
        m.submodules.leaving_sync = FFSynchronizer(reboot_timer.off_bus, leaving_usb, o_domain="usb")
        m.d.comb += [
            usb.connect.eq(usb_switch.connect & ~dfu.detached & ~leaving_usb),
            usb.full_speed_only.eq(1),
        ]

        return m
