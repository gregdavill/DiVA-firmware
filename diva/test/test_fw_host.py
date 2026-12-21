"""Host tests of firmware logic (diva/fw/test): built with the host's C compiler."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

FW = Path(__file__).resolve().parents[1] / "fw"


@unittest.skipUnless(shutil.which(os.environ.get("HOSTCC", "cc")), "no host C compiler")
class FirmwareHostTestCase(unittest.TestCase):
    def test_agc_equalise_does_not_flash(self):
        with tempfile.TemporaryDirectory() as build:
            r = subprocess.run(["make", "-s", "-C", str(FW), f"BUILD={build}", "agc-test"],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn(": ok", r.stdout)


if __name__ == "__main__":
    unittest.main()
