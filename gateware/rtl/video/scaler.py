# This file is Copyright (c) 2020 Gregory Davill <greg.davill@gmail.com>
# License: BSD

from migen import *
from litex.soc.interconnect.stream import Endpoint
from migen.genlib.cdc import MultiReg
from rtl.edge_detect import EdgeDetect

from litex.soc.interconnect.csr import AutoCSR, CSR, CSRStatus, CSRStorage
from litex.soc.interconnect.stream import Endpoint, EndpointDescription, AsyncFIFO

from litex.soc.interconnect.stream import *

def rgb_layout(dw):
    return [("r", dw), ("g", dw), ("b", dw)]

def W(x):
    a = -0.5
    if abs(x) <= 1:
        return (a+2)*abs(x)**3 - (a+3)*abs(x)**2 + 1
    if abs(x) < 2:
        return (a)*abs(x)**3 - (5*a)*abs(x)**2 + 8*a*abs(x) - 4*a
    return 0


class StallablePipelineActor(BinaryActor):
    def __init__(self, latency, pass_first_last=True):
        self.latency = latency
        self.pass_first_last = pass_first_last
        self.pipe_ce = Signal()
        self.busy    = Signal()
        self.stall   = Signal()
        self.output_hold = Signal()
        BinaryActor.__init__(self, latency)

    def build_binary_control(self, sink, source, latency):
        # The pipeline should not advance a bubble through it.
        slot = Signal()
        self.comb += slot.eq(sink.valid | self.stall)

        stall_n = Signal()
        valid = slot
        for i in range(latency):
            valid_n = Signal()
            self.sync += If(self.pipe_ce & ~(~stall_n & self.stall), valid_n.eq(valid))
            valid = valid_n

        # With no slot to take in, the pipeline holds. Its output can still be taken:
        # mark it consumed until the pipeline next advances.
        consumed = Signal()
        out_valid = Signal()
        self.comb += out_valid.eq(valid & ~consumed)
        self.sync += [
            If(self.pipe_ce,
                consumed.eq(0)
            ).Elif(out_valid & source.ready,
                consumed.eq(1)
            )
        ]

        self.comb += [
            self.pipe_ce.eq((source.ready | ~out_valid) & slot),
            sink.ready.eq(self.pipe_ce & ~self.stall),
            source.valid.eq(out_valid & ~self.output_hold),
            self.busy.eq(slot)
        ]
        self.sync += [
            If(self.pipe_ce,
                stall_n.eq(self.stall)
            )
        ]
        # first/last move with the slot they arrived in, as valid does. A stall slot
        # takes no input, so carries neither.
        first = sink.valid & sink.first & ~self.stall
        last  = sink.valid & sink.last & ~self.stall
        for i in range(latency):
            first_n = Signal(reset_less=True)
            last_n  = Signal(reset_less=True)
            self.sync += \
                If(self.pipe_ce & ~(~stall_n & self.stall),
                    first_n.eq(first),
                    last_n.eq(last)
                )
            first = first_n
            last  = last_n
        if self.pass_first_last:
            # The chain holds for the first cycle of a stall while the output can still
            # be taken: give each flag to one output only.
            chain_ce = Signal()
            first_taken = Signal()
            last_taken = Signal()
            self.comb += chain_ce.eq(self.pipe_ce & ~(~stall_n & self.stall))
            self.sync += [
                If(chain_ce,
                    first_taken.eq(0),
                    last_taken.eq(0),
                ).Elif(source.valid & source.ready,
                    If(source.first, first_taken.eq(1)),
                    If(source.last, last_taken.eq(1)),
                )
            ]
            self.comb += [
                source.first.eq(first & ~first_taken),
                source.last.eq(last & ~last_taken)
            ]

