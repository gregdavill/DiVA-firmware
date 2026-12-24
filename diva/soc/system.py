"""The DiVA system bus: a Wishbone decoder in `sync`, its initiators, and the CSR decoder that the
peripherals' registers are on.

Initiators (round-robin, held for a whole cycle): the USB bridge (`bus`), and the CPU's
instruction and data buses (`ibus`, `dbus`).

The Wishbone address map is `diva.rdl`'s `diva` addrmap (bytes): the boot RAM (preloaded,
`boot_image`), the HyperRAM (`hyperram` port), the SPI flash (read only, run in place: `flash`
port), the peripherals (`csr`) and the CPU's debug port (`debug` port). The constants below are
read from it (memory_map.py), not written here.

Each peripheral in the RDL's `csr` block is a window of the CSR decoder, at its offset there. The
system has two of its own, `sys` and `timer`; whoever makes the others adds them by their names
in the RDL, all of them, before the system is elaborated:

    system.add("i2c", i2c)
"""

import subprocess
from pathlib import Path

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out
from amaranth.utils import ceil_log2
from amaranth_soc import csr, wishbone
from amaranth_soc.csr.wishbone import WishboneCSRBridge
from amaranth_soc.memory import MemoryMap

from diva.blocks.ram import WishboneRAM
from diva.blocks.rdl import RdlPeripheral
from diva.blocks.timer import Timer
from diva.soc.memory_map import memory_map, RDL_PATH

__all__ = ["DiVASystem", "SystemControl", "BOOTRAM_BASE", "BOOTRAM_SIZE", "CSR_BASE",
           "DEBUG_BASE", "FLASH_BASE", "FLASH_SIZE", "HYPERRAM_BASE", "HYPERRAM_SIZE",
           "HYPERRAM_SIGNATURE", "FLASH_SIGNATURE", "BOARD_ID", "RDL_PATH", "REBOOT_KEY",
           "BOOTLOADER_KEY", "WB_SIGNATURE", "git_rev"]

_MM = memory_map()
_C = _MM.constants
BOOTRAM_BASE,  BOOTRAM_SIZE  = _C["BOOTRAM_BASE"],  _C["BOOTRAM_SIZE"]
HYPERRAM_BASE, HYPERRAM_SIZE = _C["HYPERRAM_BASE"], _C["HYPERRAM_SIZE"]
FLASH_BASE,    FLASH_SIZE    = _C["FLASH_BASE"],    _C["FLASH_SIZE"]
CSR_BASE,      CSR_SIZE      = _C["CSR_BASE"],      _C["CSR_SIZE"]
DEBUG_BASE,    DEBUG_SIZE    = _C["DEBUG_BASE"],    _C["DEBUG_SIZE"]
BOARD_ID                     = _C["SYS_ID_VALUE_RESET"]
REBOOT_KEY                   = _C["SYS_REBOOT_KEY_REBOOT"]
BOOTLOADER_KEY               = _C["SYS_REBOOT_KEY_BOOTLOADER"]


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


class SystemControl(RdlPeripheral):
    """The system control registers. `reboot` / `bootloader` are pulses; the LED shows `blink`
    in green, unless the Leds register takes it over."""
    def __init__(self, *, git_rev=0):
        self._git_rev = git_rev
        super().__init__("sys.rdl", {
            "buttons":    In(2),
            "blink":      In(1),
            "bus_error":  In(1),        # an access has timed out: a pulse
            "led":        Out(3),
            "reboot":     Out(1),
            "bootloader": Out(1),
            "cpu_reset":  Out(1),
        })

    def elaborate(self, platform):
        m = super().elaborate(platform)
        r = self.regs
        bus_errors = Signal(16)
        with m.If(self.bus_error):
            m.d.sync += bus_errors.eq(bus_errors + 1)
        leds, key = r.leds.f, r.reboot.f.key
        m.d.comb += [
            r.id.f.value.r_data.eq(BOARD_ID),
            r.git_rev.f.value.r_data.eq(self._git_rev),
            r.buttons.f.a.r_data.eq(self.buttons[0]),
            r.buttons.f.b.r_data.eq(self.buttons[1]),
            r.bus_errors.f.count.r_data.eq(bus_errors),
            self.led.eq(Mux(leds.manual.data, leds.rgb.data, Cat(C(0, 1), self.blink, C(0, 1)))),
            self.reboot.eq(key.w_stb & (key.w_data == REBOOT_KEY)),
            self.bootloader.eq(key.w_stb & (key.w_data == BOOTLOADER_KEY)),
            self.cpu_reset.eq(r.cpu_ctrl.f.reset.data),
        ]
        return m


