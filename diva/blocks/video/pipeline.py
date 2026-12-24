"""The whole video path: camera (or pattern) → HyperRAM frame buffers → tone map → raster.

The registers are the pipeline's own, a peripheral for each of its blocks; `peripherals` has them for the system bus.

Domains: `sync` (the registers), `boson` (the camera's clock), `hr` (the memory's),
`sclk` (the pixel stream's, 2.5× the pixel clock). Crossings: the camera's pixels through an
async FIFO into `hr`; grey pixels through the compositor's line buffer (filled in `hr`, read
in `sclk`, with Gray-coded line counts between); the display's frame request as a toggle
into `hr`. The settings are quasi-static and pass through plain synchronisers
(change them with the pipeline disabled, or accept a frame of nonsense); the counters come
back the same way, so a read can tear while one changes.

Frame buffers: three of `FRAME_STRIDE` words from `FRAME_BASE` (word addresses in the
HyperRAM), the memory's last 3 MiB; the overlay's planes, 2 MiB each (1920 x 1080), are below
them, and the CPU's data has the first MiB.

The overlay: an indexed image (a byte a pixel, OverlaySize packed, the first pixel in a word's
low byte) in one of two planes of `OVERLAY_STRIDE` words from `OVERLAY_BASE`
(OverlayCtrl.buffer chooses, taken at the start of a frame), drawn at OverlayPos through a
256-entry ARGB palette over the picture and the bars.
"""

from types import SimpleNamespace

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.memory import Memory
from amaranth.lib.cdc import FFSynchronizer
from amaranth.lib.fifo import AsyncFIFO, SyncFIFOBuffered
from amaranth.lib.wiring import In, Out

from diva.blocks.display.timing import PixelLayout, RasterInfo
from diva.blocks.rdl import RdlPeripheral

from .boson import BosonRx, BosonRxControl
from .scaler import ScaledCompositor
from .display import ToneMap, Compositor
from .histogram import Histogram
from .blitter import Blitter
from .framebuffer import BufferManager, FrameWriter, FrameReader, Unpack, _bus
from .monitor import FrameMonitor
from .pattern import RawPattern

__all__ = ["VideoPipeline", "FRAME_BASE", "FRAME_STRIDE", "OVERLAY_BASE",
           "OVERLAY_STRIDE", "OVERLAY_MAX_WIDTH"]

FRAME_BASE = 0x140000
FRAME_STRIDE = 0x40000
OVERLAY_BASE = 0x040000
OVERLAY_STRIDE = 0x80000
OVERLAY_MAX_WIDTH = 1920
OVERLAY_MAX_PIXELS = 1920 * 1080
BURST = 128   # the controller's longest (tCSM); bursts are watermarked at this
MAX_PIXELS = 640 * 512

# The peripherals the pipeline has registers for: name in diva.rdl → RDL file.
_REGISTERS = {
    "video":   "video.rdl",
    "scale":   "scaler.rdl",
    "tone":    "tone.rdl",
    "hist":    "histogram.rdl",
    "overlay": "overlay.rdl",
    "blit":    "blitter.rdl",
    "telem":   "telemetry.rdl",
}


