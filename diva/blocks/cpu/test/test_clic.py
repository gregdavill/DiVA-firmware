"""The CLIC's registers and its choice of an interrupt, from the hart's side."""

from amaranth import *
from amaranth.sim import Simulator

from diva.blocks.cpu.clic import Clic
from diva.blocks.video.boson import BAUD, RX_IRQ_LEVEL, BosonControl
from diva.soc.memory_map import memory_map

CTL_ATTR, IP_IE = 0x1000, 0x1400
LEVEL, EDGE, FALLING, LOW = 0xC0, 0xC2, 0xC6, 0xC4


class Hart:
    def __init__(self, ctx, clic):
        self.ctx, self.clic, self.hart = ctx, clic, clic.hart

    async def write(self, select, reg, value):
        self.ctx.set(self.hart.select, select)
        self.ctx.set(self.hart.write_data, value)
        self.ctx.set(self.hart.write, 1 << reg)
        await self.ctx.tick()
        self.ctx.set(self.hart.write, 0)

    def read(self, select, reg):
        self.ctx.set(self.hart.select, select)
        return self.ctx.get(self.hart.read_data[reg])

    async def setup(self, n, attr, priority):
        for reg, value in ((0, priority << 5), (1, attr)):
            old = self.read(CTL_ATTR + n // 4, reg) & ~(0xFF << 8 * (n % 4))
            await self.write(CTL_ATTR + n // 4, reg, old | value << 8 * (n % 4))
        await self.write(IP_IE, 0, self.read(IP_IE, 0) & ~(1 << n))
        await self.write(IP_IE, 1, self.read(IP_IE, 1) | 1 << n)

    def top(self):
        return self.ctx.get(self.hart.id) if self.ctx.get(self.hart.valid) else None

    async def claim(self):
        self.ctx.set(self.hart.claim, 1)
        await self.ctx.tick()
        self.ctx.set(self.hart.claim, 0)

    async def pulse(self, *names):
        for name in names:
            self.ctx.set(getattr(self.clic.irq, name), 1)
        await self.ctx.tick()
        for name in names:
            self.ctx.set(getattr(self.clic.irq, name), 0)
        await self.ctx.tick()


def run(dut, clic, body):
    async def tb(ctx):
        await body(ctx, Hart(ctx, clic))
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    sim.add_testbench(tb)
    sim.run()


def run_clic(body):
    clic = Clic({"a": 3, "b": 7, "c": 16, "d": 19})
    run(clic, clic, body)


def test_numbers():
    assert memory_map().interrupts == {
        "software": 3, "timer": 7, "frame": 16, "blit": 17, "hist": 18, "boson": 19}


def test_registers():
    async def body(ctx, hart):
        # An interrupt that is not there reads 0; `clicintctl`'s unimplemented bits read 1, and
        # `clicintattr` is machine mode, whatever is written.
        assert hart.read(CTL_ATTR + 4, 0) == 0x1F00_001F
        assert hart.read(CTL_ATTR + 4, 1) == 0xC000_00C0
        await hart.write(CTL_ATTR + 4, 0, 0xA0FF_FF40)
        await hart.write(CTL_ATTR + 4, 1, 0x06FF_FF3B)
        assert hart.read(CTL_ATTR + 4, 0) == 0xBF00_005F
        assert hart.read(CTL_ATTR + 4, 1) == 0xC600_00C2
        await hart.write(IP_IE, 1, 0xFFFF_FFFF)
        assert hart.read(IP_IE, 1) == 1 << 3 | 1 << 7 | 1 << 16 | 1 << 19
        for select in (0x0000, 0x1005, 0x1401, 0x1480, 0x14A0):
            assert hart.read(select, 0) == hart.read(select, 1) == 0
    run_clic(body)


def test_triggers():
    async def body(ctx, hart):
        def pending(n):
            return hart.read(IP_IE, 0) >> n & 1
        # A level: it is the input, and neither software nor a claim changes it.
        await hart.setup(3, LEVEL, 0)
        ctx.set(hart.clic.irq.a, 1)
        assert hart.top() == 3
        await hart.write(IP_IE, 0, 0)
        await hart.claim()
        assert hart.top() == 3
        ctx.set(hart.clic.irq.a, 0)
        await hart.write(IP_IE, 0, 1 << 3)
        assert hart.top() is None and not pending(3)
        await hart.setup(3, LOW, 0)
        assert hart.top() == 3
        ctx.set(hart.clic.irq.a, 1)
        assert hart.top() is None
        # An edge: kept until claimed; once each.
        await hart.setup(16, EDGE, 0)
        assert hart.top() is None
        ctx.set(hart.clic.irq.c, 1)
        await ctx.tick().repeat(3)
        assert hart.top() == 16
        await hart.claim()
        assert hart.top() is None
        ctx.set(hart.clic.irq.c, 0)
        await ctx.tick().repeat(3)
        assert hart.top() is None
        await hart.setup(19, FALLING, 0)
        ctx.set(hart.clic.irq.d, 1)
        await ctx.tick().repeat(3)
        assert hart.top() is None
        ctx.set(hart.clic.irq.d, 0)
        await ctx.tick().repeat(2)
        assert hart.top() == 19
        # Software can clear and set it, and it is pending whether or not it is enabled.
        await hart.write(IP_IE, 0, 0)
        assert hart.top() is None
        await hart.write(IP_IE, 1, 0)
        await hart.write(IP_IE, 0, 1 << 16)
        assert hart.top() is None and pending(16) and not pending(19)
        await hart.write(IP_IE, 1, 1 << 16)
        assert hart.top() == 16
        # An edge as it is claimed, or written, is not lost.
        ctx.set(hart.clic.irq.c, 1)
        await hart.claim()
        assert hart.top() == 16
        ctx.set(hart.clic.irq.c, 0)
        await ctx.tick()
        ctx.set(hart.clic.irq.c, 1)
        await hart.write(IP_IE, 0, 0)
        assert hart.top() == 16
    run_clic(body)


def test_ranking():
    async def body(ctx, hart):
        for n, priority in ((3, 5), (7, 2), (16, 5), (19, 1)):
            await hart.setup(n, EDGE, priority)
        assert ctx.get(hart.hart.level) == 255
        await hart.pulse("a", "b", "c", "d")
        order = []
        while (n := hart.top()) is not None:
            order.append(n)
            await hart.claim()
        assert order == [16, 3, 7, 19]      # by priority, then the highest numbered
    run_clic(body)


class CameraUart(Elaboratable):
    BIT = 4     # cycles

    def __init__(self):
        self.boson = BosonControl(sync_hz=BAUD * self.BIT)
        self.clic = Clic(memory_map().interrupts)

    def elaborate(self, platform):
        m = Module()
        m.submodules.boson = self.boson
        m.submodules.clic = self.clic
        m.d.comb += self.clic.irq.boson.eq(self.boson.rx_event)
        return m


def test_camera_uart():
    """From the bytes on the camera's line to an interrupt, until they are read."""
    dut = CameraUart()
    RX, N = 0x8, memory_map().interrupts["boson"]

    async def body(ctx, hart):
        bus = dut.boson.csr

        async def send(data):
            for byte in data:
                for bit in (0, *(byte >> n & 1 for n in range(8)), 1):
                    ctx.set(dut.boson.uart_rx, bit)
                    await ctx.tick().repeat(dut.BIT)
            await ctx.tick().repeat(4 * dut.BIT)

        async def receive():
            value = 0
            ctx.set(bus.r_stb, 1)
            for n in range(4):
                ctx.set(bus.addr, RX + n)
                await ctx.tick()
                value |= ctx.get(bus.r_data) << 8 * n
            ctx.set(bus.r_stb, 0)
            await ctx.tick()
            return value

        ctx.set(dut.boson.uart_rx, 1)
        await hart.setup(N, LEVEL, 7)
        await send(range(RX_IRQ_LEVEL - 1))
        assert hart.top() is None
        await send([RX_IRQ_LEVEL - 1])
        assert hart.top() == N
        await hart.claim()
        assert hart.top() == N
        got = []
        while (v := await receive()) & 0x100:
            got.append(v & 0xFF)
        assert got == list(range(RX_IRQ_LEVEL))
        assert hart.top() is None
    run(dut, dut.clic, body)
