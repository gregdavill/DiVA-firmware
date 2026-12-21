"""Render a TrueType font into the firmware's anti-aliased glyph table (app/font.c):

    python diva/fw/tools/make_font.py [--font F] [--face NAME] [--size PX] > diva/fw/app/font.c
    python diva/fw/tools/make_font.py --mono > diva/fw/app/mono.c

By default Inter (rsms.me/inter) Medium at 15 px on a 19-pixel line, from the flake's
$DIVA_FONT_DIR, as FONT; with --mono, JetBrains Mono (jetbrains.com/lp/mono) Medium from
$DIVA_MONO_FONT_DIR, as MONO, for numbers that change in place. Both are under the SIL Open
Font Licence 1.1. Codes 0x20-0x7E are ASCII; SYMBOLS adds menu symbols in
0x01-0x07. Each glyph is its ink box only, 4-bit coverage (0 none, 15 full), two pixels a
byte (the left one in the low nibble), rows padded to bytes.
"""

import argparse
import os
import struct
import sys
import zlib
from pathlib import Path

import freetype

LINE = 19
SYMBOLS = {0x01: 0x2190, 0x02: 0x2192, 0x03: 0x25B2, 0x04: 0x25BC, 0x05: 0x2022,
           0x06: 0x00B0, 0x07: 0x2713}    # ← → ▲ ▼ • ° ✓
NAMES = {0x01: "LEFT", 0x02: "RIGHT", 0x03: "UP", 0x04: "DOWN", 0x05: "BULLET",
         0x06: "DEGREE", 0x07: "CHECK"}


def open_face(path, name):
    n = 0
    while True:
        face = freetype.Face(str(path), index=n)
        style = face.style_name.decode()
        if style == name or face.num_faces == 1:
            return face
        n += 1
        if n >= face.num_faces:
            raise SystemExit(f"{path}: no face {name!r}")


def render(face, size):
    face.set_pixel_sizes(0, size)
    ascent = (face.size.ascender + 63) >> 6
    descent = (-face.size.descender + 63) >> 6
    baseline = (LINE - (ascent + descent)) // 2 + ascent
    glyphs = {}
    for code in range(0x01, 0x7F):
        cp = SYMBOLS.get(code, code if code >= 0x20 else None)
        if cp is None or face.get_char_index(cp) == 0:
            continue
        face.load_char(cp, freetype.FT_LOAD_RENDER | freetype.FT_LOAD_TARGET_LIGHT)
        g = face.glyph
        bm = g.bitmap
        rows = [[(bm.buffer[y * bm.pitch + x] * 15 + 127) // 255 for x in range(bm.width)]
                for y in range(bm.rows)]
        top = baseline - g.bitmap_top
        # Clip to the line.
        while rows and top < 0:
            rows.pop(0)
            top += 1
        while rows and top + len(rows) > LINE:
            rows.pop()
        glyphs[code] = dict(advance=(g.advance.x + 32) >> 6, x=g.bitmap_left, y=top,
                            w=bm.width if rows else 0, rows=rows)
    return glyphs, baseline


def pack(rows, w):
    out = bytearray()
    for r in rows:
        r = r + [0] * (w % 2)
        for x in range(0, len(r), 2):
            out.append(r[x] | r[x + 1] << 4)
    return bytes(out)


CREDITS = {
    "Inter": "Inter: Copyright (c) 2016 The Inter Project Authors (https://github.com/rsms/inter),",
    "JetBrains Mono": "JetBrains Mono: Copyright 2020 The JetBrains Mono Project Authors "
                      "(https://github.com/JetBrains/JetBrainsMono),",
}


def emit(glyphs, baseline, font_name, family, symbol):
    data = bytearray()
    entries = []
    for code in range(128):
        g = glyphs.get(code)
        if g is None:
            entries.append((0, 0, 0, 0, 0, 0))
            continue
        off = len(data)
        data += pack(g["rows"], g["w"])
        entries.append((g["advance"], g["w"], len(g["rows"]), g["x"], g["y"], off))
    out = [f"/* {font_name}, rendered by tools/make_font.py: do not edit.",
           " *",
           f" * {CREDITS[family]}",
           " * licensed under the SIL Open Font License, Version 1.1 (https://openfontlicense.org). */",
           '#include "font.h"', "",
           f"const struct font {symbol} = {{ {LINE}, {baseline}, {{"]
    for code, (adv, w, h, x, y, off) in enumerate(entries):
        c = chr(code) if 0x20 < code < 0x7F and chr(code) not in "\\'" else f"{code:#04x}"
        out.append(f"    {{ {adv:2}, {w:2}, {h:2}, {x:2}, {y:2}, {off:5} }},  /* {c} */")
    out.append("}, {")
    for i in range(0, len(data), 16):
        out.append("    " + ", ".join(f"0x{b:02x}" for b in data[i:i + 16]) + ",")
    out.append("} };")
    return "\n".join(out) + "\n"


def preview(glyphs, baseline, path, text):
    """A PNG of `text` (white on grey), to look at."""
    width = sum(glyphs.get(ord(c), {"advance": 0})["advance"] for c in text) + 8
    scale = 3
    img = [[40] * width for _ in range(LINE)]
    x = 4
    for c in text:
        g = glyphs.get(ord(c))
        if g is None:
            continue
        for yy, row in enumerate(g["rows"]):
            for xx, v in enumerate(row):
                px, py = x + g["x"] + xx, g["y"] + yy
                if 0 <= px < width and 0 <= py < LINE:
                    img[py][px] = 40 + (215 * v) // 15
        x += g["advance"]
    raw = b"".join(b"\0" + bytes(v for v in row for _ in range(scale)) * 1
                   for row in img for _ in range(scale))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width * scale,
                                                         LINE * scale, 8, 0, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
    Path(path).write_bytes(png)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mono", action="store_true", help="JetBrains Mono, as MONO")
    ap.add_argument("--font", type=Path)
    ap.add_argument("--face", default="Medium")
    ap.add_argument("--size", type=int)
    ap.add_argument("--name", help="the C symbol (default FONT, or MONO with --mono)")
    ap.add_argument("--preview", type=Path)
    args = ap.parse_args()
    if args.font is None:
        args.font = (Path(os.environ.get("DIVA_MONO_FONT_DIR", ".")) /
                     "truetype/JetBrainsMono-Medium.ttf" if args.mono else
                     Path(os.environ.get("DIVA_FONT_DIR", ".")) / "truetype/Inter.ttc")
    args.size = args.size or (14 if args.mono else 15)
    args.name = args.name or ("MONO" if args.mono else "FONT")
    face = open_face(args.font, args.face)
    glyphs, baseline = render(face, args.size)
    if args.preview:
        preview(glyphs, baseline, args.preview,
                "Colour Palette  [ Ironbow ]  AGC: Equalise \x01\x02\x03\x04\x05 36.6\x06C \x07 gjpqy")
    family = face.family_name.decode()
    name = f"{family} {face.style_name.decode()} {args.size} px"
    sys.stdout.write(emit(glyphs, baseline, name, family, args.name))


if __name__ == "__main__":
    main()
