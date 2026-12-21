"""Camera frames into the HyperRAM and back out, whole frames only.

Frames are stored as 16-bit pixels, two to a 32-bit word, pixel 2k in bits [15:0] of word k.
There are three buffers, at `base + i * stride` (words). `BufferManager` keeps their roles as
a permutation of *displaying* (the reader's), *ready* (the newest complete frame) and *filling*
(the writer's): the writer never touches the buffer being shown, and the reader takes the
newest frame at each of its frame requests -- or shows the same one again.

`FrameWriter` and `FrameReader` are Wishbone initiators in the memory's domain that use
incrementing bursts of `burst` words, releasing the bus between bursts.
"""

from amaranth import *
from amaranth.lib import wiring, stream, data
from amaranth.lib.fifo import SyncFIFOBuffered
from amaranth.lib.wiring import In, Out
from amaranth_soc import wishbone

from .stream import RawPixel, raw_stream, grey_stream

__all__ = ["BufferManager", "FrameWriter", "FrameReader", "FrameWord", "Unpack"]


def _bus(addr_width):
    return wishbone.Signature(addr_width=addr_width, data_width=32, granularity=8,
                              features={"cti", "bte"})


class BufferManager(wiring.Component):
    """`commit` (from the writer, for one cycle): the filling buffer holds a complete frame.
    `take` (from the reader): show the newest complete frame, if there is a new one."""

    commit:  In(1)
    take:    In(1)
    fill:    Out(2)
    display: Out(2)
    fresh:   Out(1)      # ready holds a frame not yet shown
    have:    Out(1)      # a frame has been committed (displaying holds one once taken)
    # Cadence, camera to display: a complete frame replaced before it was shown (skipped), and
    # a display frame that found no new frame, so showed the last again (repeated).
    skipped:  Out(16)
    repeated: Out(16)

    def elaborate(self, platform):
        m = Module()
        ready = Signal(2, init=1)
        fill = Signal(2)           # the one of 0, 1, 2 that is neither displayed nor ready
        m.d.comb += fill.eq(Mux((ready == 0) | (self.display == 0),
                                Mux((ready == 1) | (self.display == 1), 2, 1), 0))
        m.d.comb += self.fill.eq(fill)

        with m.If(self.commit):
            m.d.sync += self.have.eq(1)
        with m.If(self.commit & self.fresh & ~self.take):
            m.d.sync += self.skipped.eq(self.skipped + 1)
        with m.If(self.take & ~self.fresh & ~self.commit & self.have):
            m.d.sync += self.repeated.eq(self.repeated + 1)
        with m.If(self.commit & self.take):
            m.d.sync += [self.display.eq(fill), self.fresh.eq(0)]   # newest straight to display
        with m.Elif(self.commit):
            m.d.sync += [ready.eq(fill), self.fresh.eq(1)]
        with m.Elif(self.take & self.fresh):
            m.d.sync += [self.display.eq(ready), ready.eq(self.display), self.fresh.eq(0)]
        return m


