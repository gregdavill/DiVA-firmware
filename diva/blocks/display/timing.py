"""Video timing parameters and a clock-enabled timing generator."""

from dataclasses import dataclass

from amaranth import *
from amaranth.lib import data, wiring
from amaranth.lib.wiring import In, Out


__all__ = ["VideoTiming", "VIDEO_720P60", "VIDEO_480P60", "VIDEO_800X600P60", "VIDEO_MODES",
           "PixelLayout", "RasterParams", "RasterInfo", "TimingGenerator"]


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
# VESA DMT 800x600 at 60 Hz (the original DiVA firmware's output).
VIDEO_800X600P60 = VideoTiming("800x600p60", 40e6,
                               800, 40, 128, 88,
                               600, 1, 4, 23)
# CEA-861 VIC 1 (useful for bring-up at a lower bit rate).
VIDEO_480P60 = VideoTiming("640x480p60", 25.175e6,
                           640, 16, 96, 48,
                           480, 10, 2, 33,
                           h_sync_pos=False, v_sync_pos=False)


# Rasters the firmware can switch to at run time (RasterParams), at their pixel clocks. The
# 720p rates at 74.25 MHz differ only in the line's length (horizontal front porch).
def _720p(name, front, clock=74.25e6):
    return VideoTiming(name, clock, 1280, front, 40, 220, 720, 5, 5, 20)


VIDEO_MODES = {
    "720p60": VIDEO_720P60,                         # CEA VIC 4
    "720p50": _720p("1280x720p50", 440),            # CEA VIC 19
    "720p30": _720p("1280x720p30", 1760),           # CEA VIC 62
    "720p25": _720p("1280x720p25", 2420),           # CEA VIC 61
    "720p24": _720p("1280x720p24", 2585),           # SMPTE 296M (4125 a line, 74.25 MHz)
    "720p24-cea": _720p("1280x720p24", 1760, 59.4e6),   # CEA VIC 60 (59.4 MHz)
    "800x600p60": VIDEO_800X600P60,
    "1080p30": VideoTiming("1920x1080p30", 74.25e6, 1920, 88, 44, 148, 1080, 4, 5, 36),    # VIC 34
    "1080p24": VideoTiming("1920x1080p24", 74.25e6, 1920, 638, 44, 148, 1080, 4, 5, 36),   # VIC 32
}


def RasterParams():
    """A raster's timing, for `TimingGenerator.params` (pixels and lines; positive syncs)."""
    return data.StructLayout({
        "h_active": 13, "h_front": 13, "h_sync": 13, "h_back": 13,
        "v_active": 11, "v_front": 11, "v_sync": 11, "v_back": 11,
        "h_pos": 1, "v_pos": 1,
    })


def raster_params(timing):
    """`timing` (a VideoTiming) as a RasterParams constant's fields."""
    return {f: getattr(timing, f) for f in ("h_active", "h_front", "h_sync", "h_back",
                                           "v_active", "v_front", "v_sync", "v_back")} | {
        "h_pos": int(timing.h_sync_pos), "v_pos": int(timing.v_sync_pos)}


def RasterInfo():
    """The raster in force, for the blocks that draw into it."""
    return data.StructLayout({"h_active": 13, "v_active": 11, "h_total": 13, "v_total": 11})


