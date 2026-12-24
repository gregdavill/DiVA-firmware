"""The DiVA system bus: a Wishbone decoder in `sync`, its initiators and the system registers.

Initiators (round-robin, held for a whole cycle): the USB bridge (`bus`), and the CPU's
instruction and data buses (`ibus`, `dbus`).

The Wishbone address map is `registers.rdl`'s `diva` addrmap (bytes): the boot RAM (preloaded,
`boot_image`), the HyperRAM (`hyperram` port), the SPI flash (read only, run in place: `flash`
port), the system control registers (`csr`) and the CPU's debug port (`debug` port). The
constants below are read from it (memory_map.py), not written here.
"""

import subprocess
from pathlib import Path

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.cdc import FFSynchronizer
from amaranth.lib.wiring import In, Out
from amaranth_soc import csr, wishbone
from amaranth_soc.csr.wishbone import WishboneCSRBridge
from amaranth_soc.memory import MemoryMap

from diva.blocks.display.timing import RasterParams
from diva.blocks.memtest import MemtestControl
from diva.blocks.ram import WishboneRAM
from diva.blocks.rdl import RdlRegisters
from diva.blocks.video.pipeline import VideoControl
from diva.blocks.uart import UART
from diva.platform import DiVAR0_3Platform
from diva.soc.memory_map import memory_map, RDL_PATH

BOSON_BAUD = 921600

__all__ = ["DiVASystem", "BOOTRAM_BASE", "BOOTRAM_SIZE", "CSR_BASE", "DEBUG_BASE",
           "FLASH_BASE", "FLASH_SIZE", "HYPERRAM_BASE", "HYPERRAM_SIZE", "HYPERRAM_SIGNATURE",
           "FLASH_SIGNATURE", "BOARD_ID", "RDL_PATH", "REBOOT_KEY", "BOOTLOADER_KEY",
           "WB_SIGNATURE", "git_rev"]

_MM = memory_map()
_C = _MM.constants
BOOTRAM_BASE,  BOOTRAM_SIZE  = _C["BOOTRAM_BASE"],  _C["BOOTRAM_SIZE"]
HYPERRAM_BASE, HYPERRAM_SIZE = _C["HYPERRAM_BASE"], _C["HYPERRAM_SIZE"]
FLASH_BASE,    FLASH_SIZE    = _C["FLASH_BASE"],    _C["FLASH_SIZE"]
CSR_BASE                     = _C["CSR_BASE"]
DEBUG_BASE,    DEBUG_SIZE    = _C["DEBUG_BASE"],    _C["DEBUG_SIZE"]
BOARD_ID                     = _C["ID_VALUE_RESET"]
REBOOT_KEY                   = _C["REBOOT_KEY_REBOOT"]
BOOTLOADER_KEY               = _C["REBOOT_KEY_BOOTLOADER"]


def _wb(size):
    return wishbone.Signature(addr_width=(size // 4).bit_length() - 1, data_width=32,
                              granularity=8)


WB_SIGNATURE       = wishbone.Signature(addr_width=30, data_width=32, granularity=8)
HYPERRAM_SIGNATURE = _wb(HYPERRAM_SIZE)
FLASH_SIGNATURE    = _wb(FLASH_SIZE)
DEBUG_SIGNATURE    = _wb(DEBUG_SIZE)


def git_rev():
    """The checkout's commit as a 28-bit number (7 hex digits); 0 if unknown."""
    try:
        rev = subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], capture_output=True,
                             text=True, check=True, cwd=Path(__file__).parent).stdout.strip()
        return int(rev, 16)
    except (OSError, subprocess.CalledProcessError, ValueError):
        return 0


