"""TMDS (DVI 1.0 section 3.3.3) encoder, by table look-up.

Everything about a symbol that does not depend on the pixels before it comes from a precomputed 
block RAM table (`Entry`), addressed by ``de`` and the colour, or in blanking the control bits:

* the transition-minimised word q_m;
* invert decision, for each disparity (zero, positive, negative)
* ones surplus in q_m

A control token is an entry like any other, whose three invert decisions agree, and which clears
the disparity.

What is left in logic, per channel, is the running disparity and the inversion (`TMDSBalance`).
The disparity is always even and within [-8, +8], so it is stored halved, in 4 bits.
"""

from amaranth import *
from amaranth.lib import data, wiring
from amaranth.lib.wiring import In, Out

from diva.blocks.video.ecp5_ram import BlockROM


__all__ = [
    "CONTROL_TOKENS", "TMDSInput", "TMDSBalance", "TMDSEncoder", "TMDSReferenceEncoder",
    "tmds_decode",
]


# Indexed by {c1, c0}.
CONTROL_TOKENS = [0b1101010100, 0b0010101011, 0b0101010100, 0b1010101011]

TMDSInput = data.StructLayout({"data": 8, "c": 2, "de": 1})

Entry = data.StructLayout({
    "qm":      9,           # symbol[0:9], before any inversion of [0:8]
    "inv":     data.StructLayout({"zero": 1, "pos": 1, "neg": 1}),  # by the disparity's sign
    "surplus": signed(4),   # (ones - zeroes in q_m[0:8]) / 2
    "clear":   1,           # a control token: the disparity starts again from zero
})


def _data_entry(byte):
    ones = byte.bit_count()
    xnor = ones > 4 or (ones == 4 and not byte & 1)
    qm = byte & 1
    for i in range(1, 8):
        qm |= ((qm >> (i - 1) ^ byte >> i ^ xnor) & 1) << i
    surplus = qm.bit_count() - 4
    # With no disparity to correct, or none to correct it with, q_m[8] decides.
    return {
        "qm":      qm | (not xnor) << 8,
        "inv":     {"zero": xnor,
                    "pos":  surplus > 0 if surplus else xnor,
                    "neg":  surplus < 0 if surplus else xnor},
        "surplus": surplus,
        "clear":   0,
    }


def _control_entry(c):
    token = CONTROL_TOKENS[c]
    inv = token >> 9
    return {
        "qm":      (token & 0x1ff) ^ (0xff if inv else 0),
        "inv":     {"zero": inv, "pos": inv, "neg": inv},
        "surplus": 0,
        "clear":   1,
    }


def _table():
    """Indexed by {de, data} for a colour, and by c in blanking."""
    entries = [_control_entry(k & 3) for k in range(256)] + [_data_entry(k) for k in range(256)]
    return [Entry.const(e).as_value().value for e in entries]


class TMDSBalance(wiring.Component):
    """One channel's running disparity, and the inversion that keeps it near zero.

    ``o`` follows ``entry`` by a cycle, and the disparity by another, so ``valid`` must not be high
    on two cycles in a row.
    """
    entry: In(Entry)
    valid: In(1)
    o:     Out(10)

    def elaborate(self, platform):
        m = Module()
        e = self.entry
        cnt = Signal(signed(4))     # half the DVI specification's running disparity
        inv = Signal()
        m.d.comb += inv.eq(Mux(cnt[3], e.inv.neg, Mux(cnt == 0, e.inv.zero, e.inv.pos)))

        delta = Signal(signed(4))
        clear = Signal()
        update = Signal()
        qm8 = e.qm[8]
        m.d.sync += [
            self.o.eq(Cat(e.qm[:8] ^ inv.replicate(8), qm8, inv)),
            delta.eq(Mux(inv, qm8 - e.surplus, e.surplus - 1 + qm8)),
            clear.eq(e.clear),
            update.eq(self.valid),
        ]
        with m.If(update):
            m.d.sync += cnt.eq(Mux(clear, 0, cnt + delta))
        return m