class DiVASystem(wiring.Component):
    """`bus`: the USB bridge's Wishbone, in `sync`; `ibus`/`dbus`: the CPU's.

    `buttons` in (synchronised), `led` out (R, G, B), and the reboot requests `reboot` /
    `bootloader` out (one-cycle pulses from the Reboot register); `timer_irq` and `cpu_reset`
    go to the CPU.

    Targets outside the system: `hyperram` (to the controller, across a CDC), `flash` (the XIP
    controller), `debug` (the CPU's debug port), and the peripherals (`add`).
    """

    bus:          In(WB_SIGNATURE)
    ibus:         In(WB_SIGNATURE)
    dbus:         In(WB_SIGNATURE)
    hyperram:     Out(HYPERRAM_SIGNATURE)
    flash:        Out(FLASH_SIGNATURE)
    debug:        Out(DEBUG_SIGNATURE)
    buttons:      In(2)
    led:          Out(3)
    reboot:       Out(1)
    bootloader:   Out(1)
    timer_irq:    Out(1)
    cpu_reset:    Out(1)

    TIMEOUT = 8192  # sync cycles (137 us) before an access with no ack is ended: well over
                    # a HyperRAM access queued behind every video engine's burst (~10 us)

    def __init__(self, *, git_rev=0, boot_image=()):
        self._boot_image = boot_image
        # An 8-bit CSR bus, so the Wishbone side of the bridge has byte granularity; the
        # bridge splits each 32-bit access into four, and each peripheral's CSR multiplexer
        # makes a register's read and write atomic.
        self._csr = csr.Decoder(addr_width=ceil_log2(CSR_SIZE), data_width=8)
        self._missing = dict(_MM.peripherals)
        super().__init__()
        self._sys, self._timer = SystemControl(git_rev=git_rev), Timer()
        self.add("sys", self._sys)
        self.add("timer", self._timer)

    @property
    def missing(self):
        """The peripherals in the RDL that have yet to be added: name → Peripheral."""
        return dict(self._missing)

    def add(self, name, peripheral):
        """Put an RdlPeripheral's registers at the address of `name` in the RDL: they must be of
        the type that is there."""
        if name not in self._missing:
            raise ValueError(f"peripheral {name!r} is not in the memory map, or already added")
        want = self._missing[name]
        if peripheral.rdl_type != want.type:
            raise ValueError(f"peripheral {name!r} has {peripheral.rdl_type}, not {want.type}")
        self._csr.add(peripheral.csr, name=name, addr=want.base - CSR_BASE)
        del self._missing[name]

    def elaborate(self, platform):
        m = Module()

        if self._missing:
            raise ValueError(f"peripherals not added: {', '.join(self._missing)}")
        m.submodules.csr_dec = self._csr
        m.submodules.wb_csr = wb_csr = WishboneCSRBridge(self._csr.bus, data_width=32)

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
        with m.If(~(bus.cyc & bus.stb) | sub.ack | timed_out):
            m.d.sync += wait.eq(0)
        with m.Else():
            m.d.sync += wait.eq(wait + 1)
        m.d.comb += [
            sub.adr.eq(bus.adr), sub.dat_w.eq(bus.dat_w), sub.sel.eq(bus.sel),
            sub.we.eq(bus.we), sub.cyc.eq(bus.cyc & ~timed_out), sub.stb.eq(bus.stb),
            bus.ack.eq(sub.ack | timed_out),
            bus.dat_r.eq(Mux(sub.ack, sub.dat_r, 0)),
        ]

        m.submodules.sys = sys = self._sys
        m.submodules.timer = timer = self._timer
        m.d.comb += [
            sys.bus_error.eq(timed_out),
            sys.blink.eq(timer.uptime[25]),         # ~1 Hz (60 MHz)
            sys.buttons.eq(self.buttons), self.led.eq(sys.led),
            self.reboot.eq(sys.reboot), self.bootloader.eq(sys.bootloader),
            self.cpu_reset.eq(sys.cpu_reset), self.timer_irq.eq(timer.irq),
        ]

        return m