def PixelLayout(coord_width=13):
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

    The raster is ``timing`` from reset, and can change at run time: set ``params`` (held, in
    this domain), then flip ``commit``; they are taken at the end of the frame in progress, so
    a frame is never cut short or run on. ``raster`` is the raster in force.
    """
    def __init__(self, timing):
        self.timing = timing
        super().__init__({
            "ce":     In(1),
            "out":    Out(PixelLayout()),
            "params": In(RasterParams(), init=raster_params(timing)),
            "commit": In(1),                 # a toggle
            "raster": Out(RasterInfo(), init={
                "h_active": timing.h_active, "v_active": timing.v_active,
                "h_total": timing.h_total, "v_total": timing.v_total}),
        })

    def elaborate(self, platform):
        m = Module()
        t = self.timing

        # The raster in force, and the marks derived from it (registered: they settle a few
        # cycles after a change, long before the first is needed, at the end of a line).
        cur = Signal(RasterParams(), init=raster_params(t))
        h = Signal(13)
        v = Signal(11)
        mark = lambda name, width, value: Signal(width, name=name, init=value)
        h_total = mark("h_total", 13, t.h_total)
        v_total = mark("v_total", 11, t.v_total)
        # Each mark is held as (value - 1): the count it follows, so its flag is registered
        # the step before (see _registered_marks).
        h_vals = {
            "wrap":       mark("h_wrap", 13, t.h_total - 2),
            "de_end":     mark("h_de_end", 13, t.h_active - 2),
            "sync_start": mark("h_sync_start", 13, t.h_active + t.h_front - 2),
            "sync_end":   mark("h_sync_end", 13, t.h_active + t.h_front + t.h_sync - 2),
        }
        v_vals = {
            "wrap":       mark("v_wrap", 11, t.v_total - 2),
            "de_end":     mark("v_de_end", 11, t.v_active - 2),
        }
        v_sync_at = mark("v_sync_at", 11, (t.v_active + t.v_front) % t.v_total)
        v_sync_end_at = mark("v_sync_end_at", 11, (t.v_active + t.v_front + t.v_sync) % t.v_total)
        # One two-input add per stage: these settle over a few cycles after a change (at a
        # frame's end), long before the first mark is needed, and keep the adds short.
        p = cur
        h_a = Signal(13, init=t.h_active + t.h_front)
        h_as = Signal(13, init=t.h_active + t.h_front + t.h_sync)
        v_a = Signal(11, init=t.v_active + t.v_front)
        v_as = Signal(11, init=t.v_active + t.v_front + t.v_sync)
        m.d.sync += [
            h_a.eq(p.h_active + p.h_front),
            h_as.eq(h_a + p.h_sync),
            h_total.eq(h_as + p.h_back),
            v_a.eq(p.v_active + p.v_front),
            v_as.eq(v_a + p.v_sync),
            v_total.eq(v_as + p.v_back),
            h_vals["wrap"].eq(h_total - 2),
            h_vals["de_end"].eq(p.h_active - 2),
            h_vals["sync_start"].eq(h_a - 2),
            h_vals["sync_end"].eq(h_as - 2),
            v_vals["wrap"].eq(v_total - 2),
            v_vals["de_end"].eq(p.v_active - 2),
            v_sync_at.eq(v_a),
            v_sync_end_at.eq(Mux(v_as == v_total, 0, v_as)),
            self.raster.h_active.eq(p.h_active), self.raster.v_active.eq(p.v_active),
            self.raster.h_total.eq(h_total), self.raster.v_total.eq(v_total),
        ]

        h_at = _registered_marks(m, h, h_total, h_vals, advance=self.ce)
        v_advance = self.ce & h_at["wrap"]
        v_at = _registered_marks(m, v, v_total, v_vals, advance=v_advance)

        # A commit is taken at the end of the frame: the cycle the count wraps to (0, 0).
        commit_prev = Signal()
        pending = Signal()
        m.d.sync += commit_prev.eq(self.commit)
        with m.If(self.commit != commit_prev):
            m.d.sync += pending.eq(1)
        with m.If(v_advance & v_at["wrap"] & pending):
            m.d.sync += [cur.eq(self.params), pending.eq(0)]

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
                m.d.sync += hs.eq(cur.h_pos)
            with m.If(h_at["sync_end"]):
                m.d.sync += hs.eq(~cur.h_pos)

        # The line count and vertical blanking change at the start of a line; vsync changes on
        # the leading edge of hsync, as CEA-861 and VESA place it. `v` holds
        # for the whole line, so a compare registered from it is ready long before hsync.
        v_sync_first = Signal()
        v_sync_after = Signal()
        m.d.sync += [
            v_sync_first.eq(v == v_sync_at),
            v_sync_after.eq(v == v_sync_end_at),
        ]
        with m.If(v_advance):
            m.d.sync += v.eq(Mux(v_at["wrap"], 0, v + 1))
            with m.If(v_at["de_end"]):
                m.d.sync += v_de.eq(0)
            with m.If(v_at["wrap"]):
                m.d.sync += v_de.eq(1)
        with m.If(self.ce & h_at["sync_start"]):
            with m.If(v_sync_first):
                m.d.sync += vs.eq(cur.v_pos)
            with m.If(v_sync_after):
                m.d.sync += vs.eq(~cur.v_pos)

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
    ``advance`` is set, computed one step ahead so the compare is not in series with its use.
    ``marks`` are held signals of (value - 1) -- the count each flag follows."""
    flags = {}
    for name, before in marks.items():
        flag = flags[name] = Signal(name=f"{count.name}_at_{name}", init=before.init == -1)
        with m.If(advance):
            m.d.sync += flag.eq(count == before)
    return flags
