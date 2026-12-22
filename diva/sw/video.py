"""Set up and watch the video pipeline over USB.

    python -m diva.sw.video on                       # the x/y test pattern, 640x512, centred
    python -m diva.sw.video on --mode ramp --size 320x256 --scaling fit [--smooth]
    python -m diva.sw.video on --source boson        # the camera
    python -m diva.sw.video off
    python -m diva.sw.video status [-f]              # the pipeline's counters
    python -m diva.sw.video tone --lo 1000 --hi 9000 # range scaling (linear tone LUT)
    python -m diva.sw.video palette iron             # grey, iron, rainbow
    python -m diva.sw.video hist                     # the last frame's histogram
    python -m diva.sw.video agc [--equalise]         # range from the histogram's 1 %..99 %
"""

import argparse
import colorsys
import time

from .wb import Bridge, registers

RASTER = (1280, 720)


SCALINGS = ("1:1", "integer", "fit", "fill", "stretch")


def scaler_params(w, h, rw, rh, scaling, smooth):
    """The scaler's settings for a w x h picture in an rw x rh raster: unscaled, the largest
    whole multiple that fits, the largest size that fits (aspect kept), the smallest that
    covers the raster (cropped), or the raster's size. Matches the firmware's video_setup."""
    ow, oh = w, h
    if scaling == "integer":
        k = max(1, min(rw // w, rh // h))
        ow, oh = w * k, h * k
    elif scaling in ("fit", "fill"):
        if (rw * h <= rh * w) == (scaling == "fit"):
            ow, oh = rw, (h * rw + w // 2) // w
        else:
            ow, oh = (w * rh + h // 2) // h, rh
    elif scaling == "stretch":
        ow, oh = rw, rh
    vw, vh = min(ow, rw), min(oh, rh)
    hs = (w * 65536 + ow // 2) // ow
    vs = (h * 65536 + oh // 2) // oh
    h0 = int((hs - 65536) / 2) + (ow - vw) // 2 * hs
    v0 = int((vs - 65536) / 2) + (oh - vh) // 2 * vs
    if not smooth:
        h0 += 32768
        v0 += 32768
    return {"skip": max(0, (v0 >> 16) - 1), "out_w": vw, "out_h": vh, "x0": (rw - vw) // 2, "y0": (rh - vh) // 2,
            "h_step": hs, "v_step": vs, "h_start": h0, "v_start": v0}


def _fields(value, *widths):
    out, shift = [], 0
    for w in widths:
        out.append(value >> shift & ((1 << w) - 1))
        shift += w
    return out


class Video:
    def __init__(self, wb):
        self.wb = wb
        self.r = registers()

    def write(self, name, value):
        self.wb.write(self.r[name], value)

    def read(self, name):
        return self.wb.read(self.r[name])

    def off(self):
        self.write("VideoCtrl", self.read("VideoCtrl") & ~1)

    def on(self, *, source=0, mode=0, size=(640, 512), scaling="1:1", smooth=False,
           raster=None):
        """The picture into the raster as the firmware puts it (main.c, video_setup)."""
        w, h = size
        if raster is None:
            raster = (self.read("RasterH0") & 0x1FFF, self.read("RasterV0") & 0x7FF)
        p = scaler_params(w, h, *raster, scaling, smooth)
        self.off()
        time.sleep(0.05)       # let a frame in flight finish before the settings change
        self.write("VideoSize", w | h << 16)
        self.write("VideoWindow", p["x0"] | p["y0"] << 16)
        self.write("ScaleOut", p["out_w"] | p["out_h"] << 16)
        self.write("ScaleHStep", p["h_step"])
        self.write("ScaleVStep", p["v_step"])
        self.write("ScaleHStart", p["h_start"] & 0xFFFFFFF)
        self.write("ScaleVStart", p["v_start"] & 0xFFFFFFF)
        self.write("ScaleSkip", p["skip"])
        self.write("VideoCtrl", 1 | source << 1 | mode << 2 | int(smooth) << 5)

    # The tone mapping changes at a frame's start after a ToneCtrl write (the LUT's writes go
    # to the bank not in use; `swap` brings it in), once the last change has been taken.
    def _tone_commit(self, swap):
        t = time.time()
        while self.read("ToneStatus") & 1 and time.time() - t < 0.1:
            pass
        self.write("ToneCtrl", swap)

    def tone(self, lo, hi):
        gain = min(0xFFFF, (1023 << 12) // max(1, hi - lo))
        self.write("ToneRange", lo | gain << 16)
        self._tone_commit(0)
        return gain

    def tone_lut(self, values):
        for n, v in enumerate(values):
            self.write("ToneLut", v | n << 16)
        self._tone_commit(1)

    def palette(self, colours):
        for n, (r, g, b) in enumerate(colours):
            self.write("Palette", b | g << 8 | r << 16 | n << 24)

    def histogram(self, *, lo=None, shift=None):
        """(bins, lo, shift, min, max) of the latest frame; sets the bins' range first if
        given (then waits for a frame counted with it)."""
        if lo is not None or shift is not None:
            ctrl = self.read("HistCtrl")
            lo = ctrl & 0xFFFF if lo is None else lo
            shift = ctrl >> 16 & 0xF if shift is None else shift
            self.write("HistCtrl", lo | shift << 16)
            self._wait_frames(2)
        ctrl = self.read("HistCtrl")
        self._wait_frames(1)
        bins = []
        for n in range(256):
            self.write("HistIndex", n)
            bins.append(self.read("HistCount"))
        mn, mx = _fields(self.read("HistRange"), 16, 16)
        return bins, ctrl & 0xFFFF, ctrl >> 16 & 0xF, mn, mx

    def _wait_frames(self, n, timeout=2.0):
        start = self.read("HistFrames") & 0xFFFF
        t0 = time.time()
        while ((self.read("HistFrames") & 0xFFFF) - start) % 65536 < n:
            if time.time() - t0 > timeout:
                raise TimeoutError("no frames counted: is the video on?")
            time.sleep(0.005)

    def agc(self, *, low=0.01, high=0.99, equalise=False):
        """Range scaling from the histogram's `low`..`high` points, with a linear tone LUT or
        (`equalise`) one that equalises the histogram over that range."""
        # A coarse histogram over the whole range finds the frame; a fine one over its
        # min..max places the points.
        _, _, _, mn, mx = self.histogram(lo=0, shift=8)
        shift = max(0, (max(1, mx - mn)).bit_length() - 8)
        bins, lo_h, shift, _, _ = self.histogram(lo=mn, shift=shift)
        total = sum(bins) or 1
        cdf, acc = [], 0
        for b in bins:
            acc += b
            cdf.append(acc / total)
        raw = lambda b: lo_h + (b << shift)
        lo = raw(next(b for b, c in enumerate(cdf) if c >= low))
        hi = raw(next(b for b, c in enumerate(cdf) if c >= high) + 1)
        gain = self.tone(lo, hi)
        if equalise:
            lut = []
            for q in range(1024):
                r = lo + q * (hi - lo) / 1023
                b = min(255, max(0, int(r - lo_h) >> shift))
                lut.append(round(255 * cdf[b]))
        else:
            lut = [q >> 2 for q in range(1024)]
        self.tone_lut(lut)
        return lo, hi, gain

    def status(self):
        s = {}
        for name, fields in (("VideoIngest", ("ingest good", "ingest bad")),
                             ("VideoWrite", ("written", "dropped")),
                             ("VideoRead", ("read", "abandoned")),
                             ("VideoShow", ("shown", "late")),
                             ("VideoRestarts", ("restarts", None)),
                             ("BosonStatus", ("boson frames", "boson overflow")),
                             ("BosonErrors", ("boson short", "boson long")),
                             ("HistFrames", ("hist frames", "hist missed"))):
            v = self.read(name)
            for f, x in zip(fields, _fields(v, 16, 16)):
                if f:
                    s[f] = x
        return s


def _stops(*stops):
    """A palette by linear interpolation between (index, (r, g, b)) stops."""
    def colour(n):
        for (n0, c0), (n1, c1) in zip(stops, stops[1:]):
            if n0 <= n <= n1:
                t = (n - n0) / (n1 - n0)
                return tuple(round(a + (b - a) * t) for a, b in zip(c0, c1))
    return colour


PALETTES = {
    "grey": lambda n: (n, n, n),
    "iron": _stops((0, (0, 0, 0)), (64, (80, 0, 140)), (128, (200, 40, 60)),
                   (192, (250, 150, 0)), (232, (255, 230, 60)), (255, (255, 255, 255))),
    "rainbow": lambda n: tuple(round(255 * c)
                               for c in colorsys.hsv_to_rgb(0.75 * (1 - n / 255), 1, 1)),
}


def _raster_modes():
    from diva.blocks.display.timing import VIDEO_MODES
    return VIDEO_MODES


def nco_inc(pixel_clock):
    """NcoInc for about a pixel clock (-0.7 to +0.1 %, so that a 60 Hz mode is no faster than a
    Boson follows): of the NCO's 180 MHz in half cycles (its output times 16 / 5 is the pixel
    clock), the fraction with the smallest denominator, whose jitter the PLL filters best."""
    want = pixel_clock * 5 / 16 / 360e6
    for q in range(1, 1000):
        p = round(want * q)
        if -0.007 < p / q / want - 1 < 0.001:
            return round(2**33 * p / q)


def main():
    ap = argparse.ArgumentParser(prog="python -m diva.sw.video", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    on = sub.add_parser("on")
    on.add_argument("--source", choices=["pattern", "boson"], default="pattern")
    on.add_argument("--mode", choices=["xy", "ramp"], default="xy")
    on.add_argument("--size", default="640x512")
    on.add_argument("--scaling", choices=SCALINGS, default="1:1")
    on.add_argument("--smooth", action="store_true", help="the cubic filter (else nearest)")
    sub.add_parser("off")
    sub.add_parser("auto", help="hand the video and camera back to the firmware")
    st = sub.add_parser("status")
    st.add_argument("-f", "--follow", action="store_true")
    tn = sub.add_parser("tone")
    tn.add_argument("--lo", type=lambda v: int(v, 0), default=0)
    tn.add_argument("--hi", type=lambda v: int(v, 0), default=0xFFFF)
    pl = sub.add_parser("palette")
    pl.add_argument("name", choices=sorted(PALETTES))
    hs = sub.add_parser("hist")
    hs.add_argument("--lo", type=lambda v: int(v, 0))
    hs.add_argument("--shift", type=int)
    ag = sub.add_parser("agc")
    ag.add_argument("--equalise", action="store_true")
    rs = sub.add_parser("raster", help="the output's timing, at the built pixel clock")
    rs.add_argument("mode", help="one of: " + ", ".join(_raster_modes()))
    args = ap.parse_args()

    v = Video(Bridge())
    # Changing anything takes the video from the firmware (FwCtrl.host: it leaves the video,
    # tone mapping and camera alone) until `auto` or a button press hands it back.
    if args.cmd == "raster":
        t = _raster_modes()[args.mode]
        v.write("RasterH0", t.h_active | t.h_front << 16)
        v.write("RasterH1", t.h_sync | t.h_back << 16 | int(t.h_sync_pos) << 31)
        v.write("RasterV0", t.v_active | t.v_front << 16)
        v.write("RasterV1", t.v_sync | t.v_back << 16 | int(t.v_sync_pos) << 31)
        # NCO builds: the pixel clock (the PLL at x16 of inc / 2**32 x 180 MHz, pixels at / 5).
        v.write("NcoInc", nco_inc(t.pixel_clock))
        v.write("RasterCommit", 1)
        print(f"{t.name}: {t.h_total}x{t.v_total}, "
              f"{t.pixel_clock / (t.h_total * t.v_total):.3f} Hz at {t.pixel_clock / 1e6} MHz")
        return
    if args.cmd not in ("status", "auto"):
        v.write("FwCtrl", v.read("FwCtrl") | 1)
    if args.cmd == "auto":
        v.write("FwCtrl", v.read("FwCtrl") & ~1)
    elif args.cmd == "on":
        w, h = (int(x) for x in args.size.lower().split("x"))
        v.on(source=args.source == "boson", mode=args.mode == "ramp", size=(w, h),
             scaling=args.scaling, smooth=args.smooth)
    elif args.cmd == "off":
        v.off()
    elif args.cmd == "tone":
        print(f"gain {v.tone(args.lo, args.hi)}")
    elif args.cmd == "palette":
        v.palette([PALETTES[args.name](n) for n in range(256)])
    elif args.cmd == "hist":
        bins, lo, shift, mn, mx = v.histogram(lo=args.lo, shift=args.shift)
        print(f"min {mn}  max {mx}  bins of {1 << shift} from {lo}")
        peak = max(bins) or 1
        for n in range(0, 256, 8):
            row = bins[n:n + 8]
            if any(row):
                c = sum(row)
                print(f"{lo + (n << shift):6d} {c:7d} " + "#" * round(60 * max(row) / peak))
    elif args.cmd == "agc":
        lo, hi, gain = v.agc(equalise=args.equalise)
        print(f"range {lo}..{hi}, gain {gain}" + (", equalised" if args.equalise else ""))
    elif args.cmd == "status":
        while True:
            print("  ".join(f"{k} {x}" for k, x in v.status().items()))
            if not args.follow:
                break
            time.sleep(1)


if __name__ == "__main__":
    main()
