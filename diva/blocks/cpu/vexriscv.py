"""VexRiscv
(`verilog/VexRiscv_Debug.v`, LiteX's "standard+debug": RV32IM with a barrel shifter, a
single-cycle multiplier (DSP) and an iterative divider, 4 KiB instruction cache, 4 KiB
write-through data cache (from 0x8000_0000 uncached: the registers, the debug port), 2 hardware
breakpoints,
DebugPlugin), from pythondata-cpu-vexriscv `642ecfe` (VexRiscv `b6118e5c`), MIT licence.

The DebugPlugin's bus is presented as a Wishbone target (`debug`, 64 words) the way LiteX does
it, so `wishbone-tool -s gdb` finds it at its default 0xF00F_0000 and serves GDB over the USB
Wishbone bridge.
"""

from pathlib import Path

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out
from amaranth_soc import wishbone

__all__ = ["VexRiscv", "DebugBridge", "DEBUG_SIGNATURE"]

VERILOG = Path(__file__).parent / "verilog" / "VexRiscv_Debug.v"
BUS_SIGNATURE = wishbone.Signature(addr_width=30, data_width=32, granularity=8)
DEBUG_SIGNATURE = wishbone.Signature(addr_width=6, data_width=32, granularity=8)


class DebugBridge(wiring.Component):
    """Wishbone -> the DebugPlugin's command/response bus (LiteX's `add_debug`): one command
    per access, acked once the plugin takes it; reads return the plugin's response data."""
    bus:          In(DEBUG_SIGNATURE)
    cmd_valid:    Out(1)
    cmd_wr:       Out(1)
    cmd_address:  Out(8)
    cmd_data:     Out(32)
    cmd_ready:    In(1)
    rsp_data:     In(32)

    def elaborate(self, platform):
        m = Module()
        bus = self.bus
        in_progress, complete, wait_ack = Signal(), Signal(), Signal()
        ack = Signal()
        m.d.comb += bus.ack.eq(ack)
        m.d.sync += bus.dat_r.eq(self.rsp_data)

        with m.If(bus.cyc & bus.stb & ~in_progress & ~complete & ~wait_ack):
            m.d.sync += [
                self.cmd_data.eq(bus.dat_w),
                self.cmd_address.eq(Cat(C(0, 2), bus.adr)),
                self.cmd_wr.eq(bus.we),
                self.cmd_valid.eq(1),
                in_progress.eq(1),
                complete.eq(0),
                ack.eq(0),
            ]
        with m.Elif(in_progress):
            with m.If(self.cmd_ready):
                m.d.sync += [
                    self.cmd_valid.eq(0),
                    self.cmd_wr.eq(0),
                    complete.eq(1),
                    in_progress.eq(0),
                ]
        with m.Elif(complete):
            m.d.sync += [complete.eq(0), ack.eq(1), wait_ack.eq(1)]
        with m.Elif(wait_ack & ~(bus.cyc & bus.stb)):
            m.d.sync += [wait_ack.eq(0), ack.eq(0)]
        with m.Elif(ack):
            m.d.sync += ack.eq(0)   # one cycle, even if the initiator holds the strobe
        return m


class VexRiscv(wiring.Component):
    """`ibus`/`dbus`: Wishbone initiators (classic; the instruction cache fills lines with
    incrementing bursts, holding CYC). `debug`: the DebugPlugin, as a Wishbone target.
    `irq`: the external interrupt lines (VexRiscv's machine external interrupt array, enabled
    and pending through its CSRs 0xBC0/0xFC0); `timer_irq`: MTIP."""
    ibus:      Out(BUS_SIGNATURE)
    dbus:      Out(BUS_SIGNATURE)
    debug:     In(DEBUG_SIGNATURE)
    irq:       In(32)
    timer_irq: In(1)
    reset:     In(1)
    halted:    Out(1)

    def __init__(self, *, reset_vector=0):
        self.reset_vector = reset_vector
        super().__init__()

    def elaborate(self, platform):
        m = Module()
        m.submodules.debug_bridge = bridge = DebugBridge()
        wiring.connect(m, wiring.flipped(self.debug), bridge.bus)

        # A reset requested from the debugger: reset the CPU, and end any access it had open
        # with an error so its bus state machines restart cleanly (as LiteX does).
        reset_out = Signal()
        debug_reset = Signal()
        ibus_err, dbus_err = Signal(), Signal()
        m.d.sync += debug_reset.eq(reset_out)
        with m.If(reset_out):
            m.d.sync += [
                ibus_err.eq(self.ibus.cyc & self.ibus.stb),
                dbus_err.eq(self.dbus.cyc & self.dbus.stb),
            ]
        with m.Else():
            m.d.sync += [ibus_err.eq(0), dbus_err.eq(0)]

        rst = ResetSignal("sync")
        m.submodules.vexriscv = Instance("VexRiscv",
            i_clk=ClockSignal("sync"),
            i_reset=rst | debug_reset | self.reset,
            i_debugReset=rst,
            i_externalResetVector=C(self.reset_vector, 32),
            i_timerInterrupt=self.timer_irq,
            i_softwareInterrupt=C(0, 1),
            i_externalInterruptArray=self.irq,

            i_debug_bus_cmd_valid=bridge.cmd_valid,
            o_debug_bus_cmd_ready=bridge.cmd_ready,
            i_debug_bus_cmd_payload_wr=bridge.cmd_wr,
            i_debug_bus_cmd_payload_address=bridge.cmd_address,
            i_debug_bus_cmd_payload_data=bridge.cmd_data,
            o_debug_bus_rsp_data=bridge.rsp_data,
            o_debug_resetOut=reset_out,
            o_halted=self.halted,

            o_iBusWishbone_CYC=self.ibus.cyc,
            o_iBusWishbone_STB=self.ibus.stb,
            i_iBusWishbone_ACK=self.ibus.ack,
            o_iBusWishbone_WE=self.ibus.we,
            o_iBusWishbone_ADR=self.ibus.adr,
            i_iBusWishbone_DAT_MISO=self.ibus.dat_r,
            o_iBusWishbone_DAT_MOSI=self.ibus.dat_w,
            o_iBusWishbone_SEL=self.ibus.sel,
            i_iBusWishbone_ERR=ibus_err,
            o_iBusWishbone_CTI=Signal(3),
            o_iBusWishbone_BTE=Signal(2),

            o_dBusWishbone_CYC=self.dbus.cyc,
            o_dBusWishbone_STB=self.dbus.stb,
            i_dBusWishbone_ACK=self.dbus.ack,
            o_dBusWishbone_WE=self.dbus.we,
            o_dBusWishbone_ADR=self.dbus.adr,
            i_dBusWishbone_DAT_MISO=self.dbus.dat_r,
            o_dBusWishbone_DAT_MOSI=self.dbus.dat_w,
            o_dBusWishbone_SEL=self.dbus.sel,
            i_dBusWishbone_ERR=dbus_err,
            o_dBusWishbone_CTI=Signal(3),
            o_dBusWishbone_BTE=Signal(2),
        )
        if platform is not None:
            platform.add_file(VERILOG.name, VERILOG.read_text())
        return m
