"""TMDS (DVI 1.0 section 3.3.3) encoder.

Derived from LiteX's ``litex.soc.cores.code_tmds.TMDSEncoder`` and re-pipelined for high fabric
clock rates. Differences from the LiteX version:

* The XOR/XNOR chain is computed as a prefix-XOR of the input (``P[i] = d[0] ^ ... ^ d[i]``)
  followed by a constant mask, which lets it run in parallel with the "number of ones" decision
  instead of after it.
* Running disparity is always even and bounded to [-8, +8], so it is stored halved in a 4-bit
  signed register (LiteX uses 6 bits).
* All three branches of the spec's final encoding step collapse to a single ``invert`` decision.
  Every term that does not depend on the running disparity (both candidate disparity deltas and
  both candidate output words, including the control token) is precomputed a stage earlier, so
  the only loop-carried path is: zero-detect/sign-compare -> select -> 4-bit add.

The encoder is a chain of zero-latency ``StreamStage``s on ``lib.stream`` ports::

    TMDSPrefixXor -> TMDSMinimize -> TMDSClassify -> TMDSSelect -> TMDSBalance

each ``BufferValid()`` with a ``StreamBuffer`` behind it, so the placement of the pipeline
registers is decided where the stages are chained (the ``Pipeline`` dict in
``TMDSEncoder.__init__``), not inside them. The input is not registered: the first stage's
prefix XOR and XNOR decision work straight from the driver's ``i.payload``, and a driver that
needs the encoder's inputs registered puts a ``StreamBuffer`` in front. The stages hold no
registers on the stream path; the only state anywhere is the running disparity in
``TMDSBalance``. With an always-ready sink the buffers are free-running registers qualified by
``valid`` and the only clock enable is on that disparity register, which lets the encoder run in
the fast SERDES clock domain with a pixel strobe. Every <=8-input
arithmetic term is an ``Array`` lookup indexed by its inputs, i.e. a truth table, which keeps
yosys from building carry chains for it.
"""

from amaranth import *
from amaranth.lib import data

from diva.blocks.stream.pipeline import BufferValid, Pipeline
from diva.blocks.stream.stage import StreamStage


__all__ = [
    "CONTROL_TOKENS", "TMDSInput",
    "TMDSPrefixXor", "TMDSMinimize", "TMDSClassify", "TMDSSelect", "TMDSBalance",
    "TMDSEncoder", "TMDSReferenceEncoder", "tmds_decode",
]


# Indexed by {c1, c0}.
CONTROL_TOKENS = [0b1101010100, 0b0010101011, 0b0101010100, 0b1010101011]

# The invert decision depends on the running disparity only through its sign, so the stages
# ahead of the disparity loop compute one candidate per class: name -> sign.
CLASSES = {"zero": 0, "pos": 1, "neg": -1}


def _per_class(shape):
    return data.StructLayout({name: shape for name in CLASSES})


# Payloads at the stage boundaries.
TMDSInput  = data.StructLayout({"data": 8, "c": 2, "de": 1})
Prefixed   = data.StructLayout({"prefix": 8, "xnor": 1, "c": 2, "de": 1})
Minimized  = data.StructLayout({"qm": 9, "n1lo": 3, "n1hi": 3, "c": 2, "de": 1})
Classified = data.StructLayout({
    "inv":      _per_class(1),
    "delta":    _per_class(signed(4)),
    "word_inv": 10,
    "word_non": 10,
    "de":       1,
})


def selected_layout(lookahead):
    """``TMDSSelect`` output: the output word per class plus either the next disparity for each
    of its 9 possible values (``lookahead``) or the per-class deltas and ``de``."""
    if lookahead:
        return data.StructLayout({"word": _per_class(10), "next": data.ArrayLayout(signed(4), 9)})
    return data.StructLayout({"word": _per_class(10), "delta": _per_class(signed(4)), "de": 1})