# Simple datapath that create n-taps of a delayed signal.
@CEInserter()
class MultiTapDatapath(Module):
    def __init__(self, taps):
        self.sink = sink = Record(rgb_layout(8))
        self.source = source = Record(rgb_layout(8))
        self.ntaps = taps

        # # #
        
        # delay rgb signals
        rgb_delayed = [sink]
        for i in range(taps):
            rgb_n = Record(rgb_layout(8))
            for name in ["r", "g", "b"]:
                self.sync += getattr(rgb_n, name).eq(getattr(rgb_delayed[-1], name))
            rgb_delayed.append(rgb_n)
        
        self.tap = rgb_delayed

class FilterElement(Module):
    latency = 1

    def __init__(self, dw=8):
        self.sink = sink = Signal(dw)
        self.source = source = Signal((24, True))
        self.coef = coef = Signal((10,True))

        sig_in = Signal((dw+1, True))
        sig_out = Signal((24,True))

        mult = Signal(24)

        self.comb += [
            sig_in[:dw].eq(sink),
            sig_in[-1].eq(0),
            source.eq(sig_out)
        ]

        self.sync += mult.eq(sig_in * coef)
        self.comb += sig_out.eq(mult)

@CEInserter()
class RGBFilterElement(Module):
    def __init__(self):
        self.sink = sink = Record(rgb_layout(8))
        self.source = source = Record(rgb_layout((24, True)))
        self.coef = coef = Signal((10,True))

        fr = FilterElement()
        fg = FilterElement()
        fb = FilterElement()
        self.submodules += fr, fg, fb

        # Inputs
        self.comb += [
            fr.sink.eq(sink.r),
            fg.sink.eq(sink.g),
            fb.sink.eq(sink.b),
        
            fr.coef.eq(coef),
            fg.coef.eq(coef),
            fb.coef.eq(coef),
        
        ]

        # Outputs
        self.comb += [
            source.r.eq(fr.source),
            source.g.eq(fg.source),
            source.b.eq(fb.source),
        ]