class FrameWriter(wiring.Component):
    """Takes a pixel stream (in the memory's domain, after the camera's FIFO) and writes each
    frame into the filling buffer. Pixels before a `first` are discarded. A frame is committed
    once its last word is written, if it had exactly `total` pixels; otherwise it is dropped
    (`dropped`) and the buffer is reused. A `first` in the middle of a frame drops the frame
    and starts the new one, after the words already packed are written."""

    def __init__(self, *, addr_width=21, burst=64, base=0x100000, stride=0x40000,
                 max_pixels=640 * 512, pixel_bits=16):
        self._aw, self._burst, self._base, self._stride = addr_width, burst, base, stride
        self._max = max_pixels
        self._shift = (32 // pixel_bits).bit_length() - 1
        super().__init__({
            "i":         In(raw_stream()),
            "bus":       Out(_bus(addr_width)),
            "total":     In(range(max_pixels + 1)),
            "buffer":    In(2),            # from BufferManager.fill
            "commit":    Out(1),
            "enable":    In(1, init=1),
            "written":   Out(16),
            "dropped":   Out(16),
        })

    def elaborate(self, platform):
        m = Module()
        burst = self._burst
        m.submodules.words = words = SyncFIFOBuffered(width=32, depth=2 * burst)

        # Packing: pixel pairs into words.
        i = self.i
        count = Signal(range(self._max + 2))
        half = Signal(16)
        odd = Signal()
        in_frame = Signal()
        bad = Signal()
        ending = Signal()       # the frame's pixels are all packed; its words are being written
        draining = Signal()     # a first arrived mid-frame; wait for the words to be written
        idle = Signal()         # the burst engine (below) holds no word of this frame

        frame_good = (count == self.total) & ~bad

        with m.If(ending | draining):
            m.d.comb += i.ready.eq(0)
        with m.Elif(i.valid & i.payload.first & in_frame):
            m.d.sync += draining.eq(1)         # don't take it yet
        with m.Else():
            m.d.comb += i.ready.eq(words.w_rdy)

        with m.If(i.valid & i.ready):
            px = i.payload
            with m.If(px.first):
                m.d.sync += [in_frame.eq(self.enable), count.eq(1), bad.eq(0),
                             half.eq(px.value), odd.eq(1)]
                with m.If(px.last & self.enable):
                    m.d.sync += [ending.eq(1)]
                    m.d.comb += [words.w_en.eq(1), words.w_data.eq(px.value)]
                    m.d.sync += odd.eq(0)
            with m.Elif(in_frame):
                m.d.sync += [count.eq(Mux(count == self._max + 1, count, count + 1)),
                             odd.eq(~odd), half.eq(px.value)]
                with m.If(odd):
                    m.d.comb += [words.w_en.eq(1), words.w_data.eq(Cat(half, px.value))]
                with m.Elif(px.last):
                    m.d.comb += [words.w_en.eq(1), words.w_data.eq(px.value)]
                with m.If(px.last):
                    m.d.sync += ending.eq(1)

        # The burst engine: a burst when `burst` words are waiting, or the rest at a frame's end.
        adr = Signal(self._aw)            # word within the buffer
        beats = Signal(range(burst + 1))
        bus = self.bus
        flush = ending | draining
        m.d.comb += idle.eq(~bus.cyc & (words.level == 0))
        with m.FSM():
            with m.State("IDLE"):
                with m.If((words.level >= burst) | (flush & (words.level != 0))):
                    m.d.sync += beats.eq(Mux(words.level >= burst, burst, words.level))
                    m.next = "BURST"
                with m.Elif(ending & idle):
                    # The frame is written (or was bad): publish it or reuse the buffer.
                    with m.If(frame_good):
                        m.d.comb += self.commit.eq(1)
                        m.d.sync += self.written.eq(self.written + 1)
                    with m.Else():
                        m.d.sync += self.dropped.eq(self.dropped + 1)
                    m.d.sync += [ending.eq(0), in_frame.eq(0), adr.eq(0), odd.eq(0)]
                with m.Elif(draining & idle):
                    m.d.sync += [self.dropped.eq(self.dropped + 1), draining.eq(0),
                                 in_frame.eq(0), adr.eq(0), odd.eq(0)]
            with m.State("BURST"):
                m.d.comb += [
                    bus.cyc.eq(1), bus.stb.eq(1), bus.we.eq(1), bus.sel.eq(0xF),
                    bus.adr.eq(self._base + self.buffer * self._stride + adr),
                    bus.dat_w.eq(words.r_data),
                    bus.cti.eq(Mux(beats == 1, 0b111, 0b010)),
                ]
                with m.If(bus.ack):
                    m.d.comb += words.r_en.eq(1)
                    m.d.sync += [adr.eq(adr + 1), beats.eq(beats - 1)]
                    with m.If(beats == 1):
                        m.next = "IDLE"
        return m


class FrameWord(data.Struct):
    word:  32
    first: 1     # the frame's first word
    last:  1     # its last


class FrameReader(wiring.Component):
    """On `request` (a pulse: the display wants its next frame), takes the newest frame from the
    BufferManager and reads `(total + 1) // 2` words of it in bursts into `o`, from word `skip`
    on (the lines above the picture shown), the first and last words marked. A request while a frame is still being read abandons that frame (after
    the burst in flight; `abandoned` counts these) and starts again from word 0: the consumer
    must start on `first`. Bursts are issued only when `space` (the free entries of the FIFO
    behind `o`) can take a whole burst, so `o` never holds the bus waiting."""

    def __init__(self, *, addr_width=21, burst=64, base=0x100000, stride=0x40000,
                 max_pixels=640 * 512, pixel_bits=16):
        self._aw, self._burst, self._base, self._stride = addr_width, burst, base, stride
        self._max = max_pixels
        self._shift = (32 // pixel_bits).bit_length() - 1
        super().__init__({
            "request":   In(1),
            "bus":       Out(_bus(addr_width)),
            "total":     In(range(max_pixels + 1)),
            "skip":      In(range(max_pixels // 2 + 1)),   # words not read at the start
            "take":      Out(1),          # to BufferManager
            "buffer":    In(2),           # BufferManager.display
            "current":   Out(2),          # the buffer of the frame being read (or last read)
            "have":      In(1),           # BufferManager.have: there is a frame to show
            "o":         Out(stream.Signature(FrameWord)),
            "space":     In(range(4096)),
            "frames":    Out(16),
            "abandoned": Out(16),
        })

    def elaborate(self, platform):
        m = Module()
        burst = self._burst
        bus, o = self.bus, self.o
        n_words = Signal(range(self._max // 2 + 2))
        m.d.sync += n_words.eq((self.total + (1 << self._shift) - 1) >> self._shift)

        adr = Signal(self._aw)
        left = Signal(range(self._max // 2 + 2))
        beats = Signal(range(burst + 1))
        pending = Signal()
        reading = Signal()
        buf = Signal(2)
        start = Signal(self._aw)

        with m.If(self.request):
            m.d.sync += pending.eq(1)

        m.d.comb += [
            bus.sel.eq(0xF),
            bus.adr.eq(self._base + buf * self._stride + adr),
            self.current.eq(buf),
            o.payload.word.eq(bus.dat_r),
            o.payload.first.eq(adr == start),
            o.payload.last.eq(left == 1),
        ]
        with m.FSM():
            with m.State("IDLE"):
                with m.If((pending | self.request) & ~self.have):
                    m.d.sync += pending.eq(0)          # nothing to show yet
                with m.Elif(pending | self.request):
                    m.d.comb += self.take.eq(1)
                    m.next = "START"
                    with m.If(reading):
                        m.d.sync += self.abandoned.eq(self.abandoned + 1)
                with m.Elif(reading & (self.space >= burst)):
                    m.d.sync += beats.eq(Mux(left >= burst, burst, left))
                    m.next = "BURST"
            with m.State("START"):     # BufferManager.display has the new buffer now
                m.d.sync += [buf.eq(self.buffer), adr.eq(self.skip), start.eq(self.skip),
                             left.eq(n_words - self.skip),
                             reading.eq(n_words > self.skip), pending.eq(0),
                             self.frames.eq(self.frames + 1)]
                m.next = "IDLE"
            with m.State("BURST"):
                m.d.comb += [bus.cyc.eq(1), bus.stb.eq(1),
                             bus.cti.eq(Mux(beats == 1, 0b111, 0b010)),
                             o.valid.eq(bus.ack)]
                with m.If(bus.ack):
                    m.d.sync += [adr.eq(adr + 1), left.eq(left - 1), beats.eq(beats - 1)]
                    with m.If(left == 1):
                        m.d.sync += reading.eq(0)
                    with m.If(beats == 1):
                        m.next = "IDLE"
        return m


class Unpack(wiring.Component):
    """Frame words back into pixels of `pixel_bits` (16: raw, 8: indexed), the lowest first:
    `total` pixels a frame, `first` on the first pixel and `last` on pixel `total - 1` (the last
    word may carry fewer than a word's worth)."""

    def __init__(self, *, max_pixels=640 * 512, pixel_bits=16):
        self._max = max_pixels
        self._bits = pixel_bits
        super().__init__({
            "i":     In(stream.Signature(FrameWord)),
            "o":     Out(raw_stream() if pixel_bits == 16 else grey_stream()),
            "total": In(range(max_pixels + 1)),
        })

    def elaborate(self, platform):
        m = Module()
        i, o = self.i, self.o
        per_word = 32 // self._bits
        lane = Signal(range(per_word))
        count = Signal(range(self._max + 1))
        w = i.payload
        first = w.first & (lane == 0)
        n = Mux(first, 0, count)
        m.d.comb += [
            o.valid.eq(i.valid),
            o.payload.value.eq(w.word.word_select(lane, self._bits)),
            o.payload.first.eq(first),
            o.payload.last.eq(w.last & (n == self.total - 1)),
        ]
        last_px_of_word = (lane == per_word - 1) | (w.last & (n == self.total - 1))
        m.d.comb += i.ready.eq(o.ready & last_px_of_word)
        with m.If(o.valid & o.ready):
            m.d.sync += [count.eq(n + 1), lane.eq(Mux(last_px_of_word, 0, lane + 1))]
        return m
