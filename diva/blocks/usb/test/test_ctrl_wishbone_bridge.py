"""VendorWishboneBridge against a slow bus: IN tokens that come while the bus access is in
flight are NAKed (not left unanswered), and a new SETUP abandons the transfer under way."""

import unittest

from amaranth import *
from amaranth.sim import Simulator
from usb_protocol.types import USBRequestType

from diva.blocks.reentry import RebootTimer
from diva.blocks.usb.ctrl_wishbone_bridge import VendorWishboneBridge

LATENCY = 40        # cycles the bus takes to ack


def bench(dut, log):
    i, wb = dut.interface, dut.wb

    async def target(ctx):
        """A Wishbone target that acks LATENCY cycles after the cycle starts; logs accesses."""
        mem = {}
        while True:
            await ctx.tick("usb").until(wb.cyc & wb.stb)
            for _ in range(LATENCY):
                await ctx.tick("usb")
            adr, we, dat = ctx.get(wb.adr), ctx.get(wb.we), ctx.get(wb.dat_w)
            if we:
                mem[adr] = dat
            log.append(("w" if we else "r", adr, dat if we else None))
            ctx.set(wb.dat_r, mem.get(adr, 0xA5A50000 | adr))
            ctx.set(wb.ack, 1)
            await ctx.tick("usb")
            ctx.set(wb.ack, 0)

    return target


class Host:
    """The control endpoint's side of the handler interface, a cycle at a time."""

    def __init__(self, ctx, i):
        self.ctx, self.i = ctx, i

    async def tick(self, n=1):
        for _ in range(n):
            await self.ctx.tick("usb")

    async def setup(self, addr, read):
        c, s = self.ctx, self.i.setup
        c.set(s.type, USBRequestType.VENDOR)
        c.set(s.is_in_request, read)
        c.set(s.value, addr & 0xFFFF)
        c.set(s.index, addr >> 16)
        c.set(s.length, 4)
        c.set(s.received, 1)
        await self.tick()
        c.set(s.received, 0)

    async def token(self, strobe):
        """Pulse `data_requested`/`status_requested`; return the handler's answer that cycle."""
        c, i = self.ctx, self.i
        c.set(strobe, 1)
        nak = c.get(i.handshakes_out.nak)
        ack = c.get(i.handshakes_out.ack)
        tx = c.get(i.tx.valid)
        await self.tick()
        c.set(strobe, 0)
        return "nak" if nak else "ack" if ack else "data" if tx else None

    async def read_data(self):
        """Take the data stage's bytes (the handler streams them after `data_requested`)."""
        c, i = self.ctx, self.i
        c.set(i.tx.ready, 1)
        out = []
        for _ in range(20):
            if c.get(i.tx.valid):
                out.append(c.get(i.tx.p.data))
                if c.get(i.tx.p.last):
                    await self.tick()
                    break
            await self.tick()
        c.set(i.tx.ready, 0)
        return int.from_bytes(bytes(out), "little")

    async def write_data(self, value):
        c, i = self.ctx, self.i
        for b in value.to_bytes(4, "little"):
            c.set(i.rx.valid, 1)
            c.set(i.rx.payload, b)
            await self.tick()
        c.set(i.rx.valid, 0)
        c.set(i.rx_ready_for_response, 1)
        ack = c.get(i.handshakes_out.ack)
        await self.tick()
        c.set(i.rx_ready_for_response, 0)
        return ack


