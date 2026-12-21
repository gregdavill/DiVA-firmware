"""A simple dual-port RAM (2048 words) with a registered output, on ECP5 block RAM's own
output register.

Yosys maps an Amaranth memory to DP16KD without its output register, the RAM's clock-to-out
without it (~4.3 ns) leaves little of a 185 MHz cycle. `LineRAM` instantiates the DP16KDs 
(2048 × 9 each) with `REGMODE_B = OUTREG` with any initial contents in their INITVAL
parameter on a platform build; in simulation it is a `Memory` followed by a register, with
the same two-cycle read latency.
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.memory import Memory
from amaranth.lib.wiring import In, Out

__all__ = ["BlockRAM", "initvals"]


def initvals(words, width=9):
    """DP16KD INITVAL_00..3F for 2048 × `width` (≤ 9) contents: the bits laid out linearly
    (word a, bit b at a·9 + b), each INITVAL sixteen 18-bit words, each padded to 20 bits."""
    bits = []
    for w in words:
        bits += [(w >> b) & 1 for b in range(9)] if width else []
    bits += [0] * (18432 - len(bits))
    out = {}
    for k in range(64):
        chunk = bits[k * 288:(k + 1) * 288]
        v = 0
        for i in range(16):
            v |= sum(chunk[i * 18 + b] << b for b in range(18)) << (20 * i)
        out[f"p_INITVAL_{k:02X}"] = C(v, 320)
    return out


class BlockRAM(wiring.Component):
    DEPTH = 2048

    def __init__(self, width, *, w_domain, r_domain, init=None):
        self._width = width
        self._init = list(init) if init else []
        self._w, self._r = w_domain, r_domain
        super().__init__({
            "w_en":   In(1),
            "w_addr": In(11),
            "w_data": In(width),
            "r_addr": In(11),
            "r_data": Out(width),   # two cycles after r_addr
        })

    def elaborate(self, platform):
        m = Module()
        if platform is None:
            m.submodules.mem = mem = Memory(shape=self._width, depth=self.DEPTH, init=self._init)
            wp = mem.write_port(domain=self._w)
            rp = mem.read_port(domain=self._r)
            m.d.comb += [wp.en.eq(self.w_en), wp.addr.eq(self.w_addr), wp.data.eq(self.w_data),
                         rp.addr.eq(self.r_addr)]
            m.d[self._r] += self.r_data.eq(rp.data)
            return m

        for n in range(0, self._width, 9):
            bits = min(9, self._width - n)
            dout = Signal(18, name=f"dout{n // 9}")
            din = Cat(self.w_data[n:n + bits], C(0, 18 - bits))
            ports = {
                "p_DATA_WIDTH_A": 9, "p_DATA_WIDTH_B": 9,
                "p_REGMODE_A": "NOREG", "p_REGMODE_B": "OUTREG",
                "p_WRITEMODE_A": "NORMAL", "p_WRITEMODE_B": "NORMAL",
                "p_CSDECODE_A": "0b000", "p_CSDECODE_B": "0b000",
                "p_GSR": "DISABLED",
                "i_CLKA": ClockSignal(self._w), "i_CLKB": ClockSignal(self._r),
                "i_CEA": 1, "i_OCEA": 1, "i_WEA": self.w_en, "i_RSTA": 0,
                "i_CEB": 1, "i_OCEB": 1, "i_WEB": 0, "i_RSTB": 0,
            }
            # 2048 × 9: the address is AD[13:3].
            for b in range(14):
                ports[f"i_ADA{b}"] = self.w_addr[b - 3] if b >= 3 else 0
                ports[f"i_ADB{b}"] = self.r_addr[b - 3] if b >= 3 else 0
            for b in range(3):
                ports[f"i_CSA{b}"] = 0
                ports[f"i_CSB{b}"] = 0
            for b in range(18):
                ports[f"i_DIA{b}"] = din[b]
                ports[f"i_DIB{b}"] = 0
                ports[f"o_DOB{b}"] = dout[b]
            if self._init:
                ports.update(initvals([(w >> n) & ((1 << bits) - 1) for w in self._init]))
            m.submodules[f"ram{n // 9}"] = Instance("DP16KD", **ports)
            m.d.comb += self.r_data[n:n + bits].eq(dout[:bits])
        return m