class TMDSPrefixXor(StreamStage):
    """Prefix XOR of the data and the XOR/XNOR decision, in parallel.

    The decision is an 8-input boolean function, looked up as a truth table rather than
    popcount + compare.
    """
    def __init__(self):
        super().__init__(TMDSInput, Prefixed)

    def compute(self, m, i, o):
        m.d.comb += [
            o.prefix.eq(Cat(i.data[:k + 1].xor() for k in range(8))),
            o.xnor.eq(Array(_use_xnor(d) for d in range(256))[i.data]),
            o.c.eq(i.c),
            o.de.eq(i.de),
        ]


class TMDSMinimize(StreamStage):
    """The transition-minimised word q_m, and the number of ones in each nibble of q_m[0:8].

    q_m[i] = q_m[i-1] ^ d[i] ^ xnor  ==>  q_m[i] = P[i] ^ (xnor & (i is odd)).
    Each nibble count is a 5-input function of (P nibble, xnor): one PFU per output bit.
    """
    def __init__(self):
        super().__init__(Prefixed, Minimized)

    def compute(self, m, i, o):
        qm = i.prefix ^ Mux(i.xnor, 0b10101010, 0)
        nibble_count = [bin(v ^ (0b1010 if x else 0)).count("1")
                        for x in range(2) for v in range(16)]
        m.d.comb += [
            o.qm.eq(Cat(qm, ~i.xnor)),
            o.n1lo.eq(Array(nibble_count)[Cat(i.prefix[0:4], i.xnor)]),
            o.n1hi.eq(Array(nibble_count)[Cat(i.prefix[4:8], i.xnor)]),
            o.c.eq(i.c),
            o.de.eq(i.de),
        ]


class TMDSClassify(StreamStage):
    """Per-class disparity update, and both candidate output words.

    With h = (n1q - n0q) / 2 = n1q - 4 and the running disparity also stored halved::

        invert:      delta = q_m[8] - h,      word = {1, q_m[8], ~q_m[0:8]}
        no invert:   delta = h - 1 + q_m[8],  word = {0, q_m[8],  q_m[0:8]}

    The invert decision only depends on the running disparity through its class (zero, positive,
    negative), so (invert, delta) is computed for each class. All of these are 7-input functions
    of (n1lo, n1hi, q_m[8]), looked up as truth tables. During blanking both candidate words are the
    control token, so the stages after this one need ``de`` only for the disparity reset.
    """
    def __init__(self):
        super().__init__(Minimized, Classified)

    def compute(self, m, i, o):
        qm8 = i.qm[8]
        sel = Cat(i.n1lo, i.n1hi, qm8)
        ctl = Signal(10)
        with m.Switch(i.c):
            for k, token in enumerate(CONTROL_TOKENS):
                with m.Case(k):
                    m.d.comb += ctl.eq(token)
        for name, sign in CLASSES.items():
            m.d.comb += [
                o.inv[name].eq(Array(_class_update(s, sign)[0] for s in range(128))[sel]),
                o.delta[name].eq(Array(_class_update(s, sign)[1] & 15 for s in range(128))[sel]),
            ]
        m.d.comb += [
            o.word_inv.eq(Mux(i.de, Cat(~i.qm[:8], qm8, 1), ctl)),
            o.word_non.eq(Mux(i.de, Cat( i.qm[:8], qm8, 0), ctl)),
            o.de.eq(i.de),
        ]


class TMDSSelect(StreamStage):
    """Output word for each disparity class, and either the look-ahead table (the next disparity
    for each of its 9 possible values) or the per-class deltas. Blanking resets the disparity,
    which is folded in here too."""
    def __init__(self, *, lookahead=True):
        self._lookahead = lookahead
        super().__init__(Classified, selected_layout(lookahead))

    def compute(self, m, i, o):
        for name in CLASSES:
            m.d.comb += o.word[name].eq(Mux(i.inv[name], i.word_inv, i.word_non))
        if self._lookahead:
            for c in _CNT_RANGE:
                m.d.comb += o.next[c + 4].eq(Mux(i.de, c + i.delta[_cnt_class(c)], 0))
        else:
            m.d.comb += [
                o.delta.eq(i.delta),
                o.de.eq(i.de),
            ]


