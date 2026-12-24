"""The system bus as the USB bridge sees it: through the Wishbone CDC from `usb` (12 MHz)
into `sync` (60 MHz)."""

import gc
import unittest
import warnings

from amaranth import *
from amaranth.lib import wiring
from amaranth.sim import Simulator

from diva.blocks.memtest import MemtestRegisters
from diva.blocks.rdl import RdlPeripheral
from diva.blocks.wishbone_cdc import WishboneCDC
from diva.soc.memory_map import memory_map, RDL_PATH
from diva.soc.system import (DiVASystem, BOARD_ID, REBOOT_KEY, BOOTLOADER_KEY, HYPERRAM_BASE,
                             HYPERRAM_SIGNATURE)
from diva.sw.wb import registers

REG = registers()


BOOT_IMAGE = [0x11111111, 0x22222222, 0x33333333, 0x44444444]


class Harness(Elaboratable):
    def __init__(self):
        self.cdc = WishboneCDC(addr_width=30, i_domain="usb", o_domain="sync")
        self.system = DiVASystem(git_rev=0x1234567, boot_image=BOOT_IMAGE)
        # The memory test's peripheral, and the others' registers with nothing behind them.
        self.hr_test = MemtestRegisters(addr_width=HYPERRAM_SIGNATURE.addr_width)
        self.peripherals = {"hr_test": self.hr_test} | {
            name: RdlPeripheral(RDL_PATH, top=p.type)
            for name, p in self.system.missing.items() if name != "hr_test"}
        for name, p in self.peripherals.items():
            self.system.add(name, p)

    def elaborate(self, platform):
        m = Module()
        m.domains.usb = ClockDomain()
        m.submodules.cdc = self.cdc
        m.submodules.system = self.system
        for name, p in self.peripherals.items():
            m.submodules[name] = p
        wiring.connect(m, self.cdc.sub_bus, self.system.bus)
        return m


async def access(ctx, bus, addr, *, write=None, max_cycles=1000, sel=0xF):
    ctx.set(bus.adr, addr >> 2)
    ctx.set(bus.sel, sel)
    ctx.set(bus.we, write is not None)
    ctx.set(bus.dat_w, write or 0)
    ctx.set(bus.cyc, 1)
    ctx.set(bus.stb, 1)
    for _ in range(max_cycles):
        _, _, ack, dat_r = await ctx.tick("usb").sample(bus.ack, bus.dat_r)
        if ack:
            break
    else:
        raise AssertionError(f"no ack for {addr:#x}")
    ctx.set(bus.cyc, 0)
    ctx.set(bus.stb, 0)
    await ctx.tick("usb")
    return dat_r


