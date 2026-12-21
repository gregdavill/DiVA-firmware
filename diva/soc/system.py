"""The DiVA system bus: a Wishbone decoder in `sync` and the system control registers.

Wishbone address map (bytes):

    0x1000_0000  HYPERRAM_BASE  HyperRAM, 8 MiB (`hyperram` port)
    0xF000_0000  CSR_BASE       system control registers (`registers.rdl`)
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

from diva.blocks.rdl import RdlRegisters

__all__ = ["DiVASystem", "CSR_BASE", "HYPERRAM_BASE", "HYPERRAM_SIZE", "HYPERRAM_SIGNATURE", "BOARD_ID", "RDL_PATH", "REBOOT_KEY", "BOOTLOADER_KEY",
           "WB_SIGNATURE", "git_rev"]

RDL_PATH = Path(__file__).parent / "registers.rdl"
CSR_BASE = 0xF000_0000
HYPERRAM_BASE = 0x1000_0000
HYPERRAM_SIZE = 8 << 20
BOARD_ID = 0xD1FA0001

REBOOT_KEY     = 0xAC
BOOTLOADER_KEY = 0xB0

WB_SIGNATURE = wishbone.Signature(addr_width=30, data_width=32, granularity=8)
HYPERRAM_SIGNATURE = wishbone.Signature(addr_width=(HYPERRAM_SIZE // 4).bit_length() - 1,
                                        data_width=32, granularity=8)


def git_rev():
    """The checkout's commit as a 28-bit number (7 hex digits); 0 if unknown."""
    try:
        rev = subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], capture_output=True,
                             text=True, check=True, cwd=Path(__file__).parent).stdout.strip()
        return int(rev, 16)
    except (OSError, subprocess.CalledProcessError, ValueError):
        return 0


class DiVASystem(wiring.Component):
    """`bus`: the Wishbone bus into the system, in `sync`.

    `buttons` in (synchronised), `led` out (R, G, B), and the reboot requests `reboot` /
    `bootloader` out (one-cycle pulses from the Reboot register).

    `hyperram` is the HyperRAM window, out to the controller (across a CDC). `hr_phy` is the
    HrPhy register, out to the PHY and PLL, and `hr_reg_space` HrCtrl's; `hr_locked` and `hr_timeouts` are synchronised here.
    """

    bus:         In(WB_SIGNATURE)
    buttons:     In(2)
    led:         Out(3)
    reboot:      Out(1)
    bootloader:  Out(1)
    hyperram:    Out(HYPERRAM_SIGNATURE)
    hr_phy:      Out(13)
    hr_reg_space: Out(1)
    hr_locked:   In(1)
    hr_timeouts: In(16)

    TIMEOUT = 256   # sync cycles before an access with no ack is ended

    def __init__(self, *, git_rev=0):
        self._git_rev = git_rev
        super().__init__()

    def elaborate(self, platform):
        m = Module()

        # An 8-bit CSR bus, so the Wishbone side of the bridge has byte granularity; the
        # bridge splits each 32-bit access into four, and the CSR multiplexer makes a
        # register's read and write atomic.
        m.submodules.regs = regs = RdlRegisters(RDL_PATH, addr_width=6, data_width=8)
        csr_dec = csr.Decoder(addr_width=8, data_width=8)
        csr_dec.add(regs.bus, name="sys", addr=0)
        m.submodules.csr_dec = csr_dec
        m.submodules.wb_csr = wb_csr = WishboneCSRBridge(csr_dec.bus, data_width=32)

        m.submodules.wb_dec = wb_dec = wishbone.Decoder(addr_width=30, data_width=32,
                                                        granularity=8)
        wb_dec.add(wb_csr.wb_bus, addr=CSR_BASE)
        self.hyperram.memory_map = MemoryMap(addr_width=HYPERRAM_SIZE.bit_length() - 1,
                                             data_width=8)
        wb_dec.add(wiring.flipped(self.hyperram), addr=HYPERRAM_BASE)

        # The decoder never acks an access outside every window: time such an access out,
        # ack it with zeros and count it, rather than hang the initiator (the USB bridge
        # would wait for good).
        bus, sub = self.bus, wb_dec.bus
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
        m.submodules.hr_timeouts_sync = FFSynchronizer(self.hr_timeouts, timeouts)
        m.d.comb += [
            r.hr_status.f.locked.r_data.eq(locked),
            r.hr_timeouts.f.count.r_data.eq(timeouts),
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

        return m