class MultiTapFilter(Module, AutoCSR):
    def __init__(self, n_taps, n_phase, coeff_delay=0):
        self.filters = filters = []
        for i in range(n_taps):
            f = RGBFilterElement()
            filters += [f]

            self.submodules += f
            self.comb += f.ce.eq(self.pipe_ce & self.busy)


        self.phase_ce = Signal()

        self.bank = Signal()

        self.coeff_data = CSRStorage(32)
        cfg_coeff_stall = self.coeff_data.storage[31]
        cfg_coeff_bank = self.coeff_data.storage[30]
        cfg_coeff_tap = self.coeff_data.storage[24:30]
        cfg_coeff_phase = self.coeff_data.storage[16:24]
        cfg_coeff_dat = self.coeff_data.storage[0:10]

        
        _coeff_data_we_ps = PulseSynchronizer('cpu', 'sys')
        self.comb += _coeff_data_we_ps.i.eq(self.coeff_data.re)
        self.submodules += _coeff_data_we_ps

        coeff_memory = Memory(10*n_taps + 1, n_phase * 2)
        self.specials += coeff_memory

        coeff_memory_we_port = coeff_memory.get_port(write_capable=True, mode=READ_FIRST)

        # Give CSR storage time to load, and then coeff_memory a cycle to have dat_r prepared
        self.comb += [
            coeff_memory_we_port.we.eq(_coeff_data_we_ps.o),
            If(cfg_coeff_bank,
               coeff_memory_we_port.adr.eq(cfg_coeff_phase + n_phase),
            ).Else(
               coeff_memory_we_port.adr.eq(cfg_coeff_phase),
            )
        ]

        for i in range(n_taps):
            self.comb += If(cfg_coeff_tap == i,
                    coeff_memory_we_port.dat_w.eq(coeff_memory_we_port.dat_r),
                    coeff_memory_we_port.dat_w[i*10:(i+1)*10].eq(cfg_coeff_dat),
                    coeff_memory_we_port.dat_w[-1].eq(cfg_coeff_stall),
                )
        
        coeff_memory_port = coeff_memory.get_port(has_re=True)
        self.specials += coeff_memory_port, coeff_memory_we_port

        self.phases = phases = CSRStorage(8)
        self.starting_phase = starting_phase = CSRStorage(8)

        self.phase = phase = Signal(8, reset=0)

        self.sync += [
            If(self.phase_ce,
                phase.eq(phase + 1),
                If((phase >= (phases.storage - 1)) | (phase >= n_phase),
                    phase.eq(0),
                ),
                self.stall.eq(coeff_memory_port.dat_r[-1])
            ),
        ]

        coeff_phase = phase
        for _ in range(coeff_delay):
            coeff_phase_n = Signal.like(phase)
            self.sync += If(self.pipe_ce & self.busy, coeff_phase_n.eq(coeff_phase))
            coeff_phase = coeff_phase_n

        self.comb += [
            coeff_memory_port.re.eq(self.pipe_ce),
            If(self.bank,
                coeff_memory_port.adr.eq(coeff_phase + n_phase),
            ).Else(
                coeff_memory_port.adr.eq(coeff_phase),
            )
        ]

        # Connect up CSRs to filters
        for t in range(n_taps):
            self.comb += filters[t].coef.eq(coeff_memory_port.dat_r[t*10:((t+1)*10)])


        self.out_r = Signal(8)
        self.out_g = Signal(8)
        self.out_b = Signal(8)
        
        for ch in ['r', 'g', 'b']:
            
            # Sum up output from all filter taps
            sum0 = Signal(24)
            v = 0
            for f in filters:
                v += getattr(f.source, ch)
            self.sync += If(self.pipe_ce & self.busy,
                    sum0.eq(v)
                )
            
            # Combine that into an 8bit output, 
            # take care of negative, overflow, underflow, and fixed point multiplication scaling
            bitnarrow = Signal(8)
            self.comb += [
                If(sum0[-1] == 1,
                    bitnarrow.eq(0),  # Saturate negative values to 0
                ).Elif(sum0[8:] > 255,
                    bitnarrow.eq(255),
                ).Else(
                    bitnarrow.eq(sum0[8:]),
                )
            ]

            # Connect channel to output
            self.comb += {
                'r': self.out_r,
                'g': self.out_g,
                'b': self.out_b,
            }[ch].eq(bitnarrow)




class ScalerWidth(StallablePipelineActor, MultiTapFilter, AutoCSR):
    def __init__(self):
        self.sink = sink = Endpoint([("data", 32)])
        self.source = source = Endpoint([("data", 32)])
        n_taps = 4
        n_phase = 128

        StallablePipelineActor.__init__(self, n_taps + 1)
        MultiTapFilter.__init__(self, n_taps, n_phase)
        
        self.comb += [
            self.phase_ce.eq(self.pipe_ce & self.busy)
        ]


        self.submodules.tap_datapath = tap_dp = MultiTapDatapath(n_taps)
        self.comb += self.tap_datapath.ce.eq(self.pipe_ce & ~self.stall)
        
        for i in range(n_taps):
            self.comb += self.filters[i].sink.eq(tap_dp.tap[i])


        # Connect data into pipeline
        self.comb += [
            self.tap_datapath.sink.r.eq(sink.data[0:8]),
            self.tap_datapath.sink.g.eq(sink.data[8:16]),
            self.tap_datapath.sink.b.eq(sink.data[16:24]),

            source.data[0:8].eq(self.out_r),
            source.data[8:16].eq(self.out_g),
            source.data[16:24].eq(self.out_b),
            source.data[24:32].eq(0),
        ]