class SystemBusTest(unittest.TestCase):
    def run_sim(self, testbench, pulses=None, hyperram=None, extra=None, background_extra=False):
        dut = self.dut = Harness()
        sim = Simulator(dut)
        sim.add_clock(1 / 60e6, domain="sync")
        sim.add_clock(1 / 12e6, domain="usb")
        if hyperram is not None:
            # A one-cycle-latency target on the HyperRAM port: a dict of word address -> word.
            async def target(ctx):
                hr = dut.system.hyperram
                async for _, _, cyc, stb, we, adr, dat_w, ack in ctx.tick("sync").sample(
                        hr.cyc, hr.stb, hr.we, hr.adr, hr.dat_w, hr.ack):
                    go = cyc and stb and not ack
                    if go and we:
                        hyperram[adr] = dat_w
                    ctx.set(hr.dat_r, hyperram.get(adr, 0) if go else 0)
                    ctx.set(hr.ack, go)
            sim.add_process(target)
        if pulses is not None:
            async def count(ctx):
                async for _, _, reboot, bootloader in ctx.tick("sync").sample(
                        dut.system.reboot, dut.system.bootloader):
                    pulses["reboot"] += reboot
                    pulses["bootloader"] += bootloader
            sim.add_process(count)
        if extra is not None:
            async def extra_tb(ctx):
                await extra(ctx, dut)
            if background_extra:
                sim.add_process(extra_tb)
            else:
                sim.add_testbench(extra_tb)

        async def tb(ctx):
            await testbench(ctx, dut.cdc.bus)
        sim.add_testbench(tb)
        sim.run()

    def test_id_and_rev(self):
        async def tb(ctx, bus):
            self.assertEqual(await access(ctx, bus, REG["SysId"]), BOARD_ID)
            self.assertEqual(await access(ctx, bus, REG["SysGitRev"]), 0x1234567)
        self.run_sim(tb)

    def test_scratch(self):
        async def tb(ctx, bus):
            for value in (0xDEADBEEF, 0x00000000, 0x12345678):
                await access(ctx, bus, REG["SysScratch"], write=value)
                self.assertEqual(await access(ctx, bus, REG["SysScratch"]), value)
        self.run_sim(tb)

    def test_uptime_counts(self):
        async def tb(ctx, bus):
            a = await access(ctx, bus, REG["TimerUptime"])
            b = await access(ctx, bus, REG["TimerUptime"])
            self.assertGreater(b, a)
        self.run_sim(tb)

    def test_unmapped_reads_zero_and_counts(self):
        async def tb(ctx, bus):
            wait = DiVASystem.TIMEOUT + 100
            self.assertEqual(await access(ctx, bus, 0x1000_0000, max_cycles=wait), 0)
            await access(ctx, bus, 0x2000_0000, write=1, max_cycles=wait)
            self.assertEqual(await access(ctx, bus, REG["SysBusErrors"]), 2)
            # The bus still works afterwards.
            self.assertEqual(await access(ctx, bus, REG["SysId"]), BOARD_ID)
        self.run_sim(tb)

    def test_reboot_keys(self):
        pulses = {"reboot": 0, "bootloader": 0}
        async def tb(ctx, bus):
            await access(ctx, bus, REG["SysReboot"], write=0x12)          # wrong key
            await access(ctx, bus, REG["SysReboot"], write=REBOOT_KEY)
            await access(ctx, bus, REG["SysReboot"], write=BOOTLOADER_KEY)
            await access(ctx, bus, REG["SysReboot"], write=BOOTLOADER_KEY)
        self.run_sim(tb, pulses)
        self.assertEqual(pulses, {"reboot": 1, "bootloader": 2})

    def test_usb_switch(self):
        async def tb(ctx, bus):
            usb = self.dut.peripherals["usb"].regs
            to_boson, status = usb.ctrl.f.boson.data, usb.status.f
            self.assertEqual(ctx.get(to_boson), 0)                  # the FPGA's from reset
            self.assertEqual(await access(ctx, bus, REG["UsbStatus"]), 0)
            ctx.set(status.has_switch.r_data, 1)
            await access(ctx, bus, REG["UsbCtrl"], write=1)
            self.assertEqual(ctx.get(to_boson), 1)
            ctx.set(status.boson.r_data, 1)
            self.assertEqual(await access(ctx, bus, REG["UsbStatus"]), 0b11)
        self.run_sim(tb)

    def test_every_register_is_where_the_rdl_has_it(self):
        """The read-write ones hold their reset values, then each a value of its own."""
        regs = [r for r in memory_map().registers.values()
                if r.name != "SysCpuCtrl" and all(f.readable and f.writable
                                                  for f in r.fields.values())]
        self.assertGreater(len(regs), 30)

        def value(r, of):
            return sum((of(f) & f.mask) << f.lsb for f in r.fields.values())

        def own(r):
            return value(r, lambda f: (r.address // 4 * 0x9E3779B1 & 0xFFFF_FFFF) >> f.lsb)

        async def tb(ctx, bus):
            for r in regs:
                self.assertEqual(await access(ctx, bus, r.address), value(r, lambda f: f.reset),
                                 r.name)
            for r in regs:
                await access(ctx, bus, r.address, write=own(r))
            for r in regs:
                self.assertEqual(await access(ctx, bus, r.address), own(r), r.name)
            self.assertEqual(await access(ctx, bus, REG["SysBusErrors"]), 0)
        self.run_sim(tb)

    def test_peripherals_must_match_the_rdl(self):
        system = DiVASystem()
        i2c = RdlPeripheral(RDL_PATH, top="i2c_regs")
        for name in ("spi", "nothing", "timer"):        # another's, unknown, there already
            with self.subTest(name), self.assertRaises(ValueError):
                system.add(name, i2c)
        system.add("i2c", i2c)
        self.assertNotIn("i2c", system.missing)
        with self.assertRaisesRegex(ValueError, "not added: .*ddc"):
            system.elaborate(None)
        with warnings.catch_warnings(action="ignore"):      # (never used, on purpose)
            del system, i2c
            gc.collect()

    def test_leds(self):
        dut = Harness()
        async def tb(ctx):
            await access(ctx, dut.cdc.bus, REG["SysLeds"], write=0b1101)   # manual, R + B
            self.assertEqual(ctx.get(dut.system.led), 0b101)
        sim = Simulator(dut)
        sim.add_clock(1 / 60e6, domain="sync")
        sim.add_clock(1 / 12e6, domain="usb")
        sim.add_testbench(tb)
        sim.run()


    def test_hyperram_window(self):
        mem = {}
        async def tb(ctx, bus):
            await access(ctx, bus, HYPERRAM_BASE + 0x40, write=0xDEADBEEF)
            await access(ctx, bus, HYPERRAM_BASE + (8 << 20) - 4, write=0x5A5A5A5A)
            self.assertEqual(await access(ctx, bus, HYPERRAM_BASE + 0x40), 0xDEADBEEF)
            self.assertEqual(await access(ctx, bus, REG["SysBusErrors"]), 0)
        self.run_sim(tb, hyperram=mem)
        self.assertEqual(mem, {0x10: 0xDEADBEEF, (2 << 20) - 1: 0x5A5A5A5A})


    def test_boot_ram(self):
        async def tb(ctx, bus):
            self.assertEqual(await access(ctx, bus, 0x4), 0x22222222)
            await access(ctx, bus, 0x8, write=0xAABBCCDD, sel=0b0010)
            self.assertEqual(await access(ctx, bus, 0x8), 0x3333CC33)
            await access(ctx, bus, 0x1FFC, write=0x12345678)
            self.assertEqual(await access(ctx, bus, 0x1FFC), 0x12345678)
        self.run_sim(tb)

    def test_timer_irq(self):
        irq = []
        async def tb(ctx, bus):
            now = await access(ctx, bus, REG["TimerUptime"])
            await access(ctx, bus, REG["TimerCmp"], write=now + 2000)
            await access(ctx, bus, REG["TimerCtrl"], write=1)
            irq.append(ctx.get(self.dut.system.timer_irq))
            for _ in range(500):
                await ctx.tick("usb")
            irq.append(ctx.get(self.dut.system.timer_irq))
            await access(ctx, bus, REG["TimerCtrl"], write=0)
            await ctx.tick("usb").repeat(2)
            irq.append(ctx.get(self.dut.system.timer_irq))
        self.run_sim(tb)
        self.assertEqual(irq, [0, 1, 0])

    def test_cpu_shares_the_bus(self):
        got = []
        async def cpu(ctx, dut):
            # The instruction bus reads the boot RAM, a burst-like run holding CYC.
            ibus = dut.system.ibus
            ctx.set(ibus.cyc, 1)
            ctx.set(ibus.stb, 1)
            ctx.set(ibus.sel, 0xF)
            for n in range(4):
                ctx.set(ibus.adr, n)
                for _ in range(100):
                    _, _, ack, dat = await ctx.tick("sync").sample(ibus.ack, ibus.dat_r)
                    if ack:
                        got.append(dat)
                        break
            ctx.set(ibus.cyc, 0)
            ctx.set(ibus.stb, 0)
        async def tb(ctx, bus):
            for _ in range(3):
                self.assertEqual(await access(ctx, bus, REG["SysId"]), BOARD_ID)
        self.run_sim(tb, extra=cpu)
        self.assertEqual(got, BOOT_IMAGE)


    def test_hyperram_test_registers(self):
        seen = []
        async def engine(ctx, dut):
            # Stands in for the engine: busy for a while after each start.
            t = dut.hr_test.ctrl
            while True:
                _, _, start, write, read, base, length, seed = await ctx.tick("sync").sample(
                    t.start, t.write, t.read, t.base, t.length, t.seed)
                if start:
                    seen.append((write, read, base, length, seed))
                    ctx.set(t.busy, 1)
                    await ctx.tick("sync").repeat(100)
                    ctx.set(t.errors, 3)
                    ctx.set(t.first_error, 0x1234)
                    ctx.set(t.busy, 0)
        async def tb(ctx, bus):
            await access(ctx, bus, REG["HrTestBase"], write=0x100)
            await access(ctx, bus, REG["HrTestLength"], write=0x2000)
            await access(ctx, bus, REG["HrTestSeed"], write=0xC0FFEE)
            await access(ctx, bus, REG["HrTestCtrl"], write=0b101)   # start, read only
            self.assertEqual(await access(ctx, bus, REG["HrTestStatus"]), 1)
            for _ in range(20):
                await ctx.tick("usb")
            self.assertEqual(await access(ctx, bus, REG["HrTestStatus"]), 0)
            self.assertEqual(await access(ctx, bus, REG["HrTestErrors"]), 3)
            self.assertEqual(await access(ctx, bus, REG["HrTestFirst"]), 0x1234)
        self.run_sim(tb, extra=engine, background_extra=True)
        self.assertEqual(seen, [(0, 1, 0x100, 0x2000, 0xC0FFEE)])


if __name__ == "__main__":
    unittest.main()