class VideoPipeline(wiring.Component):
    """`peripherals`: its register blocks, in `sync` (name in the RDL → RdlPeripheral), for the
    system's CSR decoder.

    The events are pulses in `sync`: `frame_event`, the display's vertical blanking starts (the
    frame requests: settings written after it are taken at the next); `blit_event`, the
    blitter's chain has finished; `hist_event`, a camera frame's histogram is complete.
    """
    def __init__(self, timing):
        self.timing = timing
        self.peripherals = {name: RdlPeripheral(file) for name, file in _REGISTERS.items()}
        super().__init__({
            "boson":      In(BosonRxControl()),
            "frame_event": Out(1),
            "blit_event": Out(1),
            "hist_event": Out(1),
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
        for name, peripheral in self.peripherals.items():
            m.submodules[f"{name}_regs"] = peripheral
        r = SimpleNamespace(**{name: p.regs for name, p in self.peripherals.items()})
        vc, size, window = r.video.ctrl.f, r.video.size.f, r.video.window.f
        ov_ctrl, ov_size, ov_pos = r.overlay.ctrl.f, r.overlay.size.f, r.overlay.pos.f

        def sync_to(domain, value, name):
            out = Signal.like(value, name=f"{name}_{domain}")
            m.submodules[f"sync_{name}_{domain}"] = FFSynchronizer(value, out, o_domain=domain)
            return out

        total = Signal(range(MAX_PIXELS + 1))
        m.d.sync += total.eq(size.width.data * size.height.data)
        # The display reads from line `skip_lines` on (the lines above it are cropped off).
        skip_lines = Mux(r.scale.skip.f.lines.data < size.height.data, r.scale.skip.f.lines.data, 0)
        skipped = Signal(range(MAX_PIXELS + 1))
        skip = Signal(range(MAX_PIXELS + 1))
        m.d.sync += [skipped.eq(skip_lines * size.width.data), skip.eq(skipped)]
        ov_total = Signal(range(OVERLAY_MAX_PIXELS + 1))
        m.d.sync += ov_total.eq(ov_size.width.data * ov_size.height.data)
        hr = {n: sync_to("hr", v, n) for n, v in (
            ("enable", vc.enable.data), ("source", vc.source.data), ("mode", vc.pattern_mode.data),
            ("smooth", vc.smooth.data),
            ("width", size.width.data), ("height", size.height.data),
            ("total", total), ("skip", skip), ("skip_lines", skip_lines),
            ("frame_cycles", r.video.pattern_period.f.cycles.data),
            ("lo", r.tone.range.f.lo.data), ("gain", r.tone.range.f.gain.data),
            ("hist_lo", r.hist.ctrl.f.lo.data), ("hist_shift", r.hist.ctrl.f.shift.data),
            ("out_h", r.scale.out.f.out_h.data),
            ("v_start", r.scale.v_start.f.start.data), ("v_step", r.scale.v_step.f.step.data),
            ("ov_enable", ov_ctrl.enable.data), ("ov_buffer", ov_ctrl.buffer.data),
            ("ov_width", ov_size.width.data), ("ov_height", ov_size.height.data),
            ("ov_total", ov_total))}
        cam = {n: sync_to("boson", v, n) for n, v in (
            ("width", size.width.data), ("height", size.height.data),
            ("telem_rows", r.telem.ctrl.f.rows.data), ("drop_repeats", self.boson.drop_repeats))}
        px = {n: sync_to("sclk", v, n) for n, v in (
            ("enable", vc.enable.data), ("bars", vc.bars.data), ("smooth", vc.smooth.data),
            ("width", size.width.data), ("height", size.height.data),
            ("x0", window.x0.data), ("y0", window.y0.data),
            ("out_w", r.scale.out.f.out_w.data), ("out_h", r.scale.out.f.out_h.data),
            ("h_start", r.scale.h_start.f.start.data), ("h_step", r.scale.h_step.f.step.data),
            ("ov_enable", ov_ctrl.enable.data),
            ("ov_width", ov_size.width.data), ("ov_height", ov_size.height.data),
            ("ov_x0", ov_pos.x0.data), ("ov_y0", ov_pos.y0.data))}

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
                     tw.data.eq(boson.telem_data), tr.addr.eq(r.telem.index.f.index.data),
                     r.telem.data.f.value.r_data.eq(tr.data)]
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
            hist.cpu_addr.eq(r.hist.index.f.index.data),
            r.hist.count.f.count.r_data.eq(hist.cpu_count),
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
            tone.lut_we.eq(r.tone.lut.f.value.w_stb), tone.lut_addr.eq(r.tone.lut.f.addr.w_data),
            tone.lut_data.eq(r.tone.lut.f.value.w_data),
            tone.commit.eq(r.tone.ctrl.f.swap.w_stb), tone.swap.eq(r.tone.ctrl.f.swap.w_data),
            r.tone.status.f.pending.r_data.eq(tone.pending),
            r.tone.status.f.bank.r_data.eq(tone.bank),
            grey.w_en.eq(tone.o_valid), grey.w_data.eq(tone.o_data),
            tone.space.eq(grey.depth - grey.level),
        ]

        # --- Into the raster ------------------------------------------------------------
        m.submodules.compositor = comp = DomainRenamer({"sync": "sclk", "cpu": "sync",
                                                        "fill": "hr"})(
            ScaledCompositor(self.timing, palette_domain="cpu", fill_domain="fill"))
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
            comp.pal_we.eq(r.video.palette.f.rgb.w_stb),
            comp.pal_addr.eq(r.video.palette.f.addr.w_data),
            comp.pal_data.eq(r.video.palette.f.rgb.w_data),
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
        # The palette's entry: set by PalAddr, on by one each PalData.
        pal_addr = Signal(8)
        with m.If(r.overlay.pal_addr.f.addr.w_stb):
            m.d.sync += pal_addr.eq(r.overlay.pal_addr.f.addr.w_data)
        with m.Elif(r.overlay.pal_data.f.argb.w_stb):
            m.d.sync += pal_addr.eq(pal_addr + 1)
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
            ov.pal_we.eq(r.overlay.pal_data.f.argb.w_stb), ov.pal_addr.eq(pal_addr),
            ov.pal_data.eq(r.overlay.pal_data.f.argb.w_data),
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
        with m.If(r.blit.head.f.addr.w_stb):
            m.d.sync += start_t.eq(~start_t)
        start_hr = Signal()
        m.submodules.sync_blit_start = FFSynchronizer(start_t, start_hr, o_domain="hr",
                                                      stages=3)
        start_prev = Signal()
        m.d.hr += start_prev.eq(start_hr)
        m.d.comb += [blit.start.eq(start_hr ^ start_prev),
                     blit.head.eq(sync_to("hr", r.blit.head.f.addr.w_data, "blit_head"))]

        # The events: toggles (or a counter's lowest bit) to pulses in `sync`.
        done_t = Signal()
        with m.If(blit.done):
            m.d.hr += done_t.eq(~done_t)
        for name, toggle in (("frame", req_toggle), ("blit", done_t), ("hist", hist.frames[0])):
            t = sync_to("sync", toggle, f"{name}_event")
            prev = Signal(name=f"{name}_event_prev")
            m.d.sync += prev.eq(t)
            m.d.comb += getattr(self, f"{name}_event").eq(t ^ prev)

        # --- Counters back to `sync` --------------------------------------------------------
        for name, field, value in (
                ("ingest_good", r.video.ingest.f.good, ingest.good),
                ("ingest_bad", r.video.ingest.f.bad, ingest.bad),
                ("written", r.video.write.f.written, writer.written),
                ("dropped", r.video.write.f.dropped, writer.dropped),
                ("read_frames", r.video.read.f.frames, reader.frames),
                ("abandoned", r.video.read.f.abandoned, reader.abandoned),
                ("shown", r.video.show.f.shown, comp.frames),
                ("late", r.video.show.f.late, comp.late),
                ("restarts", r.video.restarts.f.restarts, comp.restarts),
                ("skipped", r.video.cadence.f.skipped, manager.skipped),
                ("repeated", r.video.cadence.f.repeated, manager.repeated),
                ("hist_frames", r.hist.frames.f.frames, hist.frames),
                ("hist_missed", r.hist.frames.f.missed, hist.missed),
                ("hist_min", r.hist.range.f.min, hist.min),
                ("hist_max", r.hist.range.f.max, hist.max),
                ("hist_max_at", r.hist.peak.f.index, hist.max_at),
                ("frame_shown", r.hist.peak.f.buffer, reader.current),
                ("ov_frames", r.overlay.status.f.frames, ov.frames),
                ("ov_late", r.overlay.status.f.late, ov.late),
                ("ov_shown", r.overlay.shown.f.buffer, ov_reader.current[0]),
                ("blit_busy", r.blit.status.f.busy, blit.busy),
                ("blit_error", r.blit.status.f.error, blit.error),
                ("blit_count", r.blit.status.f.count, blit.count)):
            m.submodules[f"sync_{name}"] = FFSynchronizer(value, field.r_data, o_domain="sync")
        for name in ("frames", "overflow", "short", "long", "repeats", "fresh", "hash"):
            m.submodules[f"sync_boson_{name}"] = FFSynchronizer(
                getattr(boson, name), getattr(self.boson, name), o_domain="sync")
        return m