class ScaleHeight(StallablePipelineActor, MultiTapFilter, AutoCSR):
    def __init__(self, line_length = 640):
        self.sink = sink = Endpoint([("data", 32)])
        self.source = source = Endpoint([("data", 32)])

        n_taps = 4
        n_phase = 128

        StallablePipelineActor.__init__(self, n_taps + 1, pass_first_last=False)
        MultiTapFilter.__init__(self, n_taps, n_phase, coeff_delay=4)

        input_idx = Signal(16)
        line_count = Signal(16)

        first_line = Signal()

        line_end = Signal()
        ports = []
        _outputs = []
        tap_outputs = []

        # delay data
        sink_delayed = [sink.data]
        for i in range(6):
            data_n = Signal(24)
            self.sync += If(self.pipe_ce & self.busy,
                data_n.eq(sink_delayed[-1])
            )
            sink_delayed.append(data_n)

        stall = Signal(n_taps)
        self.sync += [
            If(self.pipe_ce & self.busy,
                stall.eq(Cat(self.stall,stall[:-1]))
            )
        ]

        for i in range(n_taps):
            linebuffer = Memory(24, line_length, name=f'linebuffer{i}')
            self.specials += linebuffer
    
            # Fill line-buffer
            wr = linebuffer.get_port(write_capable=True, mode=READ_FIRST, has_re=True)
            ports += [wr]

            self.specials += wr
            self.comb += [
                wr.adr.eq(input_idx),
                wr.we.eq(self.pipe_ce & self.busy & ~Cat(self.stall,stall[:-1])[i]),
                wr.re.eq(self.pipe_ce & self.busy),
            ]

            # delay output by tap_number
            s = wr.dat_r
            for _ in range(n_taps - i):
                _s = Signal(24)
                self.sync += If(self.pipe_ce & self.busy, _s.eq(s))
                s = _s
                
            _outputs += [s]




        for i in range(n_taps):
            tap_outputs += [Signal(24, name=f'tap_out{i}')]
            self.comb += tap_outputs[i].eq(_outputs[i])
            self.comb += [
                self.filters[i].sink.r.eq(tap_outputs[i][0:8]),
                self.filters[i].sink.g.eq(tap_outputs[i][8:16]),
                self.filters[i].sink.b.eq(tap_outputs[i][16:24]),
            ]

        self.comb += [
            ports[0].dat_w.eq(sink.data),
            # Hold output until the line buffers have filled: through the first line, and
            # the pipeline's first 7 pixels of the second, so the output starts on a line.
            self.output_hold.eq(first_line | ((line_count == 1) & (input_idx < 7)))
        ]

        
        for i in range(n_taps-1):
            self.comb += If(first_line & (i == 0), 
                ports[i+1].dat_w.eq(sink_delayed[i+1])
            ).Else(
                ports[i+1].dat_w.eq(ports[i].dat_r)
            )
        

        # Increment input address, along with an address per line
        # Step the filter phase on the pipeline advance that takes a line's last pixel.
        # Only on an advance: a step on a stalled cycle moved the phase (and the line
        # repeat stall) a pixel early.
        self.comb += self.phase_ce.eq(self.pipe_ce & self.busy & (input_idx == (line_length - 1)))
        self.sync += [
            If(self.pipe_ce & self.busy,
                input_idx.eq(input_idx + 1),
                If(input_idx >= (line_length - 1),
                    input_idx.eq(0),
                    line_count.eq(line_count + 1)
                ),
            )
        ]

        # Load new coefs at the end of each line.
        self.comb += line_end.eq(input_idx == (line_length - 1))
        self.comb += first_line.eq((line_count == 0) | ((line_count == 1) & (input_idx < 4)))
        

        self.comb += [
        ]


        # Mark the first output pixel after a frame's first input pixel. The framer waits
        # for it to start a frame. Output is not one-for-one with input, so last is not
        # generated.
        first_pending = Signal()
        self.sync += [
            If(sink.valid & sink.ready & sink.first, first_pending.eq(1)),
            If(source.valid & source.ready, first_pending.eq(0)),
        ]
        self.comb += source.first.eq(first_pending)

        # Connect data into pipeline
        self.comb += [
            source.data[0:8].eq(self.out_r),
            source.data[8:16].eq(self.out_g),
            source.data[16:24].eq(self.out_b),
            source.data[24:32].eq(0),
        ]