class TMDSEncoder(wiring.Component):
    """``channels`` TMDS encoders, two to a block RAM.

    ``i`` is one pixel (each channel's 8-bit ``data``, 2-bit control ``c`` and ``de``), taken when
    ``valid`` is high, which it must not be on two cycles in a row. ``o``, transmitted LSB first,
    is its symbols ``LATENCY`` cycles later, with ``o_valid``. There is no back-pressure.
    """
    LATENCY = 4     # the address register, two in the block RAM, and `TMDSBalance`

    def __init__(self, channels):
        self.channels = channels
        super().__init__({
            "valid":   In(1),
            "i":       In(data.ArrayLayout(TMDSInput, channels)),
            "o_valid": Out(1),
            "o":       Out(data.ArrayLayout(10, channels)),
        })

    def elaborate(self, platform):
        m = Module()

        valid = Signal(self.LATENCY)
        m.d.sync += valid.eq(Cat(self.valid, valid))
        m.d.comb += self.o_valid.eq(valid[-1])

        table = _table()
        for n in range(self.channels):
            if n % 2 == 0:
                rom = m.submodules[f"rom{n // 2}"] = BlockROM(Entry.size, table)
            i = self.i[n]
            addr = Signal(9, name=f"addr{n}")
            m.d.sync += addr.eq(Cat(Mux(i.de, i.data, i.c), i.de))
            balance = m.submodules[f"balance{n}"] = TMDSBalance()
            m.d.comb += [
                rom.addr[n % 2].eq(addr),
                balance.entry.eq(rom.data[n % 2]),
                balance.valid.eq(valid[-2]),
                self.o[n].eq(balance.o),
            ]
        return m


class TMDSReferenceEncoder:
    """Straight transcription of the DVI 1.0 encoder flowchart, used as a golden model."""
    def __init__(self):
        self.cnt = 0

    def __call__(self, data, c, de):
        if not de:
            self.cnt = 0
            return CONTROL_TOKENS[c]
        n1d = bin(data).count("1")
        use_xnor = n1d > 4 or (n1d == 4 and not data & 1)
        q_m = data & 1
        for i in range(1, 8):
            prev = (q_m >> (i - 1)) & 1
            bit = (data >> i) & 1
            q_m |= ((prev ^ bit ^ 1) if use_xnor else (prev ^ bit)) << i
        q_m |= (0 if use_xnor else 1) << 8
        n1q = bin(q_m & 0xff).count("1")
        n0q = 8 - n1q
        q_m8 = q_m >> 8
        low, inv_low = q_m & 0xff, ~q_m & 0xff
        if self.cnt == 0 or n1q == n0q:
            out = ((1 - q_m8) << 9) | (q_m8 << 8) | (low if q_m8 else inv_low)
            self.cnt += (n1q - n0q) if q_m8 else (n0q - n1q)
        elif (self.cnt > 0 and n1q > n0q) or (self.cnt < 0 and n0q > n1q):
            out = (1 << 9) | (q_m8 << 8) | inv_low
            self.cnt += 2 * q_m8 + n0q - n1q
        else:
            out = (q_m8 << 8) | low
            self.cnt += -2 * (1 - q_m8) + n1q - n0q
        return out


def tmds_decode(symbol):
    """Decode a 10-bit TMDS symbol. Returns ("ctl", c) or ("data", byte)."""
    if symbol in CONTROL_TOKENS:
        return ("ctl", CONTROL_TOKENS.index(symbol))
    word = symbol & 0xff
    if symbol & (1 << 9):
        word ^= 0xff
    data = word & 1
    for i in range(1, 8):
        bit = ((word >> i) ^ (word >> (i - 1))) & 1
        if not symbol & (1 << 8):
            bit ^= 1
        data |= bit << i
    return ("data", data)
