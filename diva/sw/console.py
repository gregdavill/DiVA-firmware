"""Print the firmware's console (a ring buffer in the boot RAM) over the USB bridge.

    python -m diva.sw.console            # what is there now
    python -m diva.sw.console -f         # and keep following it
"""

import argparse
import struct
import time

from diva.sw.wb import Bridge

CONSOLE_ADDR = 0x1F00    # diva/fw/common/console.h
CONSOLE_MAGIC = 0x434F4E53
BUF = 248


def read_console(wb):
    magic, head = wb.read(CONSOLE_ADDR), wb.read(CONSOLE_ADDR + 4)
    buf = b"".join(struct.pack("<I", wb.read(CONSOLE_ADDR + 8 + 4 * i)) for i in range(BUF // 4))
    return magic, head, buf


def text_since(head, buf, since):
    since = max(since, head - BUF)
    return bytes(buf[n % BUF] for n in range(since, head)).decode(errors="replace")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-f", "--follow", action="store_true")
    args = ap.parse_args()
    wb = Bridge()
    magic, head, buf = read_console(wb)
    if magic != CONSOLE_MAGIC:
        raise SystemExit(f"no console (magic {magic:#010x})")
    print(text_since(head, buf, 0), end="", flush=True)
    while args.follow:
        time.sleep(0.2)
        _, new, buf = read_console(wb)
        print(text_since(new, buf, head), end="", flush=True)
        head = new


if __name__ == "__main__":
    main()
