"""DiVA's memory map, registers and constants, from `registers.rdl`: the one place they are
written down. The gateware (system.py), the host tools and the firmware's header
(`python -m diva.sw.header`) all take them from here.

    from diva.soc.memory_map import memory_map
    mm = memory_map()
    mm.blocks["hyperram"].base, mm.registers["Leds"].address, mm.registers["Leds"].fields["rgb"]
    mm.constants["REBOOT_KEY_BOOTLOADER"]

Constants (`constants`, the names the C header uses): `<BLOCK>_BASE` / `<BLOCK>_SIZE` for each
block of the memory map, `<REG>_<FIELD>_RESET` for each field's reset value, and
`<REG>_<FIELD>_<MEMBER>` for each member of a field's enum.
"""

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from systemrdl import RDLCompiler
from systemrdl.node import AddrmapNode, MemNode, RegNode

__all__ = ["RDL_PATH", "memory_map", "snake"]

RDL_PATH = Path(__file__).with_name("registers.rdl")


def snake(name):
    """CamelCase → SNAKE_CASE: `HrTestBase` → `HR_TEST_BASE`."""
    return "".join("_" + c if c.isupper() and i else c for i, c in enumerate(name)).upper()


@dataclass
class Field:
    name: str
    lsb: int
    width: int
    readable: bool
    writable: bool
    reset: int
    enum: dict            # member name → value
    desc: str = ""

    @property
    def mask(self):
        return (1 << self.width) - 1


@dataclass
class Register:
    name: str
    address: int          # the byte address, in the whole memory map
    fields: dict          # name → Field, in bit order
    readable: bool
    writable: bool


@dataclass
class Block:
    name: str
    base: int
    size: int
    writable: bool = True


@dataclass
class MemoryMap:
    blocks: dict = field(default_factory=dict)       # name → Block
    registers: dict = field(default_factory=dict)    # name → Register
    constants: dict = field(default_factory=dict)    # C name → value


@lru_cache(maxsize=None)
def memory_map(path=RDL_PATH, top="diva"):
    rdlc = RDLCompiler()
    rdlc.compile_file(str(path))
    root = rdlc.elaborate(top_def_name=top).top
    mm = MemoryMap()
    for node in root.children():
        if isinstance(node, MemNode):
            mm.blocks[node.inst_name] = Block(node.inst_name, node.absolute_address, node.size,
                                              node.is_sw_writable)
        elif isinstance(node, AddrmapNode):
            mm.blocks[node.inst_name] = Block(node.inst_name, node.absolute_address, node.size)
            for reg in node.children(unroll=True):
                if isinstance(reg, RegNode):
                    mm.registers[reg.inst_name] = _register(reg)
    for b in mm.blocks.values():
        mm.constants[f"{b.name.upper()}_BASE"] = b.base
        mm.constants[f"{b.name.upper()}_SIZE"] = b.size
    for r in mm.registers.values():
        for f in r.fields.values():
            prefix = f"{snake(r.name)}_{f.name.upper()}"
            mm.constants[f"{prefix}_RESET"] = f.reset
            for member, value in f.enum.items():
                mm.constants[f"{prefix}_{member.upper()}"] = value
    return mm


def _register(node):
    fields = {}
    for f in node.fields():
        enc = f.get_property("encode")
        fields[f.inst_name] = Field(
            f.inst_name, f.lsb, f.width, f.is_sw_readable, f.is_sw_writable,
            f.get_property("reset") or 0,
            {m.name: m.value for m in enc} if enc else {},
            f.get_property("desc") or "")
    return Register(node.inst_name, node.absolute_address, fields,
                    any(f.readable for f in fields.values()),
                    any(f.writable for f in fields.values()))
