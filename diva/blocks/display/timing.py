"""Video timing parameters and a clock-enabled timing generator."""

from dataclasses import dataclass

from amaranth import *
from amaranth.lib import data, wiring
from amaranth.lib.wiring import In, Out


__all__ = ["VideoTiming", "VIDEO_720P60", "VIDEO_480P60", "PixelLayout", "TimingGenerator"]


@dataclass(frozen=True)
class VideoTiming:
    name:        str
    pixel_clock: float
    h_active:    int
    h_front:     int
    h_sync:      int
    h_back:      int
    v_active:    int
    v_front:     int
    v_sync:      int
    v_back:      int
    h_sync_pos:  bool = True
    v_sync_pos:  bool = True

    @property
    def h_total(self):
        return self.h_active + self.h_front + self.h_sync + self.h_back

    @property
    def v_total(self):
        return self.v_active + self.v_front + self.v_sync + self.v_back

    @property
    def refresh(self):
        return self.pixel_clock / (self.h_total * self.v_total)


# CEA-861 VIC 4.
VIDEO_720P60 = VideoTiming("1280x720p60", 74.25e6,
                           1280, 110, 40, 220,
                           720, 5, 5, 20)
# CEA-861 VIC 1 (useful for bring-up at a lower bit rate).
VIDEO_480P60 = VideoTiming("640x480p60", 25.175e6,
                           640, 16, 96, 48,
                           480, 10, 2, 33,
                           h_sync_pos=False, v_sync_pos=False)


def PixelLayout(coord_width=12):
    """Pixel stream. ``valid`` strobes for one cycle per pixel; other fields hold until the next."""
    return data.StructLayout({
        "valid": 1,
        "de":    1,
        "hsync": 1,
        "vsync": 1,
        "x":     coord_width,
        "y":     coord_width,
        "r":     8,
        "g":     8,
        "b":     8,
    })


class TimingGenerator(wiring.Component):
    """Raster timing generator advancing one pixel per ``ce``.

    Every output is a register. Each region boundary is detected with an equality compare on the
    current count (rather than a magnitude compare on the next count), which keeps the logic
    depth at a couple of LUTs for fast clock domains. ``r``/``g``/``b`` are left at zero.
    """
    def __init__(self, timing):
        self.timing = timing
        super().__init__({
            "ce":  In(1),
            "out": Out(PixelLayout()),
        })

    def elaborate(self, platform):
        m = Module()
        t = self.timing

        h = Signal(range(t.h_total))
        v = Signal(range(t.v_total))

        h_marks = {
            "wrap":       t.h_total - 1,
            "de_end":     t.h_active - 1,
            "sync_start": t.h_active + t.h_front - 1,
            "sync_end":   t.h_active + t.h_front + t.h_sync - 1,
        }
        v_marks = {
            "wrap":       t.v_total - 1,
            "de_end":     t.v_active - 1,
        }
        h_at = _registered_marks(m, h, t.h_total, h_marks, advance=self.ce)
        v_advance = self.ce & h_at["wrap"]
        v_at = _registered_marks(m, v, t.v_total, v_marks, advance=v_advance)

        h_de = Signal(init=1)
        v_de = Signal(init=1)
        hs = Signal(init=not t.h_sync_pos)
        vs = Signal(init=not t.v_sync_pos)

        with m.If(self.ce):
            m.d.sync += h.eq(Mux(h_at["wrap"], 0, h + 1))
            with m.If(h_at["de_end"]):
                m.d.sync += h_de.eq(0)
            with m.If(h_at["wrap"]):
                m.d.sync += h_de.eq(1)
            with m.If(h_at["sync_start"]):
                m.d.sync += hs.eq(t.h_sync_pos)
            with m.If(h_at["sync_end"]):
                m.d.sync += hs.eq(not t.h_sync_pos)

        # The line count and vertical blanking change at the start of a line; vsync changes on
        # the leading edge of hsync, as CEA-861 and VESA place it. `v` holds
        # for the whole line, so a compare registered from it is ready long before hsync.
        v_sync_first = Signal()
        v_sync_after = Signal()
        m.d.sync += [
            v_sync_first.eq(v == (t.v_active + t.v_front) % t.v_total),
            v_sync_after.eq(v == (t.v_active + t.v_front + t.v_sync) % t.v_total),
        ]
        with m.If(v_advance):
            m.d.sync += v.eq(Mux(v_at["wrap"], 0, v + 1))
            with m.If(v_at["de_end"]):
                m.d.sync += v_de.eq(0)
            with m.If(v_at["wrap"]):
                m.d.sync += v_de.eq(1)
        with m.If(self.ce & h_at["sync_start"]):
            with m.If(v_sync_first):
                m.d.sync += vs.eq(t.v_sync_pos)
            with m.If(v_sync_after):
                m.d.sync += vs.eq(not t.v_sync_pos)

        # The registers above hold the state of the pixel emitted in the cycle after ce.
        m.d.sync += self.out.valid.eq(self.ce)
        m.d.comb += [
            self.out.de.eq(h_de & v_de),
            self.out.hsync.eq(hs),
            self.out.vsync.eq(vs),
            self.out.x.eq(h),
            self.out.y.eq(v),
        ]
        return m


def _registered_marks(m, count, total, marks, *, advance):
    """Registered ``count == value`` flags for a counter that steps by one (mod ``total``) when
    ``advance`` is set, computed one step ahead so the compare is not in series with its use."""
    flags = {}
    for name, value in marks.items():
        flag = flags[name] = Signal(name=f"{count.name}_at_{name}", init=value == 0)
        with m.If(advance):
            m.d.sync += flag.eq(count == (value - 1) % total)
    return flags