class WaitFirst(Module):
    """Drop input until a frame's first pixel, then pass the stream through.

    The scaler is reset each vsync, but pixels from before the frame start can still
    reach it (the input FIFO's read and write sides are reset in different clock
    domains). ScaleHeight counts pixels into lines from its reset, so each such pixel
    rotated every output line by a pixel. The framer drops them in 1:1 mode the same way.
    """
    def __init__(self):
        self.sink = sink = Endpoint([("data", 32)])
        self.source = source = Endpoint([("data", 32)])

        started = Signal()
        self.sync += If(sink.valid & sink.ready & sink.first, started.eq(1))

        self.comb += [
            sink.connect(source, omit={"valid", "ready"}),
            source.valid.eq(sink.valid & (started | sink.first)),
            sink.ready.eq(source.ready | ~(started | sink.first)),
        ]


class Scaler(Module, AutoCSR):
    def __init__(self,line_length=640):
        self.sink = sink = Endpoint([("data", 32)])
        self.source = source = Endpoint([("data", 32)])

        self.submodules.wait_first = WaitFirst()
        self.submodules.height = ScaleHeight(line_length)
        self.submodules.width = ScalerWidth()
        self.submodules.fifo = SyncFIFO([("data", 32)], 8, True)

        # Filter coeff bank selection
        self.bank = bank = Signal()
        self.comb += [
            self.height.bank.eq(bank),
            self.width.bank.eq(bank),
        ]
        

        self.submodules.pipeline = Pipeline(
            sink,
            self.wait_first,
            self.height,
            self.fifo,
            self.width,
            source,
        )




## Unit tests
import random
import unittest

from .stream_sim import PacketStreamer, Packet, Randomizer
from litex.soc.interconnect.stream import Pipeline

# 4 taps x 5 phases, upscales 4 -> 5. Copy of scaler_coef_4upto5 in firmware/DiVA-fw/scaler.c.
# Word layout: [31] stall, [30] bank, [29:24] tap, [23:16] phase, [9:0] signed coefficient (256 = 1.0).
# Every phase sums to 256 and the kernel is Catmull-Rom, so constant and linear inputs pass through
# exactly (up to coefficient rounding).
COEF_4UPTO5 = [
    0x00000000, 0x01000100, 0x02000000, 0x03000000, 0x0001fff0, 0x010100e9, 0x0201002b, 0x0301fffc,
    0x0002ffee, 0x010200b2, 0x0202006c, 0x0302fff4, 0x8003fff4, 0x8103006c, 0x820300b2, 0x8303ffee,
    0x0004fffc, 0x0104002b, 0x020400e9, 0x0304fff0,
]


def grey(v):
    return v | (v << 8) | (v << 16)


class BurstGaps(Randomizer):
    """Pass `burst` cycles, then stop for 0 to `max_gap` cycles, like the DMA feeding
    the scaler. Gaps long enough to empty the pipeline are what desynchronised it."""
    def __init__(self, description, burst, max_gap):
        Randomizer.__init__(self, description)
        self.burst, self.max_gap = burst, max_gap

    @passive
    def generator(self):
        while True:
            yield self.ce.eq(1)
            for _ in range(self.burst):
                yield
            yield self.ce.eq(0)
            for _ in range(random.randint(0, self.max_gap)):
                yield


