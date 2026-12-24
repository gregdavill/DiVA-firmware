"""Build `amaranth_soc.csr` registers from a SystemRDL description.

Parse a `.rdl` file, create the CSR registers automatically, and install them on
the owning peripheral as `owner.regs.<snake_case_name>` (the registers) and
`owner.addrs.<snake_case_name>` (their word addresses). Field access then follows
`amaranth_soc.csr`:

    owner.regs.<reg>.f.<field>.data     # stored value of a writable (rw/w) field
    owner.regs.<reg>.f.<field>.r_data   # drive the read value of a read-only (r) field

Usage inside a `wiring.Component.__init__`::

    rdl = RdlBuilder(self, Path(__file__).parent / "timer.rdl")
    self._bridge = csr.Bridge(rdl.as_memory_map())

Storing register definitions in this way is intended to assist with creating a
single source of truth for register defintions, in a format which can be parsed for 
documentation / software enablement without bringing amaranth as a dependancy for 
non gateware tasks. (Technically we're just switching it for the RDL compiler...)
"""

import re
from pathlib import Path
from types import SimpleNamespace

from systemrdl import RDLCompiler
from systemrdl.node import AddrmapNode, RegNode

from amaranth.utils import ceil_log2
from amaranth_soc import csr

__all__ = ["RdlBuilder"]

_PAD = csr.action.ResR0W0   # reserved padding: reads 0, ignores writes

_ACTION = {
    "r":  csr.action.R,
    "w":  csr.action.W,
    "rw": csr.action.RW,
}


class RdlBuilder:
    def __init__(self, owner, rdl_path, *, addr_width=None, data_width=32, granularity=8,
                 parameters=None, top=None):
        """`addr_width`: the register window's, else what the registers need."""
        rdlc = RDLCompiler()
        rdlc.compile_file(str(rdl_path))
        addrmap = next(n for n in rdlc.elaborate(top_def_name=top,
                                                 parameters=parameters or {}).children()
                       if isinstance(n, AddrmapNode))

        self.rdl_type = addrmap.inst.original_def.type_name

        # unroll=True expands register arrays (e.g. `clicint[N]`) into one node per
        # element; scalar registers are unaffected.
        reg_nodes = sorted((n for n in addrmap.children(unroll=True)
                            if isinstance(n, RegNode)),
                           key=lambda n: n.address_offset)

        byte_to_unit = 8 // granularity
        word_bytes   = data_width // 8
        if addr_width is None:
            addr_width = ceil_log2(addrmap.size // word_bytes)
        self._builder = csr.Builder(addr_width=addr_width, data_width=data_width,
                                    granularity=granularity)
        regs, addrs = {}, {}
        for node in reg_nodes:
            fields, access = self._build_fields(node)
            reg = csr.Register(fields=fields, access=access)
            name = self._snake(node.inst_name)
            if node.current_idx:                         # array element -> name_<i>
                name += "_" + "_".join(str(i) for i in node.current_idx)
            self._builder.add(name, reg, offset=node.address_offset * byte_to_unit)
            regs[name]  = reg
            addrs[name] = node.address_offset // word_bytes
        owner.regs  = SimpleNamespace(**regs)
        owner.addrs = SimpleNamespace(**addrs)

    def as_memory_map(self):
        return self._builder.as_memory_map()

    @staticmethod
    def _snake(name):
        s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
        s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s)
        return s.lower()

    def _build_fields(self, reg_node):
        """Return `(fields_dict, access_str)` for one RDL register, padding gaps."""
        fields, bit_pos, pad_idx, writable = {}, 0, 0, False
        for f in sorted(reg_node.fields(), key=lambda f: f.low):
            if f.low > bit_pos:                          # gap before this field
                fields[f"_pad{pad_idx}"] = csr.Field(_PAD, f.low - bit_pos)
                pad_idx += 1
            action = _ACTION[f.get_property("sw").name]
            if action is csr.action.RW:
                writable = True
                fields[f.inst_name] = csr.Field(action, f.width,
                                                init=f.get_property("reset") or 0)
            else:
                writable |= action is csr.action.W
                fields[f.inst_name] = csr.Field(action, f.width)
            bit_pos = f.high + 1
        width = reg_node.get_property("regwidth")
        if bit_pos < width:                              # trailing padding, to the RDL width
            fields[f"_pad{pad_idx}"] = csr.Field(_PAD, width - bit_pos)
        return fields, ("rw" if writable else "r")