class DiVASystem(wiring.Component):
    """`bus`: the USB bridge's Wishbone, in `sync`; `ibus`/`dbus`: the CPU's.

    `buttons` in (synchronised), `led` out (R, G, B), and the reboot requests `reboot` /
    `bootloader` out (one-cycle pulses from the Reboot register).

    Targets outside the system: `hyperram` (to the controller, across a CDC), `flash` (the XIP
    controller) and `debug` (the CPU's debug port). `hr_phy` is the HrPhy register, out to the
    PHY and PLL, and `hr_reg_space` HrCtrl's; `hr_locked` and `hr_timeouts` are synchronised
    here. `flash_bb` (enable, cs, clk, mosi) and `flash_miso` are the flash bit-bang port;
    `timer_irq` and `cpu_reset` go to the CPU. `hr_test` controls the HyperRAM memory test,
    `video` the video pipeline; `boson_tx`/`boson_rx` are the camera's control UART.
    """

    bus:          In(WB_SIGNATURE)
    ibus:         In(WB_SIGNATURE)
    dbus:         In(WB_SIGNATURE)
    buttons:      In(2)
    led:          Out(3)
    reboot:       Out(1)
    bootloader:   Out(1)
    hyperram:     Out(HYPERRAM_SIGNATURE)
    flash:        Out(FLASH_SIGNATURE)
    debug:        Out(DEBUG_SIGNATURE)
    hr_phy:       Out(13)
    hr_reg_space: Out(1)
    hr_locked:    In(1)
    hr_lock_losses: In(8)
    hr_timeouts:  In(16)
    flash_bb:     Out(4)
    flash_miso:   In(1)
    timer_irq:    Out(1)
    irq:          Out(1)
    cpu_reset:    Out(1)
    hr_test:      Out(MemtestControl(HYPERRAM_SIGNATURE.addr_width))
    video:        Out(VideoControl())
    raster:       Out(RasterParams())   # held; `raster_commit` toggles after a change
    raster_commit: Out(1)
    boson_tx:     Out(1, init=1)
    boson_reset:  Out(1)
    pixel_div:    Out(8)
    boson_ext_sync: Out(2)        # [0] drive the pulses, [1] two a frame
    boson_rx:     In(1, init=1)
    usb_to_boson: Out(1)          # give the camera the USB connector
    usb_has_switch: In(1)
    usb_on_boson: In(1)           # it has it (synchronised)
    i2c_scl_o:    Out(1, init=1)
    i2c_sda_o:    Out(1, init=1)
    i2c_scl_i:    In(1, init=1)
    i2c_sda_i:    In(1, init=1)
    ddc_scl_o:    Out(1, init=1)
    ddc_sda_o:    Out(1, init=1)
    ddc_scl_i:    In(1, init=1)
    ddc_sda_i:    In(1, init=1)

    TIMEOUT = 8192  # sync cycles (137 us) before an access with no ack is ended: well over
                    # a HyperRAM access queued behind every video engine's burst (~10 us)

    def __init__(self, *, git_rev=0, boot_image=()):
        self._git_rev = git_rev
        self._boot_image = boot_image
        super().__init__()

    def elaborate(self, platform):
        m = Module()

        # An 8-bit CSR bus, so the Wishbone side of the bridge has byte granularity; the
        # bridge splits each 32-bit access into four, and the CSR multiplexer makes a
        # register's read and write atomic.
        m.submodules.regs = regs = RdlRegisters(RDL_PATH, addr_width=9, data_width=8,
                                                top="registers")
        csr_dec = csr.Decoder(addr_width=9, data_width=8)
        csr_dec.add(regs.bus, name="sys", addr=0)
        m.submodules.csr_dec = csr_dec
        m.submodules.wb_csr = wb_csr = WishboneCSRBridge(csr_dec.bus, data_width=32)

        m.submodules.bootram = bootram = WishboneRAM(size=BOOTRAM_SIZE, init=self._boot_image)
        bootram.bus.memory_map = MemoryMap(addr_width=BOOTRAM_SIZE.bit_length() - 1,
                                           data_width=8)

        m.submodules.wb_dec = wb_dec = wishbone.Decoder(addr_width=30, data_width=32,
                                                        granularity=8)
        wb_dec.add(bootram.bus, addr=BOOTRAM_BASE)
        for port, base, size in ((self.hyperram, HYPERRAM_BASE, HYPERRAM_SIZE),
                                 (self.flash, FLASH_BASE, FLASH_SIZE),
                                 (self.debug, DEBUG_BASE, DEBUG_SIZE)):
            port.memory_map = MemoryMap(addr_width=size.bit_length() - 1, data_width=8)
            wb_dec.add(wiring.flipped(port), addr=base)
        wb_dec.add(wb_csr.wb_bus, addr=CSR_BASE)

        m.submodules.arbiter = arbiter = wishbone.Arbiter(addr_width=30, data_width=32,
                                                          granularity=8)
        for port in (self.bus, self.ibus, self.dbus):
            arbiter.add(wiring.flipped(port))

        # The decoder never acks an access outside every window: time such an access out,
        # ack it with zeros and count it, rather than hang the initiator.
        bus, sub = arbiter.bus, wb_dec.bus
        wait = Signal(range(self.TIMEOUT + 1))
        timed_out = wait == self.TIMEOUT
        bus_errors = Signal(16)
        with m.If(~(bus.cyc & bus.stb) | sub.ack | timed_out):
            m.d.sync += wait.eq(0)
        with m.Else():
            m.d.sync += wait.eq(wait + 1)
        with m.If(timed_out):
            m.d.sync += bus_errors.eq(bus_errors + 1)
        m.d.comb += [
            sub.adr.eq(bus.adr), sub.dat_w.eq(bus.dat_w), sub.sel.eq(bus.sel),
            sub.we.eq(bus.we), sub.cyc.eq(bus.cyc & ~timed_out), sub.stb.eq(bus.stb),
            bus.ack.eq(sub.ack | timed_out),
            bus.dat_r.eq(Mux(sub.ack, sub.dat_r, 0)),
        ]

        uptime = Signal(32)
        m.d.sync += uptime.eq(uptime + 1)

        r = regs.regs
        m.d.comb += [
            r.id.f.value.r_data.eq(BOARD_ID),
            r.git_rev.f.value.r_data.eq(self._git_rev),
            r.uptime.f.value.r_data.eq(uptime),
            r.buttons.f.a.r_data.eq(self.buttons[0]),
            r.buttons.f.b.r_data.eq(self.buttons[1]),
            r.bus_errors.f.count.r_data.eq(bus_errors),
        ]

        # Status LED: green blink at ~1 Hz (60 MHz), unless the Leds register takes it over.
        with m.If(r.leds.f.manual.data):
            m.d.comb += self.led.eq(r.leds.f.rgb.data)
        with m.Else():
            m.d.comb += self.led.eq(Cat(C(0, 1), uptime[25], C(0, 1)))

        key = r.reboot.f.key
        m.d.comb += [
            self.reboot.eq(key.w_stb & (key.w_data == REBOOT_KEY)),
            self.bootloader.eq(key.w_stb & (key.w_data == BOOTLOADER_KEY)),
        ]

        # HyperRAM.
        p = r.hr_phy.f
        m.d.comb += self.hr_phy.eq(Cat(
            p.io_loadn.data, p.io_move.data, p.io_dir.data,
            p.clk_loadn.data, p.clk_move.data, p.clk_dir.data,
            p.slip_hr.data, p.slip_hr90.data,
            p.phase_sel.data, p.phase_dir.data, p.phase_step.data, p.phase_load.data))
        m.d.comb += self.hr_reg_space.eq(r.hr_ctrl.f.reg_space.data)
        locked = Signal()
        timeouts = Signal(16)
        m.submodules.hr_locked_sync = FFSynchronizer(self.hr_locked, locked)
        lock_losses = Signal(8)
        m.submodules.hr_lock_losses_sync = FFSynchronizer(self.hr_lock_losses, lock_losses)
        m.d.comb += r.hr_status.f.lock_losses.r_data.eq(lock_losses)
        m.submodules.hr_timeouts_sync = FFSynchronizer(self.hr_timeouts, timeouts)
        m.d.comb += [
            r.hr_status.f.locked.r_data.eq(locked),
            r.hr_timeouts.f.count.r_data.eq(timeouts),
        ]

        # Timer, flash bit-bang, CPU.
        diff = Signal(signed(32))
        m.d.comb += diff.eq(uptime - r.timer_cmp.f.value.data)
        m.d.sync += self.timer_irq.eq(r.timer_ctrl.f.enable.data & (diff >= 0))
        f = r.flash.f
        m.d.comb += [
            self.flash_bb.eq(Cat(f.enable.data, f.cs.data, f.clk.data, f.mosi.data)),
            r.flash_in.f.miso.r_data.eq(self.flash_miso),
            self.cpu_reset.eq(r.cpu_ctrl.f.reset.data),
        ]

        # HyperRAM memory test. The parameters are latched with the start, so a test runs
        # with what was asked even if the registers are written while it is busy.
        t, tc = self.hr_test, r.hr_test_ctrl.f
        start = tc.start.w_stb & tc.start.w_data
        with m.If(start & ~t.busy):
            m.d.sync += [
                t.write.eq(tc.write.w_data), t.read.eq(tc.read.w_data),
                t.base.eq(r.hr_test_base.f.value.data),
                t.length.eq(r.hr_test_length.f.value.data),
                t.seed.eq(r.hr_test_seed.f.value.data),
            ]
        m.d.sync += t.start.eq(start)
        m.d.comb += [
            r.hr_test_status.f.busy.r_data.eq(t.busy | t.start),
            r.hr_test_errors.f.count.r_data.eq(t.errors),
            r.hr_test_first.f.value.r_data.eq(t.first_error),
        ]

        # The Boson's control UART.
        m.submodules.boson_uart = uart = UART(
            divider=round(DiVAR0_3Platform.SYNC_HZ / BOSON_BAUD))
        m.d.comb += [
            self.i2c_scl_o.eq(r.i2c_out.f.scl.data), self.i2c_sda_o.eq(r.i2c_out.f.sda.data),
            r.i2c_in.f.scl.r_data.eq(self.i2c_scl_i), r.i2c_in.f.sda.r_data.eq(self.i2c_sda_i),
            self.ddc_scl_o.eq(r.ddc_out.f.scl.data), self.ddc_sda_o.eq(r.ddc_out.f.sda.data),
            r.ddc_in.f.scl.r_data.eq(self.ddc_scl_i), r.ddc_in.f.sda.r_data.eq(self.ddc_sda_i),
        ]
        tx, rx, us = r.boson_tx.f, r.boson_rx.f, r.boson_uart.f
        m.d.comb += [
            self.boson_tx.eq(uart.tx), uart.rx.eq(self.boson_rx),
            uart.tx_we.eq(tx.data.w_stb), uart.tx_data.eq(tx.data.w_data),
            rx.data.r_data.eq(uart.rx_data), rx.valid.r_data.eq(uart.rx_valid),
            uart.rx_pop.eq(rx.data.r_stb & uart.rx_valid),
            us.tx_full.r_data.eq(uart.tx_full), us.rx_valid.r_data.eq(uart.rx_valid),
            us.overruns.r_data.eq(uart.overruns), us.framing.r_data.eq(uart.framing),
        ]

        # Video.
        v = self.video
        # The overlay palette's entry: set by OverlayPalAddr, on by one each OverlayPalData.
        ov_addr = Signal(8)
        with m.If(r.overlay_pal_addr.f.addr.w_stb):
            m.d.sync += ov_addr.eq(r.overlay_pal_addr.f.addr.w_data)
        with m.Elif(r.overlay_pal_data.f.argb.w_stb):
            m.d.sync += ov_addr.eq(ov_addr + 1)
        m.d.comb += v.ov_pal_addr.eq(ov_addr)
        vc, vs, vw = r.video_ctrl.f, r.video_size.f, r.video_window.f
        tr, tl, pal = r.tone_range.f, r.tone_lut.f, r.palette.f
        m.d.comb += [
            v.enable.eq(vc.enable.data), v.source.eq(vc.source.data),
            v.pattern_mode.eq(vc.pattern_mode.data), v.smooth.eq(vc.smooth.data),
            v.out_w.eq(r.scale_out.f.out_w.data), v.out_h.eq(r.scale_out.f.out_h.data),
            v.h_step.eq(r.scale_h_step.f.step.data), v.h_start.eq(r.scale_h_start.f.start.data),
            v.v_step.eq(r.scale_v_step.f.step.data), v.v_start.eq(r.scale_v_start.f.start.data),
            v.skip_lines.eq(r.scale_skip.f.lines.data),
            v.bars.eq(vc.bars.data),
            v.width.eq(vs.width.data), v.height.eq(vs.height.data),
            v.x0.eq(vw.x0.data), v.y0.eq(vw.y0.data),
            v.frame_cycles.eq(r.pattern_period.f.cycles.data),
            v.lo.eq(tr.lo.data), v.gain.eq(tr.gain.data),
            v.lut_we.eq(tl.value.w_stb), v.lut_addr.eq(tl.addr.w_data),
            v.lut_data.eq(tl.value.w_data),
            v.tone_commit.eq(r.tone_ctrl.f.swap.w_stb), v.tone_swap.eq(r.tone_ctrl.f.swap.w_data),
            r.tone_status.f.pending.r_data.eq(v.tone_pending),
            r.tone_status.f.bank.r_data.eq(v.tone_bank),
            v.pal_we.eq(pal.rgb.w_stb), v.pal_addr.eq(pal.addr.w_data),
            v.pal_data.eq(pal.rgb.w_data),
            v.ov_enable.eq(r.overlay_ctrl.f.enable.data),
            v.ov_buffer.eq(r.overlay_ctrl.f.buffer.data),
            v.ov_width.eq(r.overlay_size.f.width.data),
            v.ov_height.eq(r.overlay_size.f.height.data),
            v.ov_x0.eq(r.overlay_pos.f.x0.data), v.ov_y0.eq(r.overlay_pos.f.y0.data),
            v.ov_pal_we.eq(r.overlay_pal_data.f.argb.w_stb),
            v.ov_pal_data.eq(r.overlay_pal_data.f.argb.w_data),
            r.overlay_status.f.frames.r_data.eq(v.ov_frames),
            v.blit_start.eq(r.blit_head.f.addr.w_stb),
            v.blit_head.eq(r.blit_head.f.addr.w_data),
            r.blit_status.f.busy.r_data.eq(v.blit_busy),
            r.blit_status.f.error.r_data.eq(v.blit_error),
            r.blit_status.f.count.r_data.eq(v.blit_count),
            r.overlay_shown.f.buffer.r_data.eq(v.ov_shown),
            v.telem_rows.eq(r.telem_ctrl.f.rows.data),
            v.drop_repeats.eq(r.boson_ctrl.f.drop_repeats.data),
            v.telem_addr.eq(r.telem_index.f.index.data),
            r.telem_data.f.value.r_data.eq(v.telem_data),
            r.overlay_status.f.late.r_data.eq(v.ov_late),
            v.hist_lo.eq(r.hist_ctrl.f.lo.data), v.hist_shift.eq(r.hist_ctrl.f.shift.data),
            v.hist_addr.eq(r.hist_index.f.index.data),
            r.hist_count.f.count.r_data.eq(v.hist_count),
        ]

        m.d.comb += self.pixel_div.eq(r.pixel_div.f.div.data)
        m.d.comb += [self.boson_reset.eq(r.boson_ctrl.f.reset.data),
                     self.boson_ext_sync.eq(Cat(r.boson_ctrl.f.ext_sync.data,
                                                r.boson_ctrl.f.double_rate.data))]

        m.d.comb += [self.usb_to_boson.eq(r.usb_ctrl.f.boson.data),
                     r.usb_status.f.has_switch.r_data.eq(self.usb_has_switch),
                     r.usb_status.f.boson.r_data.eq(self.usb_on_boson)]

        # The output raster.
        h0, h1, v0, v1 = r.raster_h0.f, r.raster_h1.f, r.raster_v0.f, r.raster_v1.f
        m.d.comb += [
            self.raster.h_active.eq(h0.active.data), self.raster.h_front.eq(h0.front.data),
            self.raster.h_sync.eq(h1.sync.data), self.raster.h_back.eq(h1.back.data),
            self.raster.h_pos.eq(h1.positive.data),
            self.raster.v_active.eq(v0.active.data), self.raster.v_front.eq(v0.front.data),
            self.raster.v_sync.eq(v1.sync.data), self.raster.v_back.eq(v1.back.data),
            self.raster.v_pos.eq(v1.positive.data),
        ]
        with m.If(r.raster_commit.f.commit.w_stb):
            m.d.sync += self.raster_commit.eq(~self.raster_commit)

        # Interrupts: pending bits set by the events, cleared by IrqClear.
        pending = Signal(3)
        events = Cat(v.frame_event, v.blit_event, v.hist_event)
        cl = r.irq_clear.f
        clear = Cat(cl.frame.w_stb & cl.frame.w_data, cl.blit.w_stb & cl.blit.w_data,
                    cl.hist.w_stb & cl.hist.w_data)
        m.d.sync += pending.eq((pending & ~clear) | events)
        en = r.irq_enable.f
        m.d.comb += [
            r.irq_pending.f.frame.r_data.eq(pending[0]),
            r.irq_pending.f.blit.r_data.eq(pending[1]),
            r.irq_pending.f.hist.r_data.eq(pending[2]),
        ]
        m.d.sync += self.irq.eq((pending & Cat(en.frame.data, en.blit.data, en.hist.data)).any())
        for reg, fields in (
                (r.video_ingest, (("good", "ingest_good"), ("bad", "ingest_bad"))),
                (r.video_write, (("written", "written"), ("dropped", "dropped"))),
                (r.video_read, (("frames", "read_frames"), ("abandoned", "abandoned"))),
                (r.video_show, (("shown", "shown"), ("late", "late"))),
                (r.video_restarts, (("restarts", "restarts"),)),
                (r.boson_status, (("frames", "boson_frames"), ("overflow", "boson_overflow"))),
                (r.boson_errors, (("short", "boson_short"), ("long", "boson_long"))),
                (r.hist_frames, (("frames", "hist_frames"), ("missed", "hist_missed"))),
                (r.hist_range, (("min", "hist_min"), ("max", "hist_max"))),
                (r.hist_peak, (("index", "hist_max_at"), ("buffer", "frame_shown"))),
                (r.video_cadence, (("skipped", "skipped"), ("repeated", "repeated"))),
                (r.boson_repeats, (("repeats", "port_repeats"),)),
                (r.boson_fresh, (("frames", "boson_fresh"),)),
                (r.boson_hash, (("lo", "boson_hash_lo"), ("hi", "boson_hash_hi")))):
            for field, port in fields:
                m.d.comb += getattr(reg.f, field).r_data.eq(getattr(v, port))

        return m
