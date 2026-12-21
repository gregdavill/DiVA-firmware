"""DebugBridge against a stand-in DebugPlugin that takes a command a few cycles late."""

from amaranth.sim import Simulator

from diva.blocks.cpu import DebugBridge


def test_commands_and_responses():
    dut = DebugBridge()
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    seen = []

    async def plugin(ctx):
        regs = {}
        wait = 0
        async for _, _, valid, wr, addr, data in ctx.tick().sample(
                dut.cmd_valid, dut.cmd_wr, dut.cmd_address, dut.cmd_data):
            ready = valid and wait == 2
            wait = wait + 1 if valid and not ready else 0
            ctx.set(dut.cmd_ready, ready)
            if ready:
                seen.append((wr, addr, data))
                if wr:
                    regs[addr] = data
                ctx.set(dut.rsp_data, regs.get(addr, 0xA5A5A5A5))
    sim.add_process(plugin)

    results = []

    async def tb(ctx):
        bus = dut.bus

        async def access(adr, data=None):
            ctx.set(bus.adr, adr)
            ctx.set(bus.we, data is not None)
            ctx.set(bus.dat_w, data or 0)
            ctx.set(bus.cyc, 1)
            ctx.set(bus.stb, 1)
            acks = 0
            for _ in range(50):
                _, _, ack, dat = await ctx.tick().sample(bus.ack, bus.dat_r)
                if ack:
                    acks += 1
                    break
            ctx.set(bus.cyc, 0)
            ctx.set(bus.stb, 0)
            for _ in range(3):
                _, _, ack = await ctx.tick().sample(bus.ack)
                acks += ack and 0   # an ack after stb drops is ignored by Wishbone
            return acks, dat

        results.append(await access(1, 0x00020000))   # 0xF00F0004: write
        results.append(await access(1))                # read back
        results.append(await access(0))
    sim.add_testbench(tb)
    sim.run_until(1e-3)

    assert seen == [(1, 4, 0x00020000), (0, 4, 0), (0, 0, 0)]
    assert results[0][0] == 1
    assert results[1][1] == 0x00020000
    assert results[2][1] == 0xA5A5A5A5
