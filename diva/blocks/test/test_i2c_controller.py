"""The I2C controller on the wires, against an EEPROM (one address byte) that checks the timing."""

import pytest
from amaranth.sim import Simulator

from diva.blocks.i2c_controller import I2CController

DIV = 10                    # cycles in a quarter
ADDRESS = 0x50


class Eeprom:
    """`pull`: SDA held low. `stretch`: cycles it holds SCL low for after each falling edge."""

    def __init__(self, stretch=0):
        self.memory = bytearray(n * 7 & 0xFF for n in range(256))
        self.stretch = stretch
        self.state, self.bits, self.n, self.reg, self.reading = "idle", 0, 0, 0, False
        self.pull, self.starts, self.stops, self.clocks = 0, 0, 0, 0
        self.t = self.sda_oe = 0
        self.edges = {"scl": -1000, "sda": -1000}       # when each last changed

    async def run(self, ctx, dut):
        scl = sda = 1
        low = 0                                         # until when SCL is held
        async for _, _, scl_oe, sda_oe in ctx.tick().sample(dut.scl_oe, dut.sda_oe):
            self.t += 1
            was = scl, sda
            if scl_oe and was[0]:
                low = self.t + self.stretch
            scl = int(not scl_oe and self.t >= low)
            sda = int(not sda_oe and not self.pull)
            self.edge(was, (scl, sda), sda_oe)
            self.sda_oe = sda_oe
            ctx.set(dut.scl_i, scl)
            ctx.set(dut.sda_i, int(not sda_oe and not self.pull))

    def edge(self, was, now, sda_oe):
        t, e = self.t, self.edges
        if was[1] != now[1]:
            if now[0] and was[0] and sda_oe != self.sda_oe:     # START or STOP: half a period around it
                assert t - e["scl"] >= 2 * DIV - 1, "set-up of a START or STOP"
                assert t - e["sda"] >= 2 * DIV - 1, "bus free, or hold"
                if now[1]:
                    self.stops += 1
                    self.state = "idle"
                else:
                    self.starts += 1
                    self.state = "address"
                self.bits = self.n = 0
            e["sda"] = t
        if now[0] and not was[0]:                       # rising: a bit
            assert t - e["scl"] >= 2 * DIV - 1, "low time"
            assert t - e["sda"] >= DIV - 4, "set-up"
            e["scl"] = t
            self.clocks += 1
            if self.n < 8:
                self.bits = self.bits << 1 | now[1]
            elif self.state == "send":
                if now[1]:
                    self.state = "idle"                 # not acknowledged: the end
                self.reg = self.reg + 1 & 255
            self.n += 1
        elif was[0] and not now[0]:                     # falling: what to drive next
            assert t - e["scl"] >= 2 * DIV - 4, "high time"
            assert t - e["sda"] >= DIV - 2 or self.n == 0, "hold"
            e["scl"] = t
            self.pull = 0
            if self.n == 8 and self.state in ("address", "reg", "write"):
                if self.state == "address" and self.bits >> 1 != ADDRESS:
                    self.state = "idle"
                else:
                    self.pull = 1
            elif self.n == 9:
                if self.state == "address":
                    self.state = "send" if self.bits & 1 else "reg"
                elif self.state == "reg":
                    self.reg, self.state = self.bits, "write"
                elif self.state == "write":
                    self.memory[self.reg] = self.bits
                    self.reg = self.reg + 1 & 255
                self.n = self.bits = 0
            if self.state == "send" and self.n < 8:
                self.pull = ~self.memory[self.reg] >> 7 - self.n & 1


def run(body, target=None):
    target = target or Eeprom()
    dut = I2CController()
    sim = Simulator(dut)
    sim.add_clock(1e-6)

    async def process(ctx):
        await target.run(ctx, dut)
    sim.add_process(process)

    async def tb(ctx):
        ctx.set(dut.divider, DIV)

        async def do(data=None, **flags):
            """A transfer; returns (data, acked)."""
            ctx.set(dut.transfer.payload, dict({"data": 0, "ack": 0, "start": 0, "stop": 0, "clear": 0},
                                               byte=data is not None, **flags) | {"data": data or 0})
            ctx.set(dut.transfer.valid, 1)
            await ctx.tick()
            ctx.set(dut.transfer.valid, 0)
            for n in range(dut.TIMEOUT + 10000):
                await ctx.tick()
                if ctx.get(dut.transfer.ready):
                    return ctx.get(dut.data), ctx.get(dut.acked)
            raise AssertionError("it does not end")
        await body(do, ctx, dut)
    sim.add_testbench(tb)
    sim.run()
    return target


