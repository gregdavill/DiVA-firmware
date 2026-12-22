"""Render a TrueType font into the firmware's anti-aliased glyph table (app/font.c):

    python diva/fw/tools/make_font.py [--font F] [--weight W] [--size PX] > diva/fw/app/font.c
    python diva/fw/tools/make_font.py --mono > diva/fw/app/mono.c

By default Noto Sans at weight 700 (Bold), 16 px on a 21-pixel line, as FONT; with --mono,
Noto Sans Mono the same, as MONO, for numbers and identifiers. They come from the flake's
$DIVA_FONT_DIR and are under the SIL Open Font Licence 1.1. Both sit on the same baseline, so
that a label and its value on a line do. Codes 0x20-0x7E are ASCII; SYMBOLS adds menu symbols in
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

LINE = 21
BASELINE = 16
SYMBOLS = {0x01: 0x2190, 0x02: 0x2192, 0x03: 0x25B2, 0x04: 0x25BC, 0x05: 0x2022,
           0x06: 0x00B0, 0x07: 0x2713}    # ← → ▲ ▼ • ° ✓
NAMES = {0x01: "LEFT", 0x02: "RIGHT", 0x03: "UP", 0x04: "DOWN", 0x05: "BULLET",
         0x06: "DEGREE", 0x07: "CHECK"}


def open_face(path, weight):
    face = freetype.Face(str(path))
    try:
        axes = face.get_variation_info().axes
    except freetype.FT_Exception:
        return face                     # one weight only
    face.set_var_design_coords([weight if a.tag == "wght" else a.default for a in axes])
    return face


def render(faces, size):
    """`faces`: the font, then those to take the symbols it lacks from."""
    for f in faces:
        f.set_pixel_sizes(0, size)
    face = faces[0]
    glyphs = {}
    for code in range(0x01, 0x7F):
        cp = SYMBOLS.get(code, code if code >= 0x20 else None)
        face = next((f for f in faces if cp and f.get_char_index(cp)), None)
        if face is None:
            continue
        face.load_char(cp, freetype.FT_LOAD_RENDER | freetype.FT_LOAD_TARGET_LIGHT)
        g = face.glyph
        bm = g.bitmap
        rows = [[(bm.buffer[y * bm.pitch + x] * 15 + 127) // 255 for x in range(bm.width)]
                for y in range(bm.rows)]
        top = BASELINE - g.bitmap_top
        # Clip to the line.
        while rows and top < 0:
            rows.pop(0)
            top += 1
        while rows and top + len(rows) > LINE:
            rows.pop()
        glyphs[code] = dict(advance=(g.advance.x + 32) >> 6, x=g.bitmap_left, y=top,
                            w=bm.width if rows else 0, rows=rows)
    return glyphs


def pack(rows, w):
    out = bytearray()
    for r in rows:
        r = r + [0] * (w % 2)
        for x in range(0, len(r), 2):
            out.append(r[x] | r[x + 1] << 4)
    return bytes(out)


def copyright_of(face):
    for i in range(face.sfnt_name_count):
        n = face.get_sfnt_name(i)
        if n.name_id == 0 and n.platform_id == 3:
            return n.string.decode("utf-16-be")
    raise SystemExit("the font names no copyright holder")


def emit(glyphs, font_name, faces, symbol):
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
           *(f" * {f.family_name.decode()}: {copyright_of(f)}" for f in faces),
           " * licensed under the SIL Open Font License, Version 1.1 (https://openfontlicense.org). */",
           '#include "font.h"', "",
           f"const struct font {symbol} = {{ {LINE}, {BASELINE}, {{"]
    for code, (adv, w, h, x, y, off) in enumerate(entries):
        c = chr(code) if 0x20 < code < 0x7F and chr(code) not in "\\'" else f"{code:#04x}"
        out.append(f"    {{ {adv:2}, {w:2}, {h:2}, {x:2}, {y:2}, {off:5} }},  /* {c} */")
    out.append("}, {")
    for i in range(0, len(data), 16):
        out.append("    " + ", ".join(f"0x{b:02x}" for b in data[i:i + 16]) + ",")
    out.append("} };")
    return "\n".join(out) + "\n"


def preview(glyphs, path, text):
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
    ap.add_argument("--mono", action="store_true", help="Noto Sans Mono, as MONO")
    ap.add_argument("--font", type=Path)
    ap.add_argument("--weight", type=int, default=700, help="for a variable font")
    ap.add_argument("--size", type=int, default=16)
    ap.add_argument("--name", help="the C symbol (default FONT, or MONO with --mono)")
    ap.add_argument("--preview", type=Path)
    args = ap.parse_args()
    noto = Path(os.environ.get("DIVA_FONT_DIR", "."))
    args.font = args.font or noto / ("NotoSansMono.ttf" if args.mono else "NotoSans.ttf")
    args.name = args.name or ("MONO" if args.mono else "FONT")
    # The symbols a font lacks: the arrows (faint: at their heaviest) and the tick.
    faces = [open_face(args.font, args.weight), open_face(noto / "NotoSansSymbols.ttf", 900),
             open_face(noto / "NotoSansSymbols2-Regular.otf", args.weight)]
    glyphs = render(faces, args.size)
    if args.preview:
        preview(glyphs, args.preview,
                "Colour Palette  [ Ironbow ]  AGC: Equalise \x01\x02\x03\x04\x05 36.6\x06C \x07 gjpqy")
    name = f"{faces[0].family_name.decode()} {args.weight}, {args.size} px"
    sys.stdout.write(emit(glyphs, name, faces, args.name))


if __name__ == "__main__":
    main()
