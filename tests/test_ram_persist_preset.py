"""RAM-mode persistent paths: which directory the Tune Server preset protects.
   Extracts _ram_preset_target from module 13 (no root, no grubby).
   python3 -I tests/test_ram_persist_preset.py"""
import re, subprocess, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "modules/13-ram-mode.sh").read_text()
FUNC = re.search(r"^_ram_preset_target\(\) \{.*?^\}", SRC, re.S | re.M).group(0)


def _fn(name):
    return re.search(rf"^{name}\(\) \{{.*?^\}}", SRC, re.S | re.M).group(0)


def warn(fstype, data_dir, mounted=False):
    """Run _ram_warn_data_in_ram against one fake app whose data lives in data_dir."""
    body = "\n".join(_fn(n) for n in ("_ram_preset_target", "_ram_session_volatile", "_ram_warn_data_in_ram"))
    mp = "mountpoint() { return 0; }\n" if mounted else ""
    script = f'log_warn() {{ echo "WARN: $*"; }}\n{mp}_RAM_KNOWN_APPS=("Demo|u.service|/home/x|{data_dir}|RAM_PERSIST_DEMO")\n{body}\n_ram_warn_data_in_ram'
    r = subprocess.run(["bash", "-c", script], env={"PATH": "/usr/bin:/bin", "RAM_VAR_FSTYPE": fstype,
                       "TUNE_RELEASE_MANIFEST": "/nonexistent"}, capture_output=True, text=True)
    return r.returncode, r.stdout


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

    def test_disable_warns_about_data_that_only_exists_in_memory(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "data"; d.mkdir()
            self.assertEqual(warn("tmpfs", d), (0, ""))                                  # empty dir: nothing to lose
            (d / "db").write_text("x")
            rc, out = warn("tmpfs", d); self.assertEqual(rc, 0); self.assertIn("Demo", out); self.assertIn("will lose them", out)
            self.assertIn("Demo", warn("overlay", d)[1])                                 # overlay mode too
            self.assertEqual(warn("ext4", d), (0, ""))                                   # RAM mode not active: no warning
            self.assertEqual(warn("tmpfs", d, mounted=True), (0, ""))                    # already a persistent bind mount
            self.assertEqual(warn("tmpfs", Path(t) / "absent"), (0, ""))


if __name__ == "__main__":
    unittest.main()
