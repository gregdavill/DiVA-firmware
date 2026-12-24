import unittest

from amaranth.sim import Simulator

from diva.blocks.usb.switch import USBSwitch

ATTACH, DETACH, LINGER = 50, 10, 5


class USBSwitchTest(unittest.TestCase):
    def run_sim(self, testbench):
        dut = USBSwitch(freq=100, attach_delay=ATTACH / 100, detach_delay=DETACH / 100,
                        linger_delay=LINGER / 100)
        sim = Simulator(dut)
        sim.add_clock(1e-6, domain="usb")

        async def never_both(ctx):
            async for _, _, sel, connect in ctx.tick("usb").sample(dut.sel, dut.connect):
                assert sel or not connect, "attached with the connector on the camera"
        sim.add_process(never_both)

        async def tb(ctx):
            async def until(signal, value):
                """Cycles until `signal` is `value`."""
                for n in range(200):
                    if ctx.get(signal) == value:
                        return n
                    await ctx.tick("usb")
                self.fail("never happened")
            await testbench(ctx, dut, until)
        sim.add_testbench(tb)
        sim.run()

    def test_there_and_back(self):
        async def tb(ctx, dut, until):
            self.assertEqual(ctx.get(dut.sel), 1)           # the FPGA's from the start
            self.assertGreaterEqual(await until(dut.connect, 1), ATTACH)
            ctx.set(dut.to_boson, 1)
            self.assertGreaterEqual(await until(dut.connect, 0), LINGER)    # the host answered
            self.assertGreaterEqual(await until(dut.sel, 0), DETACH)
            await ctx.tick("usb").repeat(3 * ATTACH)
            self.assertEqual((ctx.get(dut.sel), ctx.get(dut.connect)), (0, 0))
            ctx.set(dut.to_boson, 0)
            self.assertLessEqual(await until(dut.sel, 1), 1)
            self.assertGreaterEqual(await until(dut.connect, 1), ATTACH)
        self.run_sim(tb)

    def test_changed_mind(self):
        async def tb(ctx, dut, until):
            await until(dut.connect, 1)
            ctx.set(dut.to_boson, 1)
            await ctx.tick("usb").repeat(LINGER // 2)
            ctx.set(dut.to_boson, 0)            # before it has left the bus: it stays
            await ctx.tick("usb").repeat(ATTACH)
            self.assertEqual((ctx.get(dut.sel), ctx.get(dut.connect)), (1, 1))
            ctx.set(dut.to_boson, 1)
            await ctx.tick("usb").repeat(LINGER + DETACH // 2)
            ctx.set(dut.to_boson, 0)
            await ctx.tick("usb").repeat(2)
            self.assertGreaterEqual(await until(dut.connect, 1), ATTACH - 2)
            self.assertEqual(ctx.get(dut.sel), 1)
        self.run_sim(tb)


if __name__ == "__main__":
    unittest.main()
