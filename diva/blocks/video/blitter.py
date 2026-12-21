"""A blitter: a DMA engine that fills and draws rectangles in HyperRAM from a chain of
descriptors, so the CPU only lays out a scene and the drawing takes a fraction of a frame.

The chain starts at `head` on a `start` pulse. A descriptor is 8 words at a word-aligned
byte offset in the HyperRAM (all addresses here are byte offsets in it):

    word 0  next     the next descriptor (unless `last`)
    word 1  ctrl     op [1:0], opaque [4], last [31]
    word 2  dst      the rectangle's first byte
    word 3  src      the source's first byte (not for FILL)
    word 4  size     width [15:0] (pixels), height [31:16] (rows)
    word 5  strides  dst [15:0], src [31:16] (bytes from one row to the next)
    word 6  value    FILL: the byte; EXPAND4/COPY8: `base`, added to each source pixel
    word 7  (unused)

Ops (8-bit destination pixels, one a byte):
    FILL    0  every pixel `value`, a word a cycle (byte masks at the ends of a row).
    EXPAND4 1  4-bit source pixels (the low nibble of a byte first) → `base + n`; with `opaque`
               clear a 0 is not written, so coverage maps (glyphs, corners) draw on what is there.
    COPY8   2  8-bit source pixels → `base + n`, 0 likewise transparent unless `opaque`.
A source row is at most `MAX_SRC_WIDTH` pixels; a descriptor breaking that, or with op 3, is
skipped and sets `error`.

A source row is read (in bursts of at most `burst` words), expanded a pixel a cycle into a
row of words with byte masks, then written; a FILL row is written as it is generated. Bursts
are split at `burst` words, the bus released between, so the video engines are never held
off longer than one of their own bursts.
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.fifo import SyncFIFOBuffered
from amaranth.lib.wiring import In, Out

from .framebuffer import _bus


__all__ = ["Blitter", "FILL", "EXPAND4", "COPY8"]

FILL, EXPAND4, COPY8 = 0, 1, 2


class Blitter(wiring.Component):
    MAX_SRC_WIDTH = 512

    def __init__(self, *, addr_width=21, burst=128):
        self._aw, self._burst = addr_width, burst
        super().__init__({
            "bus":   Out(_bus(addr_width)),
            "start": In(1),                   # a pulse: run the chain from `head`
            "head":  In(addr_width + 2),
            "busy":  Out(1),
            "done":  Out(1),                  # a pulse: a chain has finished
            "count": Out(16),                 # descriptors run
            "error": Out(1),                  # sticky: a descriptor skipped
        })

    def elaborate(self, platform):
        m = Module()
        bus = self.bus
        burst = self._burst
        ab = self._aw + 2

        # The descriptor.
        desc_adr = Signal(ab)
        nxt, ctrl, dst, src = (Signal(32, name=n) for n in ("next", "ctrl", "dst", "src"))
        size, strides, value = Signal(32), Signal(32), Signal(32)
        fields = [nxt, ctrl, dst, src, size, strides, value, Signal(32, name="unused")]
        op = ctrl[0:2]
        opaque = ctrl[4]
        last_desc = ctrl[31]
        width, height = size[0:16], size[16:32]
        dst_stride, src_stride = strides[0:16], strides[16:32]
        is_src = (op == EXPAND4) | (op == COPY8)
        nibbles = op == EXPAND4

        # The row.
        rows = Signal(16)
        dst_row, src_row = Signal(ab), Signal(ab)
        lane0 = dst_row[0:2]
        n_dst = Signal(18)          # words written for the row
        n_src = Signal(18)          # words read
        first_sel, last_sel = Signal(4), Signal(4)
        src_bytes = Mux(nibbles, (width + 1) >> 1, width)

        # The bus: `k` words of `total` from `base` (a word address) done, `beats` left of
        # this burst.
        base = Signal(self._aw)
        k = Signal(18)
        total = Signal(18)
        beats = Signal(range(burst + 1))
        remaining = total - k
        cti_last = beats == 1

        m.submodules.sfifo = sfifo = SyncFIFOBuffered(width=32, depth=256)
        m.submodules.dfifo = dfifo = SyncFIFOBuffered(width=36, depth=256)

        # The expander, a pixel a cycle from `sfifo` into `dfifo`.
        px_left = Signal(16)
        p = Signal(3)               # the pixel within the source word
        q = Signal(2)               # the byte lane of the destination word
        acc_data = Signal(32)
        acc_sel = Signal(4)
        word = sfifo.r_data
        pix = Signal(8)
        m.d.comb += pix.eq(Mux(nibbles, word.word_select(p, 4), word.word_select(p[:2], 8)))
        index = (value[0:8] + pix)[:8]
        write = opaque | (pix != 0)
        p_last = Mux(nibbles, p == 7, p[:2] == 3)
        go = (px_left != 0) & sfifo.r_rdy
        new_data = Signal(32)
        new_sel = Signal(4)
        m.d.comb += [new_data.eq(acc_data), new_sel.eq(acc_sel)]
        with m.Switch(q):
            for lane in range(4):
                with m.Case(lane):
                    m.d.comb += [new_data.word_select(lane, 8).eq(index),
                                 new_sel[lane].eq(write)]
        flush = (q == 3) | (px_left == 1)
        with m.If(go):
            m.d.sync += [px_left.eq(px_left - 1), p.eq(Mux(p_last, 0, p + 1)), q.eq(q + 1)]
            m.d.comb += sfifo.r_en.eq(p_last | (px_left == 1))
            with m.If(flush):
                m.d.comb += [dfifo.w_en.eq(1), dfifo.w_data.eq(Cat(new_data, new_sel))]
                m.d.sync += [acc_data.eq(0), acc_sel.eq(0)]
            with m.Else():
                m.d.sync += [acc_data.eq(new_data), acc_sel.eq(new_sel)]

        m.d.comb += self.busy.eq(1)
        m.d.comb += bus.adr.eq(base + k)

        def start_bus(nxt_state):
            """From a state with `base`/`total` set and `k` 0: the first burst."""
            m.d.sync += beats.eq(Mux(remaining > burst, burst, remaining))
            m.next = nxt_state

        with m.FSM():
            with m.State("IDLE"):
                m.d.comb += self.busy.eq(0)
                with m.If(self.start):
                    m.d.sync += [desc_adr.eq(self.head), self.error.eq(0)]
                    m.next = "DESC_START"

            # --- The descriptor, a burst of 8.
            with m.State("DESC_START"):
                m.d.sync += [base.eq(desc_adr >> 2), k.eq(0), beats.eq(8), total.eq(8)]
                m.next = "DESC"
            with m.State("DESC"):
                m.d.comb += [bus.cyc.eq(1), bus.stb.eq(1), bus.sel.eq(0xF),
                             bus.cti.eq(Mux(cti_last, 0b111, 0b010))]
                with m.If(bus.ack):
                    with m.Switch(k[:3]):
                        for n, f in enumerate(fields):
                            with m.Case(n):
                                m.d.sync += f.eq(bus.dat_r)
                    m.d.sync += [k.eq(k + 1), beats.eq(beats - 1)]
                    with m.If(cti_last):
                        m.next = "SETUP"
            with m.State("SETUP"):
                m.d.sync += [rows.eq(height), dst_row.eq(dst), src_row.eq(src)]
                with m.If((op == 3) | (is_src & (width > self.MAX_SRC_WIDTH))):
                    m.d.sync += self.error.eq(1)
                    m.next = "NEXT"
                with m.Elif((width == 0) | (height == 0)):
                    m.next = "NEXT"
                with m.Else():
                    m.next = "ROW"

            # --- A row: its sizes, then read and expand (sources), then write.
            with m.State("ROW"):
                end_lane = (lane0 + width - 1)[:2]
                m.d.sync += [
                    n_dst.eq((lane0 + width + 3) >> 2),
                    n_src.eq((src_row[0:2] + src_bytes + 3) >> 2),
                    first_sel.eq(Cat(*(lane0 <= n for n in range(4)))),
                    last_sel.eq(Cat(*(end_lane >= n for n in range(4)))),
                    px_left.eq(Mux(is_src, width, 0)),
                    p.eq(Mux(nibbles, Cat(C(0, 1), src_row[0:2]), src_row[0:2])),
                    q.eq(lane0),
                    acc_data.eq(0), acc_sel.eq(0),
                    k.eq(0),
                ]
                with m.If(is_src):
                    m.next = "READ_SETUP"
                with m.Else():
                    m.next = "WRITE_SETUP"
            with m.State("READ_SETUP"):
                m.d.sync += [base.eq(src_row >> 2), total.eq(n_src)]
                m.next = "READ_FIRST"
            with m.State("READ_FIRST"):
                start_bus("READ")
            with m.State("READ"):
                m.d.comb += [bus.cyc.eq(1), bus.stb.eq(1), bus.sel.eq(0xF),
                             bus.cti.eq(Mux(cti_last, 0b111, 0b010)),
                             sfifo.w_en.eq(bus.ack), sfifo.w_data.eq(bus.dat_r)]
                with m.If(bus.ack):
                    m.d.sync += [k.eq(k + 1), beats.eq(beats - 1)]
                    with m.If(cti_last):
                        m.next = "READ_GAP"
            with m.State("READ_GAP"):           # the bus released for a cycle
                with m.If(remaining == 0):
                    m.next = "EXPAND"
                with m.Else():
                    start_bus("READ")
            with m.State("EXPAND"):
                with m.If(px_left == 0):
                    m.next = "WRITE_SETUP"

            with m.State("WRITE_SETUP"):
                m.d.sync += [base.eq(dst_row >> 2), total.eq(n_dst), k.eq(0)]
                m.next = "WRITE_FIRST"
            with m.State("WRITE_FIRST"):
                start_bus("WRITE")
            with m.State("WRITE"):
                fill_sel = (Mux(k == 0, first_sel, 0xF) & Mux(k == n_dst - 1, last_sel, 0xF))
                m.d.comb += [bus.cyc.eq(1), bus.stb.eq(1), bus.we.eq(1),
                             bus.cti.eq(Mux(cti_last, 0b111, 0b010)),
                             bus.dat_w.eq(Mux(is_src, dfifo.r_data[:32], value[0:8].replicate(4))),
                             bus.sel.eq(Mux(is_src, dfifo.r_data[32:], fill_sel)),
                             dfifo.r_en.eq(bus.ack & is_src)]
                with m.If(bus.ack):
                    m.d.sync += [k.eq(k + 1), beats.eq(beats - 1)]
                    with m.If(cti_last):
                        m.next = "WRITE_GAP"
            with m.State("WRITE_GAP"):
                with m.If(remaining == 0):
                    m.d.sync += [rows.eq(rows - 1), dst_row.eq(dst_row + dst_stride),
                                 src_row.eq(src_row + src_stride)]
                    m.next = "ROW_END"
                with m.Else():
                    start_bus("WRITE")
            with m.State("ROW_END"):
                with m.If(rows == 0):
                    m.next = "NEXT"
                with m.Else():
                    m.next = "ROW"

            with m.State("NEXT"):
                m.d.sync += [self.count.eq(self.count + 1), desc_adr.eq(nxt)]
                with m.If(last_desc):
                    m.d.comb += self.done.eq(1)
                    m.next = "IDLE"
                with m.Else():
                    m.next = "DESC_START"
        return m
