"""The steps of a restart: off the USB, the flash taken, PROGRAMN."""

import pytest
from amaranth.sim import Simulator

from diva.blocks.reboot import Reboot

LINGER, DETACH, TAKING = 100, 200, 30


@pytest.mark.parametrize("requests, wren", [
    (["reboot"], 0), (["bootloader"], 1), (["reboot", "bootloader"], 1)])
def test_steps(requests, wren):
    dut = Reboot(linger=LINGER, detach=DETACH)
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    seen = {name: [] for name in ("off_bus", "flash_take", "program")}

    async def tb(ctx):
        await ctx.tick().repeat(500)                # nothing until it is asked for
        for name in seen:
            assert not ctx.get(getattr(dut, name))
        for request in requests:
            ctx.set(getattr(dut, request), 1)
            await ctx.tick()
            ctx.set(getattr(dut, request), 0)
        for _ in range(LINGER + DETACH + TAKING + 50):
            for name, values in seen.items():
                values.append(ctx.get(getattr(dut, name)))
            ctx.set(dut.flash_taken, sum(seen["flash_take"]) >= TAKING)
            if seen["flash_take"][-1]:
                assert ctx.get(dut.flash_wren) == wren
            await ctx.tick()
    sim.add_testbench(tb)
    sim.run()
    for values in seen.values():
        assert values == sorted(values)             # up once, and for good
    off, take, program = (values.index(1) for values in seen.values())
    assert abs(off - LINGER) < 4 and abs(take - LINGER - DETACH) < 4
    assert TAKING <= program - take < TAKING + 4
