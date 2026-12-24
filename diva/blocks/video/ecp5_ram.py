"""ECP5 block RAMs that use the RAM's own output register: `BlockRAM`, a simple dual-port RAM
(1024 to 16384 words), and `BlockROM`, a table with two read ports.

Yosys maps an Amaranth memory to DP16KD without its output register, and the RAM's clock-to-out
without it (~4.3 ns) leaves little of a 185 MHz cycle. These instantiate the DP16KDs with
`REGMODE = OUTREG`, and any initial contents in their INITVAL parameters, on a platform build; in
simulation each is a `Memory` followed by a register, with the same two-cycle read latency.
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.memory import Memory
from amaranth.lib.wiring import In, Out

__all__ = ["BlockRAM", "BlockROM", "initvals"]


def initvals(words, width=9):
    """DP16KD INITVAL_00..3F for 2048 × 9 or 1024 × 18 contents: the bits laid out linearly
    (word a, bit b at a·`width` + b), each INITVAL sixteen 18-bit words, each padded to 20 bits."""
    bits = []
    for w in words:
        bits += [(w >> b) & 1 for b in range(width)]
    bits += [0] * (18432 - len(bits))
    out = {}
    for k in range(64):
        chunk = bits[k * 288:(k + 1) * 288]
        v = 0
        for i in range(16):
            v |= sum(chunk[i * 18 + b] << b for b in range(18)) << (20 * i)
        out[f"p_INITVAL_{k:02X}"] = C(v, 320)
    return out


# Depth → the DP16KD's data width for it, and the low address bits it leaves unused.
_MODES = {1024: (18, 4), 2048: (9, 3), 4096: (4, 2), 8192: (2, 1), 16384: (1, 0)}


class BlockRAM(wiring.Component):
    def __init__(self, width, *, w_domain, r_domain, init=None, depth=2048):
        assert depth in _MODES
        assert not init or depth == 2048, "initial contents only in 2048 × 9 mode"
        self.DEPTH = depth
        self._width = width
        self._init = list(init) if init else []
        self._w, self._r = w_domain, r_domain
        super().__init__({
            "w_en":   In(1),
            "w_addr": In(depth.bit_length() - 1),
            "w_data": In(width),
            "r_addr": In(depth.bit_length() - 1),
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

        dw, low = _MODES[self.DEPTH]
        for n in range(0, self._width, dw):
            bits = min(dw, self._width - n)
            dout = Signal(18, name=f"dout{n // dw}")
            din = Cat(self.w_data[n:n + bits], C(0, 18 - bits))
            ports = {
                "p_DATA_WIDTH_A": dw, "p_DATA_WIDTH_B": dw,
                "p_REGMODE_A": "NOREG", "p_REGMODE_B": "OUTREG",
                "p_WRITEMODE_A": "NORMAL", "p_WRITEMODE_B": "NORMAL",
                "p_CSDECODE_A": "0b000", "p_CSDECODE_B": "0b000",
                "p_GSR": "DISABLED",
                "i_CLKA": ClockSignal(self._w), "i_CLKB": ClockSignal(self._r),
                "i_CEA": 1, "i_OCEA": 1, "i_WEA": self.w_en, "i_RSTA": 0,
                "i_CEB": 1, "i_OCEB": 1, "i_WEB": 0, "i_RSTB": 0,
            }
            # The address is AD[13:low]; in 18-bit mode AD[1:0] are byte enables (both on).
            for b in range(14):
                ports[f"i_ADA{b}"] = self.w_addr[b - low] if b >= low else int(dw == 18 and b < 2)
                ports[f"i_ADB{b}"] = self.r_addr[b - low] if b >= low else 0
            for b in range(3):
                ports[f"i_CSA{b}"] = 0
                ports[f"i_CSB{b}"] = 0
            for b in range(18):
                ports[f"i_DIA{b}"] = din[b]
                ports[f"i_DIB{b}"] = 0
                ports[f"o_DOB{b}"] = dout[b]
            if self._init:
                ports.update(initvals([(w >> n) & ((1 << bits) - 1) for w in self._init]))
            m.submodules[f"ram{n // dw}"] = Instance("DP16KD", **ports)
            m.d.comb += self.r_data[n:n + bits].eq(dout[:bits])
        return m


class BlockROM(wiring.Component):
    """A table of up to 1024 × 18 bits in one block RAM, with two read ports in ``sync``."""
    def __init__(self, width, init):
        assert width <= 18 and len(init) <= 1024
        self._width = width
        self._init = list(init)
        super().__init__({
            "addr": In(10).array(2),
            "data": Out(width).array(2),    # two cycles after addr
        })

    def elaborate(self, platform):
        m = Module()
        if platform is None:
            m.submodules.mem = mem = Memory(shape=self._width, depth=1024, init=self._init)
            for addr, out in zip(self.addr, self.data):
                rp = mem.read_port()
                m.d.comb += rp.addr.eq(addr)
                m.d.sync += out.eq(rp.data)
            return m

        ports = {"p_GSR": "DISABLED", **initvals(self._init, 18)}
        for side, addr, out in zip("AB", self.addr, self.data):
            dout = Signal(18, name=f"dout_{side.lower()}")
            ports |= {
                f"p_DATA_WIDTH_{side}": 18, f"p_REGMODE_{side}": "OUTREG",
                f"p_WRITEMODE_{side}": "NORMAL", f"p_CSDECODE_{side}": "0b000",
                f"i_CLK{side}": ClockSignal(), f"i_CE{side}": 1, f"i_OCE{side}": 1,
                f"i_WE{side}": 0, f"i_RST{side}": 0,
            }
            for b in range(14):
                ports[f"i_AD{side}{b}"] = addr[b - 4] if b >= 4 else 0
            for b in range(3):
                ports[f"i_CS{side}{b}"] = 0
            for b in range(18):
                ports[f"i_DI{side}{b}"] = 0
                ports[f"o_DO{side}{b}"] = dout[b]
            m.d.comb += out.eq(dout)
        m.submodules.rom = Instance("DP16KD", **ports)
        return m
