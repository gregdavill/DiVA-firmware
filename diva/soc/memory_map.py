"""DiVA's memory map, registers and constants, from `diva/rdl/diva.rdl` and the peripherals' files it
includes: the one place they are written down. The gateware (system.py), the host tools and the
firmware's header (`python -m diva.sw.header`) all take them from here.

    from diva.soc.memory_map import memory_map
    mm = memory_map()
    mm.blocks["hyperram"].base, mm.registers["TimerCmp"].address
    mm.registers["SysLeds"].fields["rgb"]
    mm.peripherals["timer"].base, mm.peripherals["timer"].registers["Cmp"]
    mm.constants["SYS_REBOOT_KEY_BOOTLOADER"]
    mm.interrupts["timer"]

A register in `registers` is named for its peripheral's instance and itself: `Cmp` of `timer` is
`TimerCmp`, `Base` of `hr_test` is `HrTestBase`.

Constants (`constants`, the names the C header uses): `<BLOCK>_BASE` / `<BLOCK>_SIZE` for each
block of the memory map, `<REG>_<FIELD>_RESET` for each field's reset value, and
`<REG>_<FIELD>_<MEMBER>` for each member of a field's enum.

`interrupts`: the numbers of the CPU's interrupts, by name (`diva/rdl/blocks/clic.rdl`).
"""

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from systemrdl import RDLCompiler
from systemrdl.node import AddrmapNode, MemNode, RegNode

__all__ = ["RDL_PATH", "memory_map", "snake"]

RDL_PATH = Path(__file__).parents[1] / "rdl" / "diva.rdl"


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
class Peripheral:
    name: str             # its instance's
    type: str             # its RDL addrmap's
    base: int             # the byte address, in the whole memory map
    registers: dict = field(default_factory=dict)    # name in the peripheral → Register


@dataclass
class MemoryMap:
    blocks: dict = field(default_factory=dict)       # name → Block
    peripherals: dict = field(default_factory=dict)  # name → Peripheral, those of `csr`
    registers: dict = field(default_factory=dict)    # name → Register
    constants: dict = field(default_factory=dict)    # C name → value
    interrupts: dict = field(default_factory=dict)   # name → number


@lru_cache(maxsize=None)
def memory_map(path=RDL_PATH, top="diva"):
    root = _elaborate(path, top)
    mm = MemoryMap()
    for node in root.children():
        if isinstance(node, MemNode):
            mm.blocks[node.inst_name] = Block(node.inst_name, node.absolute_address, node.size,
                                              node.is_sw_writable)
        elif isinstance(node, AddrmapNode):
            mm.blocks[node.inst_name] = Block(node.inst_name, node.absolute_address, node.size)
            for sub in node.children():
                mm.peripherals[sub.inst_name] = p = Peripheral(
                    sub.inst_name, sub.inst.original_def.type_name, sub.absolute_address)
                prefix = "".join(w.capitalize() for w in sub.inst_name.split("_"))
                for reg in sub.children(unroll=True):
                    if isinstance(reg, RegNode):
                        r = _register(prefix + reg.inst_name, reg)
                        p.registers[reg.inst_name] = mm.registers[r.name] = r
    for b in mm.blocks.values():
        mm.constants[f"{b.name.upper()}_BASE"] = b.base
        mm.constants[f"{b.name.upper()}_SIZE"] = b.size
    for r in mm.registers.values():
        for f in r.fields.values():
            prefix = f"{snake(r.name)}_{f.name.upper()}"
            mm.constants[f"{prefix}_RESET"] = f.reset
            for member, value in f.enum.items():
                mm.constants[f"{prefix}_{member.upper()}"] = value
    pending = _elaborate(path, "clic_regs").get_child_by_name("Pending")
    mm.interrupts = {f.inst_name: f.lsb for f in pending.fields()}
    return mm


def _elaborate(path, top):
    rdlc = RDLCompiler()
    rdlc.compile_file(str(path))
    return rdlc.elaborate(top_def_name=top).top


def _register(name, node):
    fields = {}
    for f in node.fields():
        enc = f.get_property("encode")
        fields[f.inst_name] = Field(
            f.inst_name, f.lsb, f.width, f.is_sw_readable, f.is_sw_writable,
            f.get_property("reset") or 0,
            {m.name: m.value for m in enc} if enc else {},
            f.get_property("desc") or "")
    return Register(name, node.absolute_address, fields,
                    any(f.readable for f in fields.values()),
                    any(f.writable for f in fields.values()))