def simulate(scaler, pixels, coeff_loads, backpressure=0, cycles=4000, gaps=0, bursts=None,
             out_bursts=None):
    """Load coefficients the way the firmware does, stream `pixels` through `scaler`
    and return every pixel it outputs within `cycles` clocks.

    `coeff_loads(scaler)` returns (filter, coefficient words, phases) tuples.
    `backpressure` is the percentage of cycles the sink is not ready.
    `gaps` is the percentage of cycles the source has no pixel for the scaler.
    `bursts` = (burst, max_gap) feeds the input in bursts instead (see BurstGaps).
    `out_bursts` = (burst, max_gap) takes the output in bursts, like the framer.

    The scaler keeps the tail of a packet in its pipeline until more input arrives
    and never emits `last` for it, so output is collected for a fixed number of
    cycles rather than until the end of the packet.
    """
    class DUT(Module):
        def __init__(self):
            self.submodules.scaler = scaler
            self.submodules.streamer = PacketStreamer([("data", 32)])
            if bursts:
                self.submodules.gaps = BurstGaps([("data", 32)], *bursts)
            else:
                self.submodules.gaps = Randomizer([("data", 32)], level=gaps)
            if out_bursts:
                self.submodules.randomizer = BurstGaps([("data", 32)], *out_bursts)
            else:
                self.submodules.randomizer = Randomizer([("data", 32)], level=backpressure)
            self.submodules.pipeline = Pipeline(self.streamer, self.gaps, self.scaler, self.randomizer)

    dut = DUT()
    out = []

    def generator():
        for f, words, phases in coeff_loads(dut.scaler):
            for w in words:
                yield from f.coeff_data.write(w)
                # Let the write cross the cpu -> sys PulseSynchronizer before the next one.
                for _ in range(4):
                    yield
            yield from f.phases.write(phases)
        yield
        yield from dut.streamer.send_blocking(Packet(pixels))

    def monitor():
        source = dut.randomizer.source
        for _ in range(cycles):
            yield source.ready.eq(1)
            if (yield source.valid):
                out.append((yield source.data))
            yield

    random.seed(0)
    run_simulation(dut,
        {"sys": [generator(), monitor(), dut.streamer.generator(), dut.gaps.generator(),
                 dut.randomizer.generator()]},
        {"sys": 10, "cpu": 10})
    return out


def channels_equal(testcase, pixels):
    for p in pixels:
        testcase.assertEqual(p, grey(p & 0xff), f"r/g/b differ in {p:#08x}")


def assert_ramp(testcase, values, step):
    """Each value is within 1 of a straight line with slope `step` through the first."""
    for i, v in enumerate(values):
        testcase.assertLessEqual(abs(v - (values[0] + step * i)), 1, f"{values} is not a ramp of {step}")


def load_4upto5(f):
    return [(f, COEF_4UPTO5, 5)]


