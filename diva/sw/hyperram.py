"""HyperRAM bring-up over the USB bridge: calibrate the PHY, then test the memory.

    python -m diva.sw.hyperram                 # calibrate, then a memory test
    python -m diva.sw.hyperram --words 65536   # a longer test

Calibration is the DiVA firmware's `hyperram_init` (LiteX), run from the host: for each CK
setting (DELAYF taps, and slips of the `hr`/`hr_90` dividers) it steps the phase of `hr2x_90`
(CK) through 64 PLL steps, testing a word at each, and stops at the first run of at least
`--window` passing steps, then backs up to its middle. One row is printed per CK setting:
'0' a pass, '-' a fail, every other step.
"""

import argparse
import random
import sys
import time

from diva.soc.system import HYPERRAM_BASE, HYPERRAM_SIZE
from diva.sw.wb import Bridge, registers

# HrPhy fields (registers.rdl).
IO_LOADN, IO_MOVE, IO_DIR, CLK_LOADN, CLK_MOVE, CLK_DIR, SLIP_HR, SLIP_HR90 = range(8)
PHASE_SEL, PHASE_DIR, PHASE_STEP, PHASE_LOAD = 8, 10, 11, 12


class HyperRAMPhy:
    def __init__(self, bridge):
        self.wb = bridge
        regs = registers()
        self.phy_addr = regs["HrPhy"]
        self.status_addr = regs["HrStatus"]
        self.timeouts_addr = regs["HrTimeouts"]
        self.value = 1 << IO_LOADN | 1 << CLK_LOADN
        self._write()

    def _write(self):
        self.wb.write(self.phy_addr, self.value)

    def _set(self, bit, level):
        self.value = self.value & ~(1 << bit) | int(bool(level)) << bit
        self._write()

    def locked(self):
        return bool(self.wb.read(self.status_addr) & 1)

    def timeouts(self):
        return self.wb.read(self.timeouts_addr) & 0xFFFF

    def _delay(self, loadn, move, direction, taps):
        self._set(loadn, 0)
        self._set(loadn, 1)
        self._set(direction, 0)
        for _ in range(taps):
            self._set(move, 1)
            self._set(move, 0)

    def set_io_delay(self, taps):
        self._delay(IO_LOADN, IO_MOVE, IO_DIR, taps)

    def set_clk_delay(self, taps):
        self._delay(CLK_LOADN, CLK_MOVE, CLK_DIR, taps)

    def phase_step(self, direction=0):
        """One PLL phase step of hr2x_90 (PHASESEL 0)."""
        self.value &= ~(3 << PHASE_SEL)
        self._set(PHASE_DIR, direction)
        self._set(PHASE_STEP, 0)
        self._set(PHASE_STEP, 1)

    def slip(self, hr, hr90):
        self._set(SLIP_HR90, hr90)
        self._set(SLIP_HR, hr)
        self._set(SLIP_HR90, 0)
        self._set(SLIP_HR, 0)


def basic_memtest(wb):
    for value in (0xFF55AACD, 0xA3112233):
        wb.write(HYPERRAM_BASE, value)
        if wb.read(HYPERRAM_BASE) != value:
            return False
    return True


def calibrate(phy, *, window_min=5, steps=64, out=sys.stdout):
    window = 0
    for clk_del in range(128):
        phy.set_clk_delay(clk_del >> 2)
        phy.set_io_delay(0)
        row = []
        for i in range(steps):
            ok = basic_memtest(phy.wb)
            phy.phase_step(0)
            if i & 1:
                row.append("0" if ok else "-")
            if ok:
                window += 1
            elif window >= window_min + 1:
                break
            else:
                window = 0
        print(f"clk {clk_del >> 2:2} slip {clk_del & 1}{clk_del >> 1 & 1} |{''.join(row):32}| {window}",
              file=out, flush=True)
        if window >= window_min:
            for _ in range(window // 2):
                phy.phase_step(1)
            return {"clk_delay": clk_del >> 2, "slip_hr90": clk_del & 1,
                    "slip_hr": clk_del >> 1 & 1, "window": window}
        window = 0
        nxt = clk_del + 1
        phy.slip(hr=nxt & 2, hr90=nxt & 1)
    return None


def memtest(wb, words, *, seed=1, out=sys.stdout):
    """Random words at random addresses, then a contiguous block at the start. Returns errors."""
    rng = random.Random(seed)
    n_words = HYPERRAM_SIZE // 4
    addrs = rng.sample(range(n_words), words // 2) + list(range(words - words // 2))
    data = {a: rng.getrandbits(32) for a in addrs}
    t0 = time.time()
    for a, v in data.items():
        wb.write(HYPERRAM_BASE + 4 * a, v)
    errors = 0
    for a, v in data.items():
        got = wb.read(HYPERRAM_BASE + 4 * a)
        if got != v:
            if errors < 10:
                print(f"  {HYPERRAM_BASE + 4 * a:#010x}: wrote {v:#010x} read {got:#010x} "
                      f"(xor {got ^ v:#010x})", file=out)
            errors += 1
    print(f"memtest: {len(data)} words, {errors} errors, {time.time() - t0:.1f} s", file=out)
    return errors


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--window", type=int, default=5, help="passing phase steps needed")
    ap.add_argument("--words", type=int, default=4096, help="words for the memory test")
    ap.add_argument("--no-calibrate", action="store_true")
    args = ap.parse_args()

    wb = Bridge()
    phy = HyperRAMPhy(wb)
    if not phy.locked():
        sys.exit("the HyperRAM PLL is not locked")
    if not args.no_calibrate:
        found = calibrate(phy, window_min=args.window)
        if found is None:
            sys.exit("calibration failed: no passing window")
        print(f"calibrated: {found}")
    errors = memtest(wb, args.words)
    print(f"read timeouts: {phy.timeouts()}")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