class TMDSBalance(StreamStage):
    """Running disparity loop and output select: the one stage with state.

    ``cnt`` holds half the DVI spec's running disparity, always in [-4, +4], and updates on every
    accepted pixel. Everything else about the loop was precomputed upstream, so the loop-carried
    path is the class decode of ``cnt``, a select and (without look-ahead) a 4-bit add.
    """
    def __init__(self, *, lookahead=True):
        self._lookahead = lookahead
        super().__init__(selected_layout(lookahead), 10)

    def compute(self, m, i, o):
        cnt = Signal(signed(4))
        cnt_zero = ~cnt[3] & ~cnt[2] & (cnt[:2] == 0)
        if self._lookahead:
            # The loop is a 9:1 mux indexed by itself, written as two 4:1 muxes on cnt[1:0]
            # (a LUT level plus PFUMX/L6MUX each) and a final 5-input select:
            #   cnt[3]            -> negative: -4..-1 = 0b11xx
            #   ~cnt[3] &  cnt[2] -> +4
            #   ~cnt[3] & ~cnt[2] -> 0..3
            neg_next = Array(i.next[c + 4] for c in (-4, -3, -2, -1))[cnt[:2]]
            pos_next = Array(i.next[c + 4] for c in (0, 1, 2, 3))[cnt[:2]]
            cnt_next = Mux(cnt[3], neg_next, Mux(cnt[2], i.next[4 + 4], pos_next))
        else:
            delta = Mux(cnt[3], i.delta.neg, Mux(cnt_zero, i.delta.zero, i.delta.pos))
            cnt_next = Mux(i.de, cnt + delta, 0)

        m.d.comb += o.eq(Mux(cnt[3], i.word.neg, Mux(cnt_zero, i.word.zero, i.word.pos)))
        with m.If(self.i.valid & self.i.ready):
            m.d.sync += cnt.eq(cnt_next)


class TMDSEncoder(Pipeline):
    """Pipelined TMDS encoder: the five stages, each with a ``StreamBuffer`` on its output, so
    ``latency`` is 5. The input is taken as is; register it in the driver if that path needs it.

    ``i`` carries one pixel per beat (``TMDSInput``: 8-bit ``data``, 2-bit control ``c``, ``de``);
    ``o`` carries its 10-bit symbol, transmitted LSB first, ``latency`` cycles later. The
    pipeline is free-running while ``o.ready`` is held high (as the DVI core does: a pixel is a
    ``valid`` beat on a strobe) and stalls beat-for-beat otherwise; ``ready`` is combinational
    from ``o`` back to ``i``.
    """
    def __init__(self, *, lookahead=True):
        super().__init__({
            "prefix":   BufferValid()(TMDSPrefixXor()),
            "minimize": BufferValid()(TMDSMinimize()),
            "classify": BufferValid()(TMDSClassify()),
            "select":   BufferValid()(TMDSSelect(lookahead=lookahead)),
            "balance":  BufferValid()(TMDSBalance(lookahead=lookahead)),
        })


def _use_xnor(data):
    n1d = bin(data).count("1")
    return int(n1d > 4 or (n1d == 4 and not data & 1))


_CNT_RANGE = range(-4, 5)


def _cnt_class(cnt):
    return "zero" if cnt == 0 else "pos" if cnt > 0 else "neg"


def _class_update(sel, cnt_sign):
    """(invert, delta) for a pixel with nibble counts/q_m[8] packed in ``sel``, given the sign of
    the (halved) running disparity. Mirrors the DVI flowchart."""
    q8 = sel >> 6
    h = (sel & 7) + ((sel >> 3) & 7) - 4
    if cnt_sign == 0 or h == 0:
        invert = 1 - q8
    else:
        invert = int((cnt_sign > 0) == (h > 0))
    delta = (q8 - h) if invert else (h - 1 + q8)
    return invert, delta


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
