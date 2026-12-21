"""The host tools pack and unpack these registers by hand: their fields must be where the tools
put them (SystemRDL packs fields without explicit positions contiguously)."""

from systemrdl import RDLCompiler
from systemrdl.node import AddrmapNode

from diva.sw.wb import RDL_PATH

EXPECTED = {
    "VideoCtrl": {"enable": (0, 0), "source": (1, 1), "pattern_mode": (3, 2), "scale": (5, 4),
                  "bars": (6, 6)},
    "VideoSize": {"width": (10, 0), "height": (26, 16)},
    "VideoWindow": {"x0": (11, 0), "y0": (27, 16)},
    "ToneRange": {"lo": (15, 0), "gain": (31, 16)},
    "ToneLut": {"value": (7, 0), "addr": (25, 16)},
    "Palette": {"rgb": (23, 0), "addr": (31, 24)},
    "HistCtrl": {"lo": (15, 0), "shift": (19, 16)},
    "BosonRx": {"data": (7, 0), "valid": (8, 8)},
    **{name: dict(zip(fields, ((15, 0), (31, 16)))) for name, fields in (
        ("VideoIngest", ("good", "bad")), ("VideoWrite", ("written", "dropped")),
        ("VideoRead", ("frames", "abandoned")), ("VideoShow", ("shown", "late")),
        ("BosonStatus", ("frames", "overflow")), ("BosonErrors", ("short", "long")),
        ("HistFrames", ("frames", "missed")), ("HistRange", ("min", "max")))},
}


def test_layouts():
    rdlc = RDLCompiler()
    rdlc.compile_file(str(RDL_PATH))
    top = next(n for n in rdlc.elaborate().children() if isinstance(n, AddrmapNode))
    regs = {r.inst_name: {f.inst_name: (f.msb, f.lsb) for f in r.fields()}
            for r in top.children()}
    for name, fields in EXPECTED.items():
        assert regs[name] == fields, name
