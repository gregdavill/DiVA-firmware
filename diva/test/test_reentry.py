import unittest

from amaranth.sim import Simulator

from diva.blocks.reentry import BootloaderReentry


def run(request):
    dut = BootloaderReentry(half_cycles=4)
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    trace = {"bits": [], "cs_cycles": 0, "program": False}

    async def tb(ctx):
        await ctx.tick().repeat(3)
        ctx.set(getattr(dut, request), 1)
        await ctx.tick()
        ctx.set(getattr(dut, request), 0)
        last_clk = 0
        for _ in range(200):
            _, _, cs, clk, mosi, program = await ctx.tick().sample(
                dut.cs, dut.clk, dut.mosi, dut.program)
            if cs and clk and not last_clk:
                trace["bits"].append(mosi)
            trace["cs_cycles"] += cs
            last_clk = clk
            if program:
                trace["program"] = True
                assert not cs, "CS# low while PROGRAMN is pulled"

    sim.add_testbench(tb)
    sim.run()
    return trace


class ReentryTest(unittest.TestCase):
    def test_bootloader_sends_wren_then_programs(self):
        t = run("bootloader")
        self.assertEqual(t["bits"], [0, 0, 0, 0, 0, 1, 1, 0])     # 0x06, MSB first
        self.assertTrue(t["program"])

    def test_reboot_programs_without_touching_flash(self):
        t = run("reboot")
        self.assertEqual(t["cs_cycles"], 0)
        self.assertTrue(t["program"])


if __name__ == "__main__":
    unittest.main()