class TestScaler(unittest.TestCase):
    """ScalerWidth: upscale a single packet 4 -> 5 horizontally."""
    n = 24

    # The pipeline only moves with input, so its last few outputs wait for more:
    # stream `pad` pixels past the n under test.
    pad = 8

    def testWidthConstant(self):
        out = simulate(ScalerWidth(), [grey(100)] * (self.n + self.pad), load_4upto5)
        self.assertGreaterEqual(len(out), self.n * 5 // 4)
        self.assertEqual(out, [grey(100)] * len(out))

    def testWidth(self):
        out = simulate(ScalerWidth(), [grey(8 * i) for i in range(self.n + self.pad)], load_4upto5)
        self.assertGreaterEqual(len(out), self.n * 5 // 4)
        out = out[:self.n * 5 // 4]
        channels_equal(self, out)
        assert_ramp(self, [p & 0xff for p in out], 8 * 4 / 5)

    def testWidthRandom(self):
        ramp = [grey(8 * i) for i in range(self.n)]
        self.assertEqual(
            simulate(ScalerWidth(), ramp, load_4upto5, backpressure=50),
            simulate(ScalerWidth(), ramp, load_4upto5))

    def testWidthInputGaps(self):
        # Gaps in the input stream must not advance the filter phase.
        ramp = [grey(8 * i) for i in range(self.n)]
        out = simulate(ScalerWidth(), ramp, load_4upto5)
        out_gaps = simulate(ScalerWidth(), ramp, load_4upto5, bursts=(7, 20), cycles=8000)
        self.assertGreaterEqual(len(out_gaps), len(out) - 8)
        n = min(len(out), len(out_gaps))
        self.assertEqual(out_gaps[:n], out[:n])


class TestLineBuffer(unittest.TestCase):
    """ScaleHeight: upscale 12 lines of 16 pixels 4 -> 5 vertically."""
    line_length = 16
    lines = 12
    # Output rows 0-3 fill the 4 line buffers; rows past 11 are still in the pipeline.
    rows = range(4, 12)

    def vertical_ramp(self):
        return [grey(16 * y) for y in range(self.lines) for x in range(self.line_length)]

    def output_row(self, out, row):
        # Output is the input delayed by whole lines.
        start = row * self.line_length
        return out[start:start + self.line_length]

    def testHeight(self):
        out = simulate(ScaleHeight(line_length=self.line_length), self.vertical_ramp(), load_4upto5)
        channels_equal(self, out)
        values = []
        for row in self.rows:
            pixels = self.output_row(out, row)
            self.assertEqual(len(pixels), self.line_length)
            self.assertEqual(len(set(pixels)), 1, f"row {row} is not flat: {pixels}")
            values.append(pixels[0] & 0xff)
        assert_ramp(self, values, 16 * 4 / 5)

    def testHeightRowsFromOneLine(self):
        # Two phases picking tap 0 then tap 2 at unity gain: every output row must be one
        # whole input line, so a coefficient change must land on the line boundary.
        coefs = [(0 << 24) | (0 << 16) | 0x100, (2 << 24) | (1 << 16) | 0x100]
        image = [(y << 8) | x for y in range(self.lines) for x in range(self.line_length)]
        out = simulate(ScaleHeight(line_length=self.line_length), image, lambda f: [(f, coefs, 2)])
        # No line repeats here, so fewer rows come out than in the upscaling tests.
        rows = range(self.rows[0], len(out) // self.line_length)
        self.assertGreaterEqual(len(rows), 6)
        for row in rows:
            start = row * self.line_length
            pixels = out[start:start + self.line_length]
            line = pixels[0] >> 8
            self.assertEqual(pixels, [(line << 8) | x for x in range(self.line_length)],
                             f"row {row} is not one input line")

    def testHeightRandom(self):
        ramp = self.vertical_ramp()
        out = simulate(ScaleHeight(line_length=self.line_length), ramp, load_4upto5)
        out_bp = simulate(ScaleHeight(line_length=self.line_length), ramp, load_4upto5,
                          backpressure=50, cycles=8000)
        self.assertGreaterEqual(len(out_bp), len(out))
        self.assertEqual(out_bp[:len(out)], out)

    def testHeightInputGaps(self):
        # Gaps in the input stream must not be counted as pixels of a line.
        ramp = self.vertical_ramp()
        out = simulate(ScaleHeight(line_length=self.line_length), ramp, load_4upto5)
        out_gaps = simulate(ScaleHeight(line_length=self.line_length), ramp, load_4upto5,
                            bursts=(7, 20), cycles=8000)
        self.assertGreaterEqual(len(out_gaps), len(out) - 8)
        n = min(len(out), len(out_gaps))
        self.assertEqual(out_gaps[:n], out[:n])


class TestCombine(unittest.TestCase):
    """Scaler: height then width, 12 lines of a 16 pixel horizontal ramp, 4 -> 5 both ways."""
    line_length = 16
    lines = 12
    out_length = 20
    # Output rows 0-1 are line-buffer fill; rows past 11 are still in the pipeline.
    rows = range(2, 12)

    def run_scaler(self, backpressure=0, gaps=0, bursts=None):
        ramp = [grey(8 * x) for y in range(self.lines) for x in range(self.line_length)]
        return simulate(Scaler(line_length=self.line_length), ramp,
                        lambda s: load_4upto5(s.height) + load_4upto5(s.width),
                        backpressure=backpressure, gaps=gaps, bursts=bursts, cycles=12000)

    def row(self, out, r):
        return out[r * self.out_length:(r + 1) * self.out_length]

    def testCombine(self):
        out = self.run_scaler()
        self.assertGreaterEqual(len(out), (self.rows[-1] + 1) * self.out_length)
        channels_equal(self, out)
        row = lambda r: self.row(out, r)
        # Identical input lines give identical output lines, 20 pixels apart.
        for r in self.rows:
            self.assertEqual(row(r), row(self.rows[0]), f"row {r} differs")
        # Pixels 16-17 filter across the end of the line. Pixels 18-19 are the next line's
        # first two: ScalerWidth's data leads its valid by 2 samples.
        assert_ramp(self, [p & 0xff for p in row(self.rows[0])[:16]], 8 * 4 / 5)

    def testCombineRandom(self):
        out = self.run_scaler()
        out_bp = self.run_scaler(backpressure=50)
        n = min(len(out), len(out_bp))
        self.assertGreaterEqual(n, self.rows[-1] * self.out_length)
        self.assertEqual(out_bp[:n], out[:n])

    def testCombineInputGaps(self):
        out = self.run_scaler()
        out_gaps = self.run_scaler(bursts=(7, 20), backpressure=30)
        n = min(len(out), len(out_gaps))
        self.assertGreaterEqual(n, self.rows[-1] * self.out_length)
        self.assertEqual(out_gaps[:n], out[:n])


class TestFirst(unittest.TestCase):
    """The framer starts a frame on `first`: every scaler stage must pass it on, on
    the first pixel of its output frame."""
    line_length = 16
    lines = 12

    def output_flags(self, mod, coeff_loads, stale=0, rows=False):
        pixels = [grey(8 * x) for y in range(self.lines) for x in range(self.line_length)]
        pixels = [grey(200)] * stale + pixels
        out = []
        data = []

        def generator():
            for f, words, phases in coeff_loads(mod):
                for w in words:
                    yield from f.coeff_data.write(w)
                    for _ in range(4):
                        yield
                yield from f.phases.write(phases)
            yield
            for i, p in enumerate(pixels):
                yield mod.sink.valid.eq(1)
                yield mod.sink.data.eq(p)
                yield mod.sink.first.eq(i == stale)
                yield
                while not (yield mod.sink.ready):
                    yield
            yield mod.sink.valid.eq(0)

        def monitor():
            for _ in range(4000):
                yield mod.source.ready.eq(1)
                if (yield mod.source.valid):
                    out.append((yield mod.source.first))
                    data.append((yield mod.source.data))
                yield

        run_simulation(mod, {"sys": [generator(), monitor()]}, {"sys": 10, "cpu": 10})
        return (out, data) if rows else out

    def check(self, mod, coeff_loads):
        flags = self.output_flags(mod, coeff_loads)
        self.assertGreater(len(flags), 0)
        self.assertEqual([i for i, f in enumerate(flags) if f], [0])

    def testWidth(self):
        self.check(ScalerWidth(), load_4upto5)

    def testHeight(self):
        self.check(ScaleHeight(line_length=self.line_length), load_4upto5)

    def testScaler(self):
        self.check(Scaler(line_length=self.line_length),
                   lambda s: load_4upto5(s.height) + load_4upto5(s.width))

    def testScalerDropsPixelsBeforeFirst(self):
        # Pixels ahead of the frame's first must not shift the output lines.
        flags, rows = self.output_flags(
            Scaler(line_length=self.line_length),
            lambda s: load_4upto5(s.height) + load_4upto5(s.width),
            stale=5, rows=True)
        self.assertEqual([i for i, f in enumerate(flags) if f], [0])
        clean, clean_rows = self.output_flags(
            Scaler(line_length=self.line_length),
            lambda s: load_4upto5(s.height) + load_4upto5(s.width), rows=True)
        self.assertEqual(rows, clean_rows)
