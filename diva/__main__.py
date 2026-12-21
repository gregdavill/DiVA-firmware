"""Build the DiVA SoC bitstream, and optionally flash it over DFU.

    python -m diva                 # -> build/diva/top.bit, top.dfu
    python -m diva --program       # build, then dfu-util -D (the bootloader must be running)
"""

import argparse
import subprocess

from diva.platform import DiVAR0_3Platform, make_dfu
from diva.soc.top import DiVASoC


def main():
    ap = argparse.ArgumentParser(prog="python -m diva")
    ap.add_argument("--build-dir", default="build/diva")
    ap.add_argument("--program", action="store_true", help="flash over DFU after building")
    ap.add_argument("--video", choices=sorted(DiVASoC.VIDEO_MODES), default="720p",
                    help="DVI output mode (default 720p)")
    ap.add_argument("--no-build", action="store_true",
                    help="elaborate and write the build files only")
    args = ap.parse_args()

    platform = DiVAR0_3Platform()
    platform.build(DiVASoC(video=args.video), name="top", build_dir=args.build_dir,
                   do_build=not args.no_build)
    if args.no_build:
        return
    dfu = make_dfu(f"{args.build_dir}/top.bit")
    print(f"wrote {dfu}")
    if args.program:
        subprocess.run(["dfu-util", "-D", str(dfu)], check=True)


if __name__ == "__main__":
    main()
