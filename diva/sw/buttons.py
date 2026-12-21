"""Button events for the firmware, from the host (FwCtrl.buttons), as if pressed: for testing
the on-screen display without touching the board.

    python -m diva.sw.buttons hold-a            # open the menu
    python -m diva.sw.buttons b b hold-a        # down twice, change the item
    python -m diva.sw.buttons --delay 0.5 a a   # slower
"""

import argparse
import time

from .wb import Bridge, registers

EVENTS = {"a": 1, "b": 2, "hold-a": 4, "hold-b": 8}


def main():
    ap = argparse.ArgumentParser(prog="python -m diva.sw.buttons", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("events", nargs="+", choices=sorted(EVENTS))
    ap.add_argument("--delay", type=float, default=0.2, help="seconds between events")
    args = ap.parse_args()
    wb, r = Bridge(), registers()
    for n, e in enumerate(args.events):
        if n:
            time.sleep(args.delay)
        # The firmware takes the field and clears it: wait for that, so as not to overwrite
        # an event it has not taken yet. The host bit (and the rest) kept.
        t = time.monotonic()
        while (v := wb.read(r["FwCtrl"])) & 0xF0:
            if time.monotonic() - t > 1:
                raise SystemExit("the firmware is not taking button events (is it running?)")
        wb.write(r["FwCtrl"], (v & ~0xF0) | EVENTS[e] << 4)


if __name__ == "__main__":
    main()
