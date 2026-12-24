"""HyperRAM bring-up over the USB bridge: calibrate the PHY, then test the memory.

    python -m diva.sw.hyperram                 # calibrate, then test all 8 MiB (in hardware)
    python -m diva.sw.hyperram --sw --words 4096   # a test from the host, word by word
    python -m diva.sw.hyperram --regs          # and show ID0/ID1/CR0/CR1
    python -m diva.sw.hyperram --no-calibrate --words 0 --cr0 0x8f1f

Calibration is the DiVA firmware's `hyperram_init` (LiteX), run from the host: for each CK
setting (DELAYF taps, and slips of the `hr`/`hr_90` dividers) it steps the phase of `hr2x_90`
(CK) through 64 PLL steps, testing a word at each, and stops at the first run of at least
`--window` passing steps, then backs up to its middle. Each step runs the hardware memory test
over 32 words. One row is printed per CK setting:
'0' a pass, '-' a fail, every other step.
"""

import argparse
import random
import sys
import time

from diva.soc.system import HYPERRAM_BASE, HYPERRAM_SIZE
from diva.sw.wb import Bridge, registers

# HrPhy fields (rdl/blocks/hyperram.rdl).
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


HR_REGS = {"ID0": 0x0, "ID1": 0x1, "CR0": 0x800, "CR1": 0x801}


def reg_access(wb, name, value=None):
    """Read (or write) a HyperRAM ID/configuration register, through HrCtrl.reg_space."""
    ctrl = registers()["HrCtrl"]
    addr = HYPERRAM_BASE + 4 * HR_REGS[name]
    wb.write(ctrl, 1)
    try:
        if value is None:
            return wb.read(addr) & 0xFFFF
        wb.write(addr, value & 0xFFFF)
    finally:
        wb.write(ctrl, 0)


def hw_memtest(wb, base, words, seed=1, *, write=True, read=True, timeout=10.0):
    """Run the memory test engine (beside the controller). Returns (errors, first error)."""
    r = registers()
    wb.write(r["HrTestBase"], base)
    wb.write(r["HrTestLength"], words)
    wb.write(r["HrTestSeed"], seed)
    wb.write(r["HrTestCtrl"], 1 | write << 1 | read << 2)
    t0 = time.time()
    while wb.read(r["HrTestStatus"]) & 1:
        if time.time() - t0 > timeout:
            raise TimeoutError("memory test still busy")
    return wb.read(r["HrTestErrors"]), wb.read(r["HrTestFirst"])


_step = 0


def basic_memtest(wb):
    global _step
    _step += 1
    return hw_memtest(wb, 0, 32, seed=_step)[0] == 0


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


def memtest_hw(wb, words, *, base=0, seed=1, out=sys.stdout):
    """`words` from word `base` through the hardware engine. Returns errors."""
    t0 = time.time()
    errors, first = hw_memtest(wb, base, words, seed, timeout=60)
    print(f"memtest (hardware): {words} words from {base:#x}, {errors} errors"
          + (f", first at word {first:#x}" if errors else "")
          + f", {time.time() - t0:.2f} s", file=out)
    return errors


def memtest(wb, words, *, seed=1, out=sys.stdout):
    """Random words at random addresses, then a contiguous block at the start, from the host
    word by word. Returns errors."""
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
    ap.add_argument("--words", type=int, default=None,
                    help="words for the memory test (default: from --base to the end)")
    ap.add_argument("--base", type=lambda v: int(v, 0), default=0,
                    help="first word of the hardware test. The running app keeps its .data and "
                         ".bss at the start of the HyperRAM, which a test overwrites (and its "
                         "variables changing there show as errors): test above them, e.g. "
                         "--base 0x1000, or hold the CPU in reset (CpuCtrl)")
    ap.add_argument("--sw", action="store_true",
                    help="test from the host word by word instead of with the hardware engine")
    ap.add_argument("--no-calibrate", action="store_true")
    ap.add_argument("--regs", action="store_true", help="show the ID and configuration registers")
    ap.add_argument("--cr0", type=lambda v: int(v, 0), help="write CR0 (after calibrating)")
    ap.add_argument("--cr1", type=lambda v: int(v, 0), help="write CR1 (after calibrating)")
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
    for name in ("CR0", "CR1"):
        value = getattr(args, name.lower())
        if value is not None:
            reg_access(wb, name, value)
            print(f"wrote {name} {value:#06x}")
    if args.regs or args.cr0 is not None or args.cr1 is not None:
        for name in HR_REGS:
            print(f"{name}  {reg_access(wb, name):#06x}")
    words = args.words if args.words is not None else HYPERRAM_SIZE // 4 - args.base
    if args.sw:
        errors = memtest(wb, words) if words else 0
    else:
        errors = memtest_hw(wb, words, base=args.base) if words else 0
    print(f"read timeouts: {phy.timeouts()}")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
