"""The CPU core, with its CLIC, running clic_test.c: Yosys makes a C++ model of them (CXXRTL)."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from amaranth import *
from amaranth.back import rtlil
from amaranth.lib import wiring
from amaranth_soc import wishbone
from amaranth_soc.wishbone.sram import WishboneSRAM

from diva.blocks.cpu.vexriscv import VERILOG, VexRiscv
from diva.soc.memory_map import memory_map

FW = Path(__file__).parents[3] / "fw"
RAM_WORDS = 0x1000

DRIVER = """
#include <cstdio>
#include "model.h"
int main() {
    cxxrtl_design::p_top top;
    for (unsigned n = 0; n < 400000; n++) {
        top.p_rst.set<bool>(n < 4);
        top.p_clk.set<bool>(false); top.step();
        top.p_clk.set<bool>(true); top.step();
        if (unsigned done = top.p_done.get<unsigned>()) {
            printf("%u\\n", done);
            return 0;
        }
    }
    printf("0\\n");
}
"""
LINK = """
ENTRY(_start)
SECTIONS {
    . = 0;
    .text : { *(.text.start) *(.text .text.*) *(.rodata .rodata.*) *(.data .data.*) }
    .bss : { *(.bss .bss.* .sbss .sbss.*) }
    /DISCARD/ : { *(.comment) *(.riscv.attributes) }
}
"""
START = """
.section .text.start
.global _start
_start: li sp, 0x4000
        j main
"""


class Harness(Elaboratable):
    """The core, 16 KiB of RAM at 0, and two registers: 0xF000_0000, the result, and
    0xF000_0004, the interrupts' inputs."""
    def __init__(self, program):
        self.program = program
        self.done = Signal(32)

    def elaborate(self, platform):
        m = Module()
        interrupts = memory_map().interrupts
        m.submodules.cpu = cpu = VexRiscv(interrupts=interrupts)
        m.submodules.ram = ram = WishboneSRAM(size=4 * RAM_WORDS, data_width=32, granularity=8,
                                              init=self.program)
        m.submodules.arbiter = arbiter = wishbone.Arbiter(addr_width=30, data_width=32,
                                                          granularity=8)
        for bus in (cpu.dbus, cpu.ibus):
            arbiter.add(wiring.flipped(wiring.flipped(bus)))
        bus, lines, ack = arbiter.bus, Signal(32), Signal()
        io = bus.adr[-4:] == 0xF
        m.d.comb += [
            ram.wb_bus.cyc.eq(bus.cyc & ~io), ram.wb_bus.stb.eq(bus.stb), ram.wb_bus.we.eq(bus.we),
            ram.wb_bus.adr.eq(bus.adr), ram.wb_bus.sel.eq(bus.sel),
            ram.wb_bus.dat_w.eq(bus.dat_w),
            bus.dat_r.eq(Mux(io, lines, ram.wb_bus.dat_r)), bus.ack.eq(Mux(io, ack, ram.wb_bus.ack)),
        ]
        m.d.sync += ack.eq(bus.cyc & bus.stb & io & ~ack)
        with m.If(bus.cyc & bus.stb & bus.we & io & ~ack):
            with m.If(bus.adr[0]):
                m.d.sync += lines.eq(bus.dat_w)
            with m.Else():
                m.d.sync += self.done.eq(bus.dat_w)
        for name, n in interrupts.items():
            m.d.comb += getattr(cpu.irq, name).eq(lines[n])
        return m


def sh(*args, cwd):
    r = subprocess.run([str(a) for a in args], cwd=cwd, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


@pytest.mark.skipif(not all(map(shutil.which, ("yosys", "clang", "ld.lld", "llvm-objcopy"))),
                    reason="needs yosys and LLVM")
def test_clic(tmp_path):
    from diva.sw.header import header
    source = Path(__file__).with_name("clic_test.c")
    (tmp_path / "regs.h").write_text(header())
    (tmp_path / "start.S").write_text(START)
    (tmp_path / "link.ld").write_text(LINK)
    (tmp_path / "main.cc").write_text(DRIVER)
    sh("clang", "--target=riscv32-unknown-elf", "-march=rv32im_zicsr_zifencei", "-mabi=ilp32",
       "-mcmodel=medany", "-O1", "-ffreestanding", "-nostdlib", "-Wall", "-Wextra", "-std=gnu11",
       "-I", FW / "common", "-I", ".", "-c", source, "start.S", cwd=tmp_path)
    sh("ld.lld", "-T", "link.ld", "clic_test.o", "start.o", "-o", "test.elf", cwd=tmp_path)
    sh("llvm-objcopy", "-O", "binary", "test.elf", "test.bin", cwd=tmp_path)
    image = (tmp_path / "test.bin").read_bytes()
    image += bytes(-len(image) % 4)
    assert len(image) < 4 * RAM_WORDS - 1024

    dut = Harness([int.from_bytes(image[i:i + 4], "little") for i in range(0, len(image), 4)])
    (tmp_path / "top.il").write_text(rtlil.convert(dut, ports=[dut.done]))
    sh("yosys", "-q", "-p", f"read_verilog {VERILOG}; read_rtlil top.il; hierarchy -top top; "
       "write_cxxrtl -O6 -g0 -header model.cc", cwd=tmp_path)
    runtime = Path(sh("yosys-config", "--datdir", cwd=tmp_path).strip()) / "include/backends/cxxrtl/runtime"
    sh(os.environ.get("HOSTCXX", "c++"), "-std=c++14", "-O1", "-w", "-I", runtime, "-I", ".",
       "main.cc", "model.cc", "-o", "model", cwd=tmp_path)
    line = int(sh("./model", cwd=tmp_path))
    failed = source.read_text().splitlines()[line - 1].strip() if line > 1 else "it did not end"
    assert line == 1, f"clic_test.c:{line}: {failed}"