class BridgeTestCase(unittest.TestCase):
    def run_bench(self, script):
        dut = VendorWishboneBridge(addr_width=30)
        log = []
        sim = Simulator(dut)
        sim.add_clock(1 / 12e6, domain="usb")
        sim.add_testbench(bench(dut, log), background=True)
        result = {}

        async def host(ctx):
            await script(Host(ctx, dut.interface), ctx, result)
        sim.add_testbench(host)
        sim.run_until(1e-3)
        return log, result

    def test_read_naks_early_tokens(self):
        async def script(h, ctx, res):
            await h.setup(0xF000_0010, read=True)
            await h.tick(3)
            res["early"] = [await h.token(h.i.data_requested)]
            await h.tick(10)
            res["early"].append(await h.token(h.i.data_requested))
            await h.tick(LATENCY)
            ctx.set(h.i.data_requested, 1)
            await h.tick()
            ctx.set(h.i.data_requested, 0)
            res["value"] = await h.read_data()
            res["status"] = await h.token(h.i.status_requested)
        log, res = self.run_bench(script)
        self.assertEqual(res["early"], ["nak", "nak"])
        self.assertEqual(res["value"], 0xA5A50000 | (0xF000_0010 >> 2))
        self.assertEqual(res["status"], "ack")
        self.assertEqual(log, [("r", 0xF000_0010 >> 2, None)])

    def test_write_naks_early_status(self):
        async def script(h, ctx, res):
            await h.setup(0xF000_0020, read=False)
            await h.tick(2)
            res["data_ack"] = await h.write_data(0x1234_5678)
            await h.tick(2)
            res["early"] = await h.token(h.i.status_requested)
            await h.tick(LATENCY)
            res["status"] = await h.token(h.i.status_requested)
        log, res = self.run_bench(script)
        self.assertEqual(res["data_ack"], 1)
        self.assertEqual(res["early"], "nak")
        self.assertEqual(res["status"], "data")           # the ZLP
        self.assertEqual(log, [("w", 0xF000_0020 >> 2, 0x1234_5678)])

    def test_setup_abandons_transfer(self):
        async def script(h, ctx, res):
            # A read the host gives up on before its data stage, then a SETUP mid-bus-cycle of
            # a second read: both are left; the write after them runs as normal.
            await h.setup(0xF000_0030, read=True)
            await h.tick(LATENCY + 10)
            await h.setup(0xF000_0034, read=True)
            await h.tick(5)
            await h.setup(0xF000_0038, read=False)
            await h.tick(LATENCY + 10)
            res["data_ack"] = await h.write_data(0xCAFE)
            await h.tick(LATENCY + 5)
            res["status"] = await h.token(h.i.status_requested)
            # And the next read is answered with its own data.
            await h.setup(0xF000_0038, read=True)
            await h.tick(LATENCY + 5)
            ctx.set(h.i.data_requested, 1)
            await h.tick()
            ctx.set(h.i.data_requested, 0)
            res["value"] = await h.read_data()
        log, res = self.run_bench(script)
        self.assertEqual(res["data_ack"], 1)
        self.assertEqual(res["status"], "data")
        self.assertEqual(res["value"], 0xCAFE)
        self.assertIn(("w", 0xF000_0038 >> 2, 0xCAFE), log)

    def test_reboot_is_answered_before_leaving_the_bus(self):
        """The write that asks for a reboot gets its status stage with the board still attached."""
        linger, detach = 240, 100
        m = Module()
        m.submodules.bridge = dut = VendorWishboneBridge(addr_width=30)
        m.submodules.timer = timer = DomainRenamer("usb")(RebootTimer(linger=linger, detach=detach))
        with m.If(dut.wb.cyc & dut.wb.stb):         # acked, and the reboot asked for, at once
            m.d.comb += dut.wb.ack.eq(1)
            m.d.usb += timer.leave.eq(1)
        res = {}

        async def host(ctx):
            h = Host(ctx, dut.interface)
            await h.setup(0xF000_0018, read=False)
            await h.tick(2)
            await h.write_data(0xB0)
            await h.tick(100)                       # a host slow to ask
            res["leaving"] = ctx.get(timer.leave)
            res["status"] = await h.token(h.i.status_requested)
            res["off_at_status"] = ctx.get(timer.off_bus)
            off = fire = None
            for n in range(linger + detach + 10):
                if off is None and ctx.get(timer.off_bus):
                    off = n
                if ctx.get(timer.fire):
                    assert fire is None
                    fire = n
                await h.tick()
            res["gap"] = fire - off
        sim = Simulator(m)
        sim.add_clock(1 / 12e6, domain="usb")
        sim.add_testbench(host)
        sim.run()
        self.assertEqual((res["leaving"], res["status"], res["off_at_status"]), (1, "data", 0))
        self.assertAlmostEqual(res["gap"], detach, delta=2)


if __name__ == "__main__":
    unittest.main()
