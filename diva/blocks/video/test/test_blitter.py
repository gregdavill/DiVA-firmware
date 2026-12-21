import random

from amaranth.sim import Simulator

from diva.blocks.video.blitter import Blitter, FILL, EXPAND4, COPY8


MEM_BYTES = 1 << 16


def desc(nxt, op, dst, w, h, dst_stride, value, src=0, src_stride=0, opaque=0, last=0):
    return [nxt, op | opaque << 4 | last << 31, dst, src, w | h << 16,
            dst_stride | src_stride << 16, value, 0]


def model(mem, descs):
    """`descs`: (fields) in chain order; `mem` a bytearray, changed in place."""
    for d in descs:
        nxt, ctrl, dst, src, size, strides, value, _ = d
        op, opaque = ctrl & 3, (ctrl >> 4) & 1
        w, h = size & 0xFFFF, size >> 16
        ds, ss = strides & 0xFFFF, strides >> 16
        if op == 3 or (op != FILL and w > Blitter.MAX_SRC_WIDTH):
            continue
        for y in range(h):
            for x in range(w):
                if op == FILL:
                    mem[dst + y * ds + x] = value & 0xFF
                    continue
                if op == EXPAND4:
                    b = mem[src + y * ss + x // 2]
                    n = (b >> (4 * (x & 1))) & 0xF
                else:
                    n = mem[src + y * ss + x]
                if opaque or n:
                    mem[dst + y * ds + x] = (value + n) & 0xFF


def run(mem, head, *, burst=8, stall=0.3, seed=1):
    rng = random.Random(seed)
    dut = Blitter(addr_width=14, burst=burst)
    sim = Simulator(dut)
    sim.add_clock(1e-6)
    mem_words = mem
    stats = {"bursts": 0, "max_burst": 0, "done": 0}

    async def ram_proc(ctx):
        run_len = 0
        b = dut.bus
        async for _, _, cyc, stb, ack, adr, we, dat_w, sel, cti in ctx.tick().sample(
                b.cyc, b.stb, b.ack, b.adr, b.we, b.dat_w, b.sel, b.cti):
            if not cyc:
                run_len = 0
            if cyc and stb and not ack and rng.random() >= stall:
                adr *= 4
                if we:
                    for lane in range(4):
                        if sel >> lane & 1:
                            mem_words[adr + lane] = (dat_w >> (8 * lane)) & 0xFF
                else:
                    ctx.set(b.dat_r, int.from_bytes(mem_words[adr:adr + 4], "little"))
                run_len += 1
                stats["max_burst"] = max(stats["max_burst"], run_len)
                ctx.set(b.ack, 1)
                if cti == 0b111:
                    run_len = 0
            else:
                ctx.set(b.ack, 0)
    sim.add_process(ram_proc)

    async def tb(ctx):
        ctx.set(dut.head, head)
        ctx.set(dut.start, 1)
        await ctx.tick()
        ctx.set(dut.start, 0)
        for _ in range(200000):
            await ctx.tick()
            if ctx.get(dut.done):
                stats["done"] += 1
            if not ctx.get(dut.busy):
                break
        else:
            raise AssertionError("blitter never finished")
        stats["count"] = ctx.get(dut.count)
        stats["error"] = ctx.get(dut.error)
    sim.add_testbench(tb)
    sim.run()
    return stats


def place(mem, at, words):
    for n, v in enumerate(words):
        mem[at + 4 * n:at + 4 * n + 4] = v.to_bytes(4, "little")


def test_blitter_chain():
    rng = random.Random(7)
    mem = bytearray(rng.randrange(256) for _ in range(MEM_BYTES))
    # Sources: a 4-bit glyph (13 x 5, rows 8 bytes apart, from an odd byte) and 8-bit icon.
    glyph, icon = 0x8001, 0x9002
    stride = 256
    chain = [
        dict(op=FILL, dst=0x1003, w=37, h=6, dst_stride=stride, value=0x11, opaque=0),
        dict(op=FILL, dst=0x1201, w=2, h=3, dst_stride=stride, value=0x22),   # one word
        dict(op=FILL, dst=0x2000, w=200, h=2, dst_stride=stride, value=0x33),  # > burst
        dict(op=EXPAND4, dst=0x1005, w=13, h=5, dst_stride=stride, value=0x40,
             src=glyph, src_stride=8),
        dict(op=EXPAND4, dst=0x1102, w=13, h=5, dst_stride=stride, value=0x40,
             src=glyph, src_stride=8, opaque=1),
        dict(op=COPY8, dst=0x1306, w=9, h=4, dst_stride=stride, value=0x80,
             src=icon, src_stride=12),
        dict(op=3, dst=0x1400, w=4, h=4, dst_stride=stride, value=0xEE),        # skipped
        dict(op=EXPAND4, dst=0x3000, w=600, h=1, dst_stride=stride, value=0,
             src=glyph, src_stride=8),                                          # too wide
        dict(op=COPY8, dst=0x3101, w=300, h=2, dst_stride=512, value=0,
             src=0x4003, src_stride=300, opaque=1),                              # long rows
    ]
    at = [0xC000 + 0x40 * n for n in range(len(chain))]
    descs = []
    for n, c in enumerate(chain):
        last = n == len(chain) - 1
        d = desc(0 if last else at[n + 1], last=last, **c)
        place(mem, at[n], d)
        descs.append(d)
    want = bytearray(mem)
    model(want, descs)
    stats = run(mem, at[0], burst=8)
    assert stats["done"] == 1 and stats["count"] == len(chain) and stats["error"] == 1
    assert stats["max_burst"] <= 8
    diff = [hex(n) for n in range(MEM_BYTES) if mem[n] != want[n]]
    assert not diff, diff[:20]
