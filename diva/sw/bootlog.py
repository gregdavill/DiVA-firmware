"""The firmware's log as its boot screen and Status: Log have it, with the camera's own boot text.

    python -m diva.sw.bootlog [--fw build/fw]       # the build the board runs (its app.elf)

    [ 0.00]  the firmware's lines, seconds since it started
    [12.96]  | the camera's, from its UART
"""

import argparse
import subprocess
from pathlib import Path

from .wb import Bridge

LINE, TEXT, KEPT = 76, 68, 256          # fw/app/splash.c


def symbols(elf):
    out = subprocess.run(["llvm-nm", str(elf)], check=True, capture_output=True, text=True).stdout
    return {f[2]: int(f[0], 16) for f in (line.split() for line in out.splitlines()) if len(f) == 3}


def lines(wb, syms):
    """(seconds, a warning?, text) for each line kept, oldest first."""
    n = wb.read(syms["n_lines"])
    if n > 100000:
        raise SystemExit("this is not the build the board runs")
    for i in range(max(0, n - KEPT), n):
        a = syms["lines"] + LINE * (i % KEPT)
        raw = b"".join(wb.read(a + 8 + k).to_bytes(4, "little") for k in range(0, TEXT, 4))
        yield wb.read(a) / 100, wb.read(a + 4) == 1, raw.split(b"\0")[0].decode("ascii", "replace")


def main():
    ap = argparse.ArgumentParser(prog="python -m diva.sw.bootlog", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fw", type=Path, default=Path("build/fw"))
    args = ap.parse_args()
    for t, warn, text in lines(Bridge(), symbols(args.fw / "app.elf")):
        print(f"[{t:6.2f}] {'!' if warn else ' '}{text}")


if __name__ == "__main__":
    main()