@pytest.mark.parametrize("stretch", [0, 95])
def test_read_and_write(stretch):
    async def body(do, ctx, dut):
        assert await do(ADDRESS << 1, start=1) == (ADDRESS << 1, 1)
        assert await do(0x20) == (0x20, 1)
        assert ctx.get(dut.scl_oe)                          # held for the next
        for _ in range(100):
            await ctx.tick()
        assert await do(ADDRESS << 1 | 1, start=1) == (ADDRESS << 1 | 1, 1)
        got = [await do(0xFF, ack=1) for _ in range(3)] + [await do(0xFF, stop=1)]
        assert got == [((0x20 + n) * 7 & 0xFF, int(n < 3)) for n in range(4)]
        assert not ctx.get(dut.scl_oe) and not ctx.get(dut.sda_oe)

        for n, b in enumerate((ADDRESS << 1, 0x40, 0xA5, 0x5A)):
            assert (await do(b, start=n == 0, stop=n == 3))[1] == 1
        assert not ctx.get(dut.timeout)
    target = run(body, Eeprom(stretch))
    assert bytes(target.memory[0x40:0x42]) == b"\xa5\x5a"
    # (SCL rises for each bit, and for a repeated START and each STOP)
    assert (target.starts, target.stops, target.clocks) == (3, 2, 9 * 11 + 1 + 2)


def test_nobody_there():
    async def body(do, ctx, dut):
        assert (await do(0x51 << 1, start=1, stop=1))[1] == 0
        await do(start=1, stop=1)                           # with no byte
        assert (await do(ADDRESS << 1, start=1))[1] == 1
        await do(stop=1)                                    # only that
        assert ctx.get(dut.scl) and ctx.get(dut.sda)
    target = run(body)
    assert (target.starts, target.stops) == (3, 3)


@pytest.mark.parametrize("value", [0x00, 0x01, 0x80, 0x5A])
def test_clear_a_target_left_sending(value):
    """Left at any bit of a byte that it was sending, where it may hold SDA low."""
    async def body(do, ctx, dut):
        for at in range(8):
            target.memory[9] = value
            target.state, target.reg, target.n = "send", 9, at + 1      # (SCL is up)
            target.pull = ~value >> 7 - at & 1
            await ctx.tick().repeat(5 * DIV)
            assert ctx.get(dut.sda) == value >> 7 - at & 1 and target.state == "send"
            await do(clear=1)
            await ctx.tick().repeat(5)
            assert ctx.get(dut.scl) and ctx.get(dut.sda)
            assert target.state == "idle"
            assert (await do(ADDRESS << 1, start=1, stop=1))[1] == 1
    target = Eeprom()
    run(body, target)


def test_clear_a_target_left_in_a_write():
    """Left while it acknowledges a byte: nothing more is written."""
    async def body(do, ctx, dut):
        target.state, target.reg, target.n, target.bits, target.pull = "write", 9, 9, 0x77, 1
        await ctx.tick().repeat(5 * DIV)
        await do(clear=1)
        assert target.state == "idle" and ctx.get(dut.sda)
    target = Eeprom()
    before = bytes(target.memory)
    run(body, target)
    after = bytes(target.memory)
    assert after[9] == 0x77 and after[:9] + after[10:] == before[:9] + before[10:]


def test_clear_a_short():
    async def body(do, ctx, dut):
        target.edge = lambda was, now, sda_oe: clocks.append(now[0] > was[0])
        target.pull = 1
        await ctx.tick().repeat(5)
        await do(clear=1)
        assert not ctx.get(dut.sda) and not ctx.get(dut.scl_oe) and not ctx.get(dut.sda_oe)
    clocks, target = [], Eeprom()
    run(body, target)
    assert sum(clocks) == 9


def test_clock_held_low(monkeypatch):
    monkeypatch.setattr(I2CController, "TIMEOUT", 1 << 10)

    async def body(do, ctx, dut):
        await do(ADDRESS << 1, start=1)
        target.stretch = 1 << 30
        await do(0)
        assert ctx.get(dut.timeout) and not ctx.get(dut.scl_oe) and not ctx.get(dut.sda_oe)
    target = Eeprom()
    run(body, target)
