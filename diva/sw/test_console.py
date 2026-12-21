"""The log decoder against a real firmware build's ELF and hand-made records."""

import shutil
import subprocess
from pathlib import Path

import pytest

from diva.sw.console import Decoder, cformat, WORDS
from diva.sw.elf import Elf

FW = Path(__file__).resolve().parents[1] / "fw"


def test_cformat():
    class NoElf:
        def string_at(self, a):
            return "flash" if a == 0x20000010 else None
    assert cformat("a %u b %d %08x %X\n", [7, 0xFFFFFFFE, 0xBEEF, 255], NoElf()) == \
        "a 7 b -2 0000beef FF\n"
    assert cformat("%s/%s %c%%", [0x20000010, 4, 65], NoElf()) == "flash/<0x4> A%"


@pytest.mark.skipif(not shutil.which("clang") or not shutil.which("ld.lld"),
                    reason="needs the flake's LLVM")
def test_decode_firmware(tmp_path):
    subprocess.run(["make", "-C", str(FW), f"BUILD={tmp_path}"], check=True,
                   capture_output=True)
    boot = Elf(tmp_path / "boot.elf")
    strings = boot.sections[".logstr"]
    assert b"boot: DiVA %08x\n" in strings
    # The image itself holds none of it.
    assert b"boot: DiVA" not in (tmp_path / "boot.bin").read_bytes()
    off = strings.index(b"boot: DiVA %08x\n")
    off2 = strings.index(b"hyperram: 65536-word test, %u errors\n")
    records = [0xA1000000 | off, 0x12345678, 0xA1000000 | off2, 0]
    dec = Decoder({0: boot})
    ring = (records + [0] * WORDS)[:WORDS]
    text, since = dec.decode(ring, 4, 0)
    assert text == "boot: DiVA 12345678\nhyperram: 65536-word test, 0 errors\n"
    assert since == 4
    # A record whose arguments are not all written yet waits.
    text, since = dec.decode(ring, 3, 0)
    assert text == "boot: DiVA 12345678\n" and since == 2
