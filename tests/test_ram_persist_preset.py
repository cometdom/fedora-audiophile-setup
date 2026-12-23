"""RAM-mode persistent paths: which directory the Tune Server preset protects.
   Extracts _ram_preset_target from module 13 (no root, no grubby).
   python3 -I tests/test_ram_persist_preset.py"""
import re, subprocess, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "modules/13-ram-mode.sh").read_text()
FUNC = re.search(r"^_ram_preset_target\(\) \{.*?^\}", SRC, re.S | re.M).group(0)


def target(key, default, manifest):
    r = subprocess.run(["bash", "-c", FUNC + f'\n_ram_preset_target {key} {default}'],
                       env={"PATH": "/usr/bin:/bin", "TUNE_RELEASE_MANIFEST": str(manifest)}, capture_output=True, text=True)
    return r.stdout.strip()


class Preset(unittest.TestCase):
    def test_tune_os_keeps_opt_tune_and_everything_else_gets_the_data_dir(self):
        with tempfile.TemporaryDirectory() as t:
            m = Path(t) / "tune-os-release.env"
            self.assertEqual(target("RAM_PERSIST_TUNE", "/opt/tune", m), "/var/lib/tune")   # Fedora + official installer
            m.write_text("TUNE_SERVER_VERSION=1.0.0-rc4\n")
            self.assertEqual(target("RAM_PERSIST_TUNE", "/opt/tune", m), "/opt/tune")       # Tune OS: unchanged

    def test_other_presets_are_never_touched(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(target("RAM_PERSIST_LMS", "/var/lib/lyrionmusicserver", Path(t) / "none"), "/var/lib/lyrionmusicserver")

    def test_the_known_apps_table_still_lists_tune_with_opt_tune_as_default(self):
        self.assertIn("|/home/tune-data|/opt/tune|RAM_PERSIST_TUNE", SRC)                    # Tune OS default untouched


if __name__ == "__main__":
    unittest.main()
