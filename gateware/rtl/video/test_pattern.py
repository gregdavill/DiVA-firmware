# This file is Copyright (c) 2026 Gregory Davill <greg.davill@gmail.com>
# License: BSD

"""Test pattern source for debugging the video pipeline.

Replaces camera pixels with a pattern computed from each pixel's position in the
frame. Position is taken from the stream itself: x and y restart on `first`, so the
pattern lands on the frame the way the rest of the pipeline sees it, and any pixel
lost, repeated or shifted downstream shows up in the output.

Modes (the `mode` CSR):
    0  off: camera pixels pass through
    1  horizontal grey ramp, linear in x (0..254)
    2  vertical grey ramp, linear in y (0..255)
    3  alignment grid: grey field, black 2 pixel border, white 2 pixel lines every 64
       pixels, a white 32x32 block in the top-left corner and a 32x32 box that moves
       4 pixels per frame along row 240
    4  exact position: r = x[7:0], g = y[7:0], b = {frame[3:0], y[9:8], x[9:8]}

1-3 are grey (r = g = b), so they survive capture in YUV. 1 and 2 are linear, so
the scaler reproduces them up to rounding.
"""

from migen import *
from migen.genlib.cdc import MultiReg

from litex.soc.interconnect.csr import AutoCSR, CSRStorage


class TestPattern(Module, AutoCSR):
    """`valid`/`first` follow the stream the pattern is placed into. `data` is the
    camera pixel in, and `source_data` the pixel out ({b, g, r}, 8 bits each).

    Runs in the "pattern" clock domain; the CSR is in sys.
    """
    def __init__(self, width=640, height=512):
        self.mode = CSRStorage(3, description="Test pattern, 0 = off. See rtl/video/test_pattern.py.")

        self.valid = Signal()
        self.first = Signal()
        self.data = Signal(24)
        self.source_data = Signal(24)

        # # #

        mode = Signal(3)
        self.specials += MultiReg(self.mode.storage, mode, "pattern")

        # Position of the current pixel. x_n/y_n hold the position of the next one.
        # 10 bits so the mode 4 fields sit at fixed bit positions for any frame size.
        assert width <= 1024 and height <= 1024
        x_n = Signal(10)
        y_n = Signal(10)
        frame = Signal(8)
        x = Signal(10)
        y = Signal(10)
        self.comb += [
            If(self.first,
                x.eq(0), y.eq(0),
            ).Else(
                x.eq(x_n), y.eq(y_n),
            )
        ]
        self.sync.pattern += [
            If(self.valid,
                If(x == width - 1,
                    x_n.eq(0),
                    y_n.eq(y + 1),
                ).Else(
                    x_n.eq(x + 1),
                    y_n.eq(y),
                ),
                If(self.first, frame.eq(frame + 1)),
            )
        ]

        def grey(v):
            return Cat(v, v, v)

        # 1: horizontal ramp, x * 102 / 256 = 0..254. Shifts and adds: the device has
        # no multiplier to spare.
        h_ramp_full = Signal(17)
        self.comb += h_ramp_full.eq((x << 6) + (x << 5) + (x << 2) + (x << 1))
        h_ramp = Signal(8)
        self.comb += h_ramp.eq(h_ramp_full[8:16])

        # 3: alignment grid
        box_x = Signal(max=width)
        self.sync.pattern += If(self.valid & self.first,
            If(box_x >= width - 32 - 4, box_x.eq(0)).Else(box_x.eq(box_x + 4)))
        grid = Signal(8)
        self.comb += [
            If((x < 2) | (x >= width - 2) | (y < 2) | (y >= height - 2),
                grid.eq(0x00),
            ).Elif((x < 32) & (y < 32),
                grid.eq(0xff),
            ).Elif((x >= box_x) & (x < box_x + 32) & (y >= 240) & (y < 272),
                grid.eq(0xff),
            ).Elif((x[0:6] < 2) | (y[0:6] < 2),
                grid.eq(0xe0),
            ).Else(
                grid.eq(0x60),
            )
        ]

        self.comb += Case(mode, {
            1: self.source_data.eq(grey(h_ramp)),
            2: self.source_data.eq(grey(y[1:9])),
            3: self.source_data.eq(grey(grid)),
            4: self.source_data.eq(Cat(x[0:8], y[0:8], x[8:10], y[8:10], frame[0:4])),
            "default": self.source_data.eq(self.data),
        })


## Unit tests
import unittest


class TestTestPattern(unittest.TestCase):
    width, height = 8, 4

    def run_pattern(self, mode, frames=2, gap=0):
        """Stream `frames` frames, `gap` idle cycles after each pixel, and return
        the pattern pixel of every valid cycle."""
        dut = TestPattern(width=self.width, height=self.height)
        seen = []

        def generator():
            yield dut.mode.storage.eq(mode)
            yield dut.data.eq(0x123456)
            for _ in range(4):
                yield
            for f in range(frames):
                for i in range(self.width * self.height):
                    yield dut.valid.eq(1)
                    yield dut.first.eq(i == 0)
                    yield
                    yield dut.valid.eq(0)
                    for _ in range(gap):
                        yield
            yield dut.valid.eq(0)

        def monitor():
            n = self.width * self.height * frames * (gap + 2) + 20
            for _ in range(n):
                if (yield dut.valid):
                    seen.append((yield dut.source_data))
                yield

        run_simulation(dut, {"pattern": [generator(), monitor()]},
                       clocks={"sys": 10, "pattern": 10})
        return seen

    def positions(self, **kw):
        return [(d & 0xff, (d >> 8) & 0xff) for d in self.run_pattern(4, **kw)]

    def expected(self, frames=2):
        return [(i % self.width, i // self.width) for i in range(self.width * self.height)] * frames

    def testPositions(self):
        self.assertEqual(self.positions(), self.expected())

    def testPositionsWithGaps(self):
        self.assertEqual(self.positions(gap=3), self.expected())

    def testOffPassesCamera(self):
        self.assertEqual(set(self.run_pattern(0)), {0x123456})

    def testHorizontalRampIsGrey(self):
        for d in self.run_pattern(1, frames=1):
            self.assertEqual(d & 0xff, (d >> 8) & 0xff)
            self.assertEqual(d & 0xff, (d >> 16) & 0xff)

    def testHorizontalRamp(self):
        out = self.run_pattern(1, frames=1)
        self.assertEqual([d & 0xff for d in out[:self.width]],
                         [(x * 102) >> 8 for x in range(self.width)])
