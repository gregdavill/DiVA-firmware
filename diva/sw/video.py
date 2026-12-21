"""Set up and watch the video pipeline over USB.

    python -m diva.sw.video on                       # the x/y test pattern, 640x512, centred
    python -m diva.sw.video on --mode ramp --size 320x256 --scale 2
    python -m diva.sw.video on --source boson        # the camera
    python -m diva.sw.video off
    python -m diva.sw.video status [-f]              # the pipeline's counters
    python -m diva.sw.video tone --lo 1000 --hi 9000 # range scaling (linear tone LUT)
    python -m diva.sw.video palette iron             # grey, iron, rainbow
"""

import argparse
import colorsys
import time

from .wb import Bridge, registers

RASTER = (1280, 720)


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

    def on(self, *, source=0, mode=0, size=(640, 512), scale=1, window=None):
        w, h = size
        if window is None:
            window = ((RASTER[0] - w * scale) // 2, (RASTER[1] - h * scale) // 2)
        self.off()
        time.sleep(0.05)       # let a frame in flight finish before the settings change
        self.write("VideoSize", w | h << 16)
        self.write("VideoWindow", window[0] | window[1] << 16)
        self.write("VideoCtrl", 1 | source << 1 | mode << 2 | scale << 4)

    def tone(self, lo, hi):
        gain = min(0xFFFF, (1023 << 12) // max(1, hi - lo))
        self.write("ToneRange", lo | gain << 16)
        return gain

    def tone_lut(self, values):
        for n, v in enumerate(values):
            self.write("ToneLut", v | n << 16)

    def palette(self, colours):
        for n, (r, g, b) in enumerate(colours):
            self.write("Palette", b | g << 8 | r << 16 | n << 24)

    def status(self):
        s = {}
        for name, fields in (("VideoIngest", ("ingest good", "ingest bad")),
                             ("VideoWrite", ("written", "dropped")),
                             ("VideoRead", ("read", "abandoned")),
                             ("VideoShow", ("shown", "late")),
                             ("VideoRestarts", ("restarts", None)),
                             ("BosonStatus", ("boson frames", "boson overflow")),
                             ("BosonErrors", ("boson short", "boson long"))):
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


def main():
    ap = argparse.ArgumentParser(prog="python -m diva.sw.video", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    on = sub.add_parser("on")
    on.add_argument("--source", choices=["pattern", "boson"], default="pattern")
    on.add_argument("--mode", choices=["xy", "ramp"], default="xy")
    on.add_argument("--size", default="640x512")
    on.add_argument("--scale", type=int, choices=[1, 2], default=1)
    on.add_argument("--window", help="x,y of the frame in the raster (default: centred)")
    sub.add_parser("off")
    st = sub.add_parser("status")
    st.add_argument("-f", "--follow", action="store_true")
    tn = sub.add_parser("tone")
    tn.add_argument("--lo", type=lambda v: int(v, 0), default=0)
    tn.add_argument("--hi", type=lambda v: int(v, 0), default=0xFFFF)
    pl = sub.add_parser("palette")
    pl.add_argument("name", choices=sorted(PALETTES))
    args = ap.parse_args()

    v = Video(Bridge())
    if args.cmd == "on":
        w, h = (int(x) for x in args.size.lower().split("x"))
        window = tuple(int(x) for x in args.window.split(",")) if args.window else None
        v.on(source=args.source == "boson", mode=args.mode == "ramp", size=(w, h),
             scale=args.scale, window=window)
    elif args.cmd == "off":
        v.off()
    elif args.cmd == "tone":
        print(f"gain {v.tone(args.lo, args.hi)}")
    elif args.cmd == "palette":
        v.palette([PALETTES[args.name](n) for n in range(256)])
    elif args.cmd == "status":
        while True:
            print("  ".join(f"{k} {x}" for k, x in v.status().items()))
            if not args.follow:
                break
            time.sleep(1)


if __name__ == "__main__":
    main()
