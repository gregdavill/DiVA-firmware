"""Host tests of firmware logic (diva/fw/test): built with the host's C compiler."""

import os
import random
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from diva.sw.edid import decode

FW = Path(__file__).resolve().parents[1] / "fw"


@unittest.skipUnless(shutil.which(os.environ.get("HOSTCC", "cc")), "no host C compiler")
class FirmwareHostTestCase(unittest.TestCase):
    def test_agc_equalise_does_not_flash(self):
        with tempfile.TemporaryDirectory() as build:
            r = subprocess.run(["make", "-s", "-C", str(FW), f"BUILD={build}", "agc-test"],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn(": ok", r.stdout)

    def test_model(self):
        with tempfile.TemporaryDirectory() as build:
            r = subprocess.run(["make", "-s", "-C", str(FW), f"BUILD={build}", "model-test"],
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("model: ok", r.stdout)

    def test_board_uuid_and_splash_text(self):
        with tempfile.TemporaryDirectory() as build:
            r = subprocess.run(["make", "-s", "-C", str(FW), f"BUILD={build}", "text-test"],
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("text: ok", r.stdout)

    def test_histogram_columns(self):
        with tempfile.TemporaryDirectory() as build:
            r = subprocess.run(["make", "-s", "-C", str(FW), f"BUILD={build}", "histogram-test"],
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("histogram: ok", r.stdout)

    def test_widgets(self):
        with tempfile.TemporaryDirectory() as build:
            r = subprocess.run(["make", "-s", "-C", str(FW), f"BUILD={build}", "widgets-test"],
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("widgets: ok", r.stdout)

    def test_settings_eeprom(self):
        with tempfile.TemporaryDirectory() as build:
            r = subprocess.run(["make", "-s", "-C", str(FW), f"BUILD={build}", "settings-test"],
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("settings: ok", r.stdout)

    def test_i2c(self):
        with tempfile.TemporaryDirectory() as build:
            r = subprocess.run(["make", "-s", "-C", str(FW), f"BUILD={build}", "i2c-test"],
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("i2c: ok", r.stdout)

    def test_camera_start_up(self):
        with tempfile.TemporaryDirectory() as build:
            r = subprocess.run(["make", "-s", "-C", str(FW), f"BUILD={build}", "camera-test"],
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("camera: ok", r.stdout)

    def test_edid(self):
        with tempfile.TemporaryDirectory() as build:
            r = subprocess.run(["make", "-s", "-C", str(FW), f"BUILD={build}", "edid-test"],
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

            r = subprocess.run([f"{build}/display_test"], capture_output=True, text=True,
                               timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

            def parse(edids):
                """(valid, listed modes, preferred, choice, choice without the NCO, name)"""
                r = subprocess.run([f"{build}/edid_test"], capture_output=True, timeout=60,
                                   input=b"".join(struct.pack("<H", len(e)) + e for e in edids))
                self.assertEqual(r.returncode, 0, r.stderr)
                out = []
                for line in r.stdout.decode().splitlines():
                    f = line.split(" ", 5)
                    v, listed, pref, auto, auto_no_nco = map(int, f[:5])
                    out.append((v, {m for i, m in enumerate(MODES) if listed >> i & 1},
                                MODES[pref] if pref >= 0 else None, MODES[auto],
                                MODES[auto_no_nco], f[5]))
                self.assertEqual(len(out), len(edids))
                return out

            dell = (FW / "test/edid/dell-u2723qe.bin").read_bytes()
            cam = (FW / "test/edid/camlink-4k.bin").read_bytes()
            cases = {
                "a 4K monitor": (dell, (1, {"720p60", "720p50", "800x600", "1080p24"}, None,
                                        "720p60", "720p60", "DELL U2723QE")),
                "the capture device": (cam, (1, set(MODES), None, "720p60", "720p60",
                                             "Cam Link 4K")),
                "its extension missing": (cam[:128], (1, {"720p60", "800x600"}, None, "720p60",
                                                      "720p60", "Cam Link 4K")),
                "its extension corrupt": (cam[:140] + b"\x55" + cam[141:],
                                          (1, {"720p60", "800x600"}, None, "720p60",
                                           "720p60", "Cam Link 4K")),
                "corrupt": (b"\0\xff\xff\xfe" + cam[4:], (0, set(), None, "720p60", "720p60", "")),
                "nothing": (b"", (0, set(), None, "720p60", "720p60", "")),
                "not an EDID": (bytes(128), (0, set(), None, "720p60", "720p60", "")),
                "DVI, 800x600 preferred": (block(timings=[SVGA], established=1, name="Old"),
                                           (1, {"800x600"}, "800x600", "800x600", "720p60",
                                            "Old")),
                "720p50 preferred": (block(timings=[P50], ext=cta([4, 19, 60])),
                                     (1, {"720p60", "720p50", "720p24"}, "720p50", "720p50",
                                      "720p50", "")),
                "59.94 Hz": (block(timings=[P5994]), (1, {"720p60"}, "720p60", "720p60",
                                                      "720p60", "")),
                "interlaced": (block(timings=[P60[:17] + b"\x9e"]),
                               (1, set(), None, "720p60", "720p60", "")),
                "only slow ones": (block(ext=cta([60, 61])), (1, {"720p24", "720p25"}, None,
                                                              "720p25", "720p25", "")),
                "1080p with others": (block(timings=[P1080_30], ext=cta([32, 60])),
                                      (1, {"1080p30", "1080p24", "720p24"}, "1080p30", "720p24",
                                       "720p24", "")),
                "only 1080p": (block(ext=cta([32, 34])), (1, {"1080p30", "1080p24"}, None,
                                                          "1080p30", "720p60", "")),
                "a native mode": (block(ext=cta([0x80 | 19])), (1, {"720p50"}, None, "720p50",
                                                                "720p50", "")),
                "VIC 132 is not 4": (block(ext=cta([193, 200])), (1, set(), None, "720p60",
                                                                  "720p60", "")),
                "standard timings": (block(standard=[(0x45, 0x40), (0x81, 0xC0)]),
                                     (1, {"720p60", "800x600"}, None, "720p60", "720p60", "")),
                "a block past the end": (block(ext=cta([4], claim=31)),
                                         (1, set(), None, "720p60", "720p60", "")),
                "a timing in the extension": (block(ext=cta([], timings=[P50])),
                                              (1, {"720p50"}, None, "720p50", "720p50", "")),
            }
            for (what, (_, want)), got in zip(cases.items(),
                                              parse([e for e, _ in cases.values()])):
                with self.subTest(what):
                    self.assertEqual(got, want)

            # Corrupted at random, the checksums made good: no crash, and the listed modes
            # agree with the host tool's reading (which does not match detailed timings).
            rng = random.Random(1)
            fuzz = []
            for i in range(6000):
                e = bytearray(rng.choice((dell, cam)))
                for _ in range(rng.randrange(1, 12)):
                    e[rng.randrange(8, 256)] = rng.randrange(256)
                fuzz.append(checksums(bytes(e[:rng.choice((128, 200, 256, 256, 256))])))
            names = {"800x600": "800x600p60"}
            for e, got in zip(fuzz, parse(fuzz)):
                self.assertEqual(got[0], 1)
                host = decode(e)["modes"]
                for m in MODES:
                    if names.get(m, m) in host:
                        self.assertIn(m, got[1])


MODES = ("720p60", "720p50", "720p30", "720p25", "720p24", "800x600",
         "1080p30", "1080p24")


def timing(khz10, h, hb, v, vb):
    return bytes([khz10 & 255, khz10 >> 8, h & 255, hb & 255, h >> 8 << 4 | hb >> 8,
                  v & 255, vb & 255, v >> 8 << 4 | vb >> 8]) + bytes(9) + b"\x1e"


P60, P50 = timing(7425, 1280, 370, 720, 30), timing(7425, 1280, 700, 720, 30)
P5994, SVGA = timing(7418, 1280, 370, 720, 30), timing(4000, 800, 256, 600, 28)
P1080_30 = timing(7425, 1920, 280, 1080, 45)


def checksums(e):
    e = bytearray(e)
    for i in range(127, len(e), 128):
        e[i] = -sum(e[i - 127:i]) & 255
    return bytes(e)


def block(timings=(), established=0, standard=(), name="", ext=b""):
    e = bytearray(128)
    e[:8] = b"\0" + b"\xff" * 6 + b"\0"
    e[35] = established
    e[38:54] = b"".join(bytes(s) for s in standard).ljust(16, b"\x01")
    d = list(timings)
    if name:
        d.append(b"\0\0\0\xfc\0" + (name + "\n").encode().ljust(13))
    e[54:54 + 18 * len(d)] = b"".join(d)
    e[126] = bool(ext)
    return checksums(bytes(e) + ext)


def cta(vics, timings=(), claim=None):
    data = bytes([2 << 5 | (len(vics) if claim is None else claim)]) + bytes(vics)
    x = bytes([2, 3, 4 + len(data), 0]) + data + b"".join(timings)
    return x.ljust(128, b"\0")


if __name__ == "__main__":
    unittest.main()
