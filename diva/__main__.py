"""Build the DiVA SoC bitstream, and optionally flash it over DFU.

    python -m diva                 # -> build/diva/top.bit, top.dfu
    python -m diva --program       # build, then dfu-util -D (the bootloader must be running)

The firmware (`diva/fw`) is built first: the boot program goes into the boot RAM's initial
contents, and the application into the DFU image after the bitstream (flash 0xC0000).
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

from diva.platform import DiVAR0_2Platform, DiVAR0_3Platform, make_dfu
from diva.soc.top import DiVASoC


def main():
    ap = argparse.ArgumentParser(prog="python -m diva")
    ap.add_argument("--build-dir", default="build/diva")
    ap.add_argument("--board", choices=("r0.2", "r0.3"), default="r0.3")
    ap.add_argument("--program", action="store_true", help="flash over DFU after building")
    ap.add_argument("--video", choices=sorted(DiVASoC.VIDEO_MODES), default="720p",
                    help="DVI output until the firmware sets it (default 720p)")
    ap.add_argument("--seed", type=int, help="nextpnr placement seed")
    ap.add_argument("--allow-timing-fail", action="store_true",
                    help="write the bitstream even if timing fails")
    ap.add_argument("--no-build", action="store_true",
                    help="build the firmware and elaborate the gateware only")
    args = ap.parse_args()

    fw = Path(args.build_dir).resolve() / "fw"
    subprocess.run(["make", "-s", "-C", str(Path(__file__).parent / "fw"), f"BUILD={fw}",
                    f"PYTHON={sys.executable}"], check=True,
                   env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)})
    boot = (fw / "boot.bin").read_bytes()
    boot_image = [int.from_bytes(boot[i:i + 4], "little") for i in range(0, len(boot), 4)]

    board = {"r0.2": DiVAR0_2Platform, "r0.3": DiVAR0_3Platform}[args.board]
    platform = board()
    platform.build(DiVASoC(video=args.video, boot_image=boot_image), name="top",
                   build_dir=args.build_dir, do_build=not args.no_build,
                   nextpnr_opts=" ".join(
                       ([f"--seed {args.seed}"] if args.seed is not None else [])
                       # The pixel clock divider's 360 MHz has no dedicated route to the edge clock bridge (only a
                       # PLL's first two outputs do); its skew does not matter there.
                       + ["--allow-fabric-eclk"]
                       + (["--timing-allow-fail"] if args.allow_timing_fail else [])))
    if args.no_build:
        return
    dfu = make_dfu(f"{args.build_dir}/top.bit", app=fw / "app.bin")
    print(f"wrote {dfu}")
    if args.program:
        subprocess.run(["dfu-util", "-D", str(dfu)], check=True)


if __name__ == "__main__":
    main()
