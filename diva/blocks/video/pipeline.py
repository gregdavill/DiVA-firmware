"""The whole video path: camera (or pattern) → HyperRAM frame buffers → tone map → raster.

Domains: `sync` (the control registers), `boson` (the camera's clock), `hr` (the memory's),
`sclk` (the pixel stream's, 2.5× the pixel clock). Crossings: the camera's pixels through an
async FIFO into `hr`; grey pixels through the compositor's line buffer (filled in `hr`, read
in `sclk`, with Gray-coded line counts between); the display's frame request as a toggle
into `hr`. The settings are quasi-static and pass through plain synchronisers
(change them with the pipeline disabled, or accept a frame of nonsense); the counters come
back the same way, so a read can tear while one changes.

Frame buffers: three of `FRAME_STRIDE` words from `FRAME_BASE` (word addresses in the
HyperRAM), the memory's last 3 MiB; the overlay's planes, 2 MiB each (1920 x 1080), are below
them, and the CPU's data has the first MiB.

The overlay: an indexed image (a byte a pixel, `ov_width` × `ov_height` packed, the first
pixel in a word's low byte) in one of two planes of `OVERLAY_STRIDE` words from
`OVERLAY_BASE` (`ov_buffer` chooses, taken at the start of a frame), drawn at
(`ov_x0`, `ov_y0`) through a 256-entry ARGB palette over the picture and the bars.
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.memory import Memory
from amaranth.lib.cdc import FFSynchronizer
from amaranth.lib.fifo import AsyncFIFO, SyncFIFOBuffered
from amaranth.lib.wiring import In, Out

from diva.blocks.display.timing import PixelLayout, RasterInfo

from .boson import BosonRx
from .scaler import ScaledCompositor
from .display import ToneMap, Compositor
from .histogram import Histogram
from .blitter import Blitter
from .framebuffer import BufferManager, FrameWriter, FrameReader, Unpack, _bus
from .monitor import FrameMonitor
from .pattern import RawPattern
from .stream import RawPixel, GreyPixel

__all__ = ["VideoControl", "VideoPipeline", "FRAME_BASE", "FRAME_STRIDE", "OVERLAY_BASE",
           "OVERLAY_STRIDE", "OVERLAY_MAX_WIDTH"]

FRAME_BASE = 0x140000
FRAME_STRIDE = 0x40000
OVERLAY_BASE = 0x040000
OVERLAY_STRIDE = 0x80000
OVERLAY_MAX_WIDTH = 1920
OVERLAY_MAX_PIXELS = 1920 * 1080
BURST = 128   # the controller's longest (tCSM); bursts are watermarked at this
MAX_PIXELS = 640 * 512

_SETTINGS = {
    "enable": 1, "source": 1, "pattern_mode": 2, "bars": 1,
    "out_w": 12, "out_h": 11, "h_start": 28, "h_step": 20, "v_start": 28, "v_step": 20,
    "smooth": 1, "skip_lines": 11,
    "width": 11, "height": 11, "x0": 12, "y0": 12,
    "frame_cycles": 32, "lo": 16, "gain": 16,
    "lut_we": 1, "lut_addr": 10, "lut_data": 8, "tone_commit": 1, "tone_swap": 1,
    "pal_we": 1, "pal_addr": 8, "pal_data": 24,
    "hist_lo": 16, "hist_shift": 4, "hist_addr": 8,
    "ov_enable": 1, "ov_buffer": 1, "ov_width": 11, "ov_height": 11, "ov_x0": 12, "ov_y0": 12,
    "ov_pal_we": 1, "ov_pal_addr": 8, "ov_pal_data": 32,
    "blit_start": 1, "blit_head": 23,
    "telem_rows": 2, "telem_addr": 11, "drop_repeats": 1,
}
_COUNTERS = [
    "ingest_good", "ingest_bad", "written", "dropped", "read_frames", "abandoned",
    "shown", "late", "restarts", "boson_frames", "boson_overflow", "boson_short",
    "boson_long", "hist_frames", "hist_missed", "hist_min", "hist_max",
    "ov_frames", "ov_late", "blit_count", "skipped", "repeated", "port_repeats",
    "boson_fresh", "boson_hash_lo", "boson_hash_hi",
]


class VideoControl(wiring.Signature):
    """From the register file's side: settings out, counters in. `lut_we` / `pal_we` are
    one-cycle write strobes (in `sync`) for the tone and palette LUTs."""
    def __init__(self):
        members = {name: Out(width) for name, width in _SETTINGS.items()}
        members.update({name: In(16) for name in _COUNTERS})
        members["hist_count"] = In(Histogram.COUNT_BITS)    # in `sync`, from hist_addr
        members["hist_max_at"] = In(Histogram.INDEX_BITS)
        members["frame_shown"] = In(2)      # the frame buffer the display is reading
        members["tone_pending"] = In(1)
        members["tone_bank"] = In(1)
        # Events, a pulse each in `sync`: the display's vertical blanking starts (the frame
        # requests: settings written after it are taken at the next); the blitter's chain has
        # finished; a camera frame's histogram is complete.
        members["frame_event"] = In(1)
        members["blit_event"] = In(1)
        members["hist_event"] = In(1)
        members["blit_busy"] = In(1)
        members["blit_error"] = In(1)
        members["telem_data"] = In(16)   # in `sync`, from telem_addr (a cycle behind)
        members["ov_shown"] = In(1)      # the overlay buffer the reader took last
        super().__init__(members)


class VideoPipeline(wiring.Component):
    def __init__(self, timing):
        self.timing = timing
        super().__init__({
            "ctrl":       In(VideoControl()),
            "write_bus":  Out(_bus(21)),
            "read_bus":   Out(_bus(21)),
            "overlay_bus": Out(_bus(21)),
            "blit_bus":   Out(_bus(21)),
            # Camera pins (in `boson`).
            "cam_data":   In(16),
            "cam_vsync":  In(1),
            "cam_valid":  In(1),
            # The raster (in `sclk`).
            "raster_i":   In(PixelLayout()),
            "raster_o":   Out(PixelLayout()),
            "raster":     In(RasterInfo(), init={"h_active": timing.h_active,
                                                 "v_active": timing.v_active,
                                                 "h_total": timing.h_total,
                                                 "v_total": timing.v_total}),
        })

    def elaborate(self, platform):
        m = Module()
        c = self.ctrl

        def sync_to(domain, value, name):
            out = Signal.like(value, name=f"{name}_{domain}")
            m.submodules[f"sync_{name}_{domain}"] = FFSynchronizer(value, out, o_domain=domain)
            return out

        total = Signal(range(MAX_PIXELS + 1))
        m.d.sync += total.eq(c.width * c.height)
        # The display reads from line `skip_lines` on (the lines above it are cropped off).
        skipped = Signal(range(MAX_PIXELS + 1))
        skip = Signal(range(MAX_PIXELS + 1))
        m.d.sync += [skipped.eq(Mux(c.skip_lines < c.height, c.skip_lines, 0) * c.width),
                     skip.eq(skipped)]
        hr = {n: sync_to("hr", v, n) for n, v in (
            ("enable", c.enable), ("source", c.source), ("mode", c.pattern_mode),
            ("width", c.width), ("height", c.height), ("total", total), ("skip", skip),
            ("frame_cycles", c.frame_cycles), ("lo", c.lo), ("gain", c.gain),
            ("hist_lo", c.hist_lo), ("hist_shift", c.hist_shift))}
        cam = {n: sync_to("boson", v, n) for n, v in (("width", c.width), ("height", c.height),
                                                     ("telem_rows", c.telem_rows),
                                                     ("drop_repeats", c.drop_repeats))}
        px = {n: sync_to("sclk", v, n) for n, v in (
            ("enable", c.enable), ("width", c.width), ("height", c.height),
            ("x0", c.x0), ("y0", c.y0), ("bars", c.bars),
            ("out_w", c.out_w), ("out_h", c.out_h), ("h_start", c.h_start),
            ("h_step", c.h_step), ("smooth", c.smooth),
            ("ov_enable", c.ov_enable), ("ov_width", c.ov_width), ("ov_height", c.ov_height),
            ("ov_x0", c.ov_x0), ("ov_y0", c.ov_y0))}
        ov_total = Signal(range(OVERLAY_MAX_PIXELS + 1))
        m.d.sync += ov_total.eq(c.ov_width * c.ov_height)
        hr.update({n: sync_to("hr", v, n) for n, v in (
            ("ov_enable", c.ov_enable), ("ov_buffer", c.ov_buffer), ("ov_width", c.ov_width),
            ("ov_height", c.ov_height), ("ov_total", ov_total))})

        # --- Sources -------------------------------------------------------------------
        m.submodules.boson = boson = DomainRenamer("boson")(BosonRx(max_pixels=MAX_PIXELS))
        m.d.comb += [boson.data.eq(self.cam_data), boson.vsync.eq(self.cam_vsync),
                     boson.valid.eq(self.cam_valid),
                     boson.width.eq(cam["width"]), boson.height.eq(cam["height"]),
                     boson.telem_rows.eq(cam["telem_rows"]),
                     boson.drop_repeats.eq(cam["drop_repeats"])]
        # The camera's telemetry rows, for the CPU.
        m.submodules.telem = telem = Memory(shape=16, depth=2048, init=[])
        tw = telem.write_port(domain="boson")
        tr = telem.read_port(domain="sync")
        m.d.comb += [tw.en.eq(boson.telem_we), tw.addr.eq(boson.telem_addr),
                     tw.data.eq(boson.telem_data), tr.addr.eq(c.telem_addr),
                     c.telem_data.eq(tr.data)]
        m.submodules.cam_fifo = cam_fifo = AsyncFIFO(width=18, depth=512,
                                                     w_domain="boson", r_domain="hr")
        m.d.comb += [cam_fifo.w_en.eq(boson.o.valid), cam_fifo.w_data.eq(boson.o.payload),
                     boson.o.ready.eq(cam_fifo.w_rdy)]

        m.submodules.pattern = pattern = DomainRenamer("hr")(RawPattern())
        m.d.comb += [pattern.enable.eq(hr["enable"] & ~hr["source"]), pattern.mode.eq(hr["mode"]),
                     pattern.width.eq(hr["width"]), pattern.height.eq(hr["height"]),
                     pattern.frame_cycles.eq(hr["frame_cycles"]), pattern.pixel_cycles.eq(2)]

        # --- Into the frame buffers ------------------------------------------------------
        m.submodules.writer = writer = DomainRenamer("hr")(FrameWriter(
            burst=BURST, base=FRAME_BASE, stride=FRAME_STRIDE, max_pixels=MAX_PIXELS))
        m.submodules.manager = manager = DomainRenamer("hr")(BufferManager())
        m.submodules.ingest = ingest = DomainRenamer("hr")(FrameMonitor(max_pixels=MAX_PIXELS))
        wi = writer.i
        with m.If(hr["source"]):
            m.d.comb += [wi.valid.eq(cam_fifo.r_rdy), wi.payload.eq(cam_fifo.r_data),
                         cam_fifo.r_en.eq(wi.ready), pattern.o.ready.eq(1)]
        with m.Else():
            m.d.comb += [wi.valid.eq(pattern.o.valid), wi.payload.eq(pattern.o.payload),
                         pattern.o.ready.eq(wi.ready), cam_fifo.r_en.eq(1)]
        m.d.comb += [
            writer.total.eq(hr["total"]), writer.enable.eq(hr["enable"]),
            writer.buffer.eq(manager.fill), manager.commit.eq(writer.commit),
            ingest.valid.eq(wi.valid), ingest.ready.eq(wi.ready),
            ingest.first.eq(wi.payload.first), ingest.last.eq(wi.payload.last),
            ingest.total.eq(hr["total"]),
        ]
        wiring.connect(m, wiring.flipped(self.write_bus), writer.bus)

        # The histogram of what is captured, for the CPU's range scaling and equalisation.
        m.submodules.hist = hist = DomainRenamer({"sync": "hr", "cpu": "sync"})(Histogram())
        m.d.comb += [
            hist.valid.eq(wi.valid & wi.ready), hist.value.eq(wi.payload.value),
            hist.first.eq(wi.payload.first), hist.last.eq(wi.payload.last),
            hist.lo.eq(hr["hist_lo"]), hist.shift.eq(hr["hist_shift"]),
            hist.cpu_addr.eq(c.hist_addr), c.hist_count.eq(hist.cpu_count),
        ]

        # --- Out of them ---------------------------------------------------------------
        m.submodules.reader = reader = DomainRenamer("hr")(FrameReader(
            burst=BURST, base=FRAME_BASE, stride=FRAME_STRIDE, max_pixels=MAX_PIXELS))
        wiring.connect(m, wiring.flipped(self.read_bus), reader.bus)
        m.submodules.words = words = DomainRenamer("hr")(SyncFIFOBuffered(width=34, depth=256))
        m.submodules.unpack = unpack = DomainRenamer("hr")(Unpack(max_pixels=MAX_PIXELS))
        m.submodules.tone = tone = DomainRenamer({"sync": "hr", "cpu": "sync"})(
            ToneMap(lut_domain="cpu"))
        m.submodules.grey_fifo = grey = DomainRenamer("hr")(SyncFIFOBuffered(width=10, depth=16))
        # A register between the word FIFO's RAM and Unpack's handshake (timing).
        w_valid, w_data = Signal(), Signal(34)
        m.d.comb += [words.r_en.eq(~w_valid | unpack.i.ready),
                     unpack.i.valid.eq(w_valid), unpack.i.payload.eq(w_data)]
        with m.If(words.r_en):
            m.d.hr += [w_valid.eq(words.r_rdy), w_data.eq(words.r_data)]
        m.d.comb += [
            reader.total.eq(hr["total"]), reader.skip.eq(hr["skip"] >> 1),
            reader.buffer.eq(manager.display),
            reader.have.eq(manager.have), manager.take.eq(reader.take),
            words.w_en.eq(reader.o.valid), words.w_data.eq(reader.o.payload.as_value()),
            reader.space.eq(words.depth - words.level),
            unpack.total.eq(hr["total"] - hr["skip"]),
            tone.i.valid.eq(unpack.o.valid), tone.i.payload.eq(unpack.o.payload),
            unpack.o.ready.eq(tone.i.ready),
            tone.lo.eq(hr["lo"]), tone.gain.eq(hr["gain"]),
            tone.lut_we.eq(c.lut_we), tone.lut_addr.eq(c.lut_addr), tone.lut_data.eq(c.lut_data),
            tone.commit.eq(c.tone_commit), tone.swap.eq(c.tone_swap),
            c.tone_pending.eq(tone.pending), c.tone_bank.eq(tone.bank),
            grey.w_en.eq(tone.o_valid), grey.w_data.eq(tone.o_data),
            tone.space.eq(grey.depth - grey.level),
        ]

        # --- Into the raster ------------------------------------------------------------
        m.submodules.compositor = comp = DomainRenamer({"sync": "sclk", "cpu": "sync",
                                                        "fill": "hr"})(
            ScaledCompositor(self.timing, palette_domain="cpu", fill_domain="fill"))
        hr.update({n: sync_to("hr", v, n) for n, v in (
            ("out_h", c.out_h), ("v_start", c.v_start), ("v_step", c.v_step),
            ("smooth", c.smooth),
            ("skip_lines", Mux(c.skip_lines < c.height, c.skip_lines, 0)))})
        m.d.comb += [
            comp.g.valid.eq(grey.r_rdy), comp.g.payload.eq(grey.r_data),
            grey.r_en.eq(comp.g.ready),
            comp.i.eq(self.raster_i), comp.raster.eq(self.raster),
            # Around the picture: the raster's colour (the bars), or black.
            comp.i.r.eq(Mux(px["bars"], self.raster_i.r, 0)),
            comp.i.g.eq(Mux(px["bars"], self.raster_i.g, 0)),
            comp.i.b.eq(Mux(px["bars"], self.raster_i.b, 0)),
            comp.enable.eq(px["enable"]), comp.x0.eq(px["x0"]), comp.y0.eq(px["y0"]),
            comp.out_w.eq(px["out_w"]), comp.out_h.eq(px["out_h"]),
            comp.h_start.eq(px["h_start"]), comp.h_step.eq(px["h_step"]),
            comp.smooth.eq(px["smooth"]),
            comp.fill_width.eq(hr["width"]), comp.fill_height.eq(hr["height"]),
            comp.fill_out_h.eq(hr["out_h"]), comp.v_start.eq(hr["v_start"]),
            comp.fill_first.eq(hr["skip_lines"]),
            comp.v_step.eq(hr["v_step"]), comp.fill_smooth.eq(hr["smooth"]),
            comp.fill_start.eq(reader.request),
            comp.pal_we.eq(c.pal_we), comp.pal_addr.eq(c.pal_addr), comp.pal_data.eq(c.pal_data),
        ]
        # The frame request, sclk → hr, as a toggle.
        req_toggle = Signal()
        with m.If(comp.request):
            m.d.sclk += req_toggle.eq(~req_toggle)
        req_hr = sync_to("hr", req_toggle, "request")
        req_prev = Signal()
        m.d.hr += req_prev.eq(req_hr)
        m.d.comb += reader.request.eq(req_hr ^ req_prev)

        # --- The overlay -----------------------------------------------------------------
        m.submodules.ov_reader = ov_reader = DomainRenamer("hr")(FrameReader(
            burst=BURST, base=OVERLAY_BASE, stride=OVERLAY_STRIDE,
            max_pixels=OVERLAY_MAX_PIXELS, pixel_bits=8))
        wiring.connect(m, wiring.flipped(self.overlay_bus), ov_reader.bus)
        m.submodules.ov_words = ov_words = DomainRenamer("hr")(
            SyncFIFOBuffered(width=34, depth=256))
        m.submodules.ov_unpack = ov_unpack = DomainRenamer("hr")(Unpack(
            max_pixels=OVERLAY_MAX_PIXELS, pixel_bits=8))
        m.submodules.ov_fifo = ov_fifo = DomainRenamer("hr")(SyncFIFOBuffered(width=10, depth=16))
        ov_valid, ov_data = Signal(), Signal(34)
        m.d.comb += [ov_words.r_en.eq(~ov_valid | ov_unpack.i.ready),
                     ov_unpack.i.valid.eq(ov_valid), ov_unpack.i.payload.eq(ov_data)]
        with m.If(ov_words.r_en):
            m.d.hr += [ov_valid.eq(ov_words.r_rdy), ov_data.eq(ov_words.r_data)]
        m.d.comb += [
            ov_reader.total.eq(hr["ov_total"]), ov_reader.buffer.eq(hr["ov_buffer"]),
            ov_reader.have.eq(hr["ov_enable"]),
            ov_words.w_en.eq(ov_reader.o.valid), ov_words.w_data.eq(ov_reader.o.payload.as_value()),
            ov_reader.space.eq(ov_words.depth - ov_words.level),
            ov_unpack.total.eq(hr["ov_total"]),
            ov_fifo.w_en.eq(ov_unpack.o.valid), ov_fifo.w_data.eq(ov_unpack.o.payload.as_value()),
            ov_unpack.o.ready.eq(ov_fifo.w_rdy),
        ]
        m.submodules.overlay = ov = DomainRenamer({"sync": "sclk", "cpu": "sync",
                                                   "fill": "hr"})(
            Compositor(self.timing, palette_domain="cpu", fill_domain="fill",
                       max_width=OVERLAY_MAX_WIDTH))
        m.d.comb += [
            ov.g.valid.eq(ov_fifo.r_rdy), ov.g.payload.eq(ov_fifo.r_data),
            ov_fifo.r_en.eq(ov.g.ready),
            ov.i.eq(comp.o), self.raster_o.eq(ov.o), ov.raster.eq(self.raster),
            ov.enable.eq(px["ov_enable"]), ov.width.eq(px["ov_width"]),
            ov.height.eq(px["ov_height"]), ov.x0.eq(px["ov_x0"]), ov.y0.eq(px["ov_y0"]),
            ov.fill_width.eq(hr["ov_width"]), ov.fill_height.eq(hr["ov_height"]),
            ov.fill_start.eq(ov_reader.request),
            ov.pal_we.eq(c.ov_pal_we), ov.pal_addr.eq(c.ov_pal_addr),
            ov.pal_data.eq(c.ov_pal_data),
        ]
        ov_toggle = Signal()
        with m.If(ov.request):
            m.d.sclk += ov_toggle.eq(~ov_toggle)
        ov_req_hr = sync_to("hr", ov_toggle, "ov_request")
        ov_req_prev = Signal()
        m.d.hr += ov_req_prev.eq(ov_req_hr)
        m.d.comb += ov_reader.request.eq(ov_req_hr ^ ov_req_prev)

        # --- The blitter, in `hr`: started by a toggle that crosses a stage behind `head`
        # (steady from the register), so `head` has settled when the start arrives.
        m.submodules.blitter = blit = DomainRenamer("hr")(Blitter(addr_width=21, burst=BURST))
        wiring.connect(m, wiring.flipped(self.blit_bus), blit.bus)
        start_t = Signal()
        with m.If(c.blit_start):
            m.d.sync += start_t.eq(~start_t)
        start_hr = Signal()
        m.submodules.sync_blit_start = FFSynchronizer(start_t, start_hr, o_domain="hr",
                                                      stages=3)
        start_prev = Signal()
        m.d.hr += start_prev.eq(start_hr)
        m.d.comb += [blit.start.eq(start_hr ^ start_prev),
                     blit.head.eq(sync_to("hr", c.blit_head, "blit_head"))]
        m.d.comb += [c.ov_shown.eq(sync_to("sync", ov_reader.current[0], "ov_shown")),
                     c.blit_busy.eq(sync_to("sync", blit.busy, "blit_busy")),
                     c.blit_error.eq(sync_to("sync", blit.error, "blit_error"))]

        # The events: toggles (or a counter's lowest bit) to pulses in `sync`.
        done_t = Signal()
        with m.If(blit.done):
            m.d.hr += done_t.eq(~done_t)
        for name, toggle in (("frame", req_toggle), ("blit", done_t), ("hist", hist.frames[0])):
            t = sync_to("sync", toggle, f"{name}_event")
            prev = Signal(name=f"{name}_event_prev")
            m.d.sync += prev.eq(t)
            m.d.comb += getattr(c, f"{name}_event").eq(t ^ prev)

        # --- Counters back to `sync` --------------------------------------------------------
        for name, value in (
                ("ingest_good", ingest.good), ("ingest_bad", ingest.bad),
                ("written", writer.written), ("dropped", writer.dropped),
                ("read_frames", reader.frames), ("abandoned", reader.abandoned),
                ("shown", comp.frames), ("late", comp.late), ("restarts", comp.restarts),
                ("boson_frames", boson.frames), ("boson_overflow", boson.overflow),
                ("boson_short", boson.short), ("boson_long", boson.long),
                ("hist_frames", hist.frames), ("hist_missed", hist.missed),
                ("hist_min", hist.min), ("hist_max", hist.max),
                ("hist_max_at", hist.max_at), ("frame_shown", reader.current),
                ("ov_frames", ov.frames), ("ov_late", ov.late), ("blit_count", blit.count),
                ("skipped", manager.skipped), ("repeated", manager.repeated),
                ("port_repeats", boson.repeats),
                ("boson_fresh", boson.fresh), ("boson_hash_lo", boson.hash[:16]),
                ("boson_hash_hi", boson.hash[16:])):
            m.submodules[f"sync_{name}"] = FFSynchronizer(value, getattr(c, name),
                                                          o_domain="sync")
        return m
