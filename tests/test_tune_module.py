"""Runs modules/14-install-tune-server.sh with stubbed curl/dnf/rpm/setfacl: no network, no root.
   python3 -I tests/test_tune_module.py"""
import json, os, stat, subprocess, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
def rel(tag, draft=False, pre=False, diretta=True):
    assets = [{"name": "install-tune-server.sh"}, {"name": f"tune-server-v{tag[1:]}-linux-x86_64.tar.gz"}]
    if diretta:
        assets.append({"name": f"tune-server-v{tag[1:]}-diretta-linux-x64-glibc2.38.tar.gz"})
    return {"tag_name": tag, "draft": draft, "prerelease": pre, "assets": assets}


API = json.dumps([rel("v1.0.0-rc22", draft=True), rel("v1.0.0-rc21"), rel("v1.0.0-rc20")])
API_NEWEST_NO_DIRETTA = json.dumps([rel("v1.0.0-rc22", diretta=False), rel("v1.0.0-rc21"), rel("debloquer-tune-v1", pre=True)])
FAKE_INSTALLER = "#!/usr/bin/env bash\necho \"INSTALLER-ARGS: $*\" >> \"$STUB_LOG\"\nexit ${FAKE_RC:-0}\n"


class TuneModule(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.d = Path(self.t.name)
        self.bin = self.d / "bin"; self.bin.mkdir(); self.log = self.d / "stub.log"
        self.stub("dnf", 'echo "dnf $*" >> "$STUB_LOG"')
        self.stub("rpm", "exit 1")
        self.stub("setfacl", 'echo "setfacl $*" >> "$STUB_LOG"')
        self.stub("curl", r'''
out=""; url=""
while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift 2;; -*) shift;; *) url="$1"; shift;; esac; done
echo "curl $url" >> "$STUB_LOG"
case "$url" in
  *releases*) printf '%s' "$FAKE_API";;
  *install-tune-server.sh) printf '%s' "$FAKE_SCRIPT" > "$out";;
  *) exit 22;;
esac''')
        (self.d / "music").mkdir()

    def tearDown(self):
        self.t.cleanup()

    def stub(self, name, body):
        p = self.bin / name; p.write_text("#!/bin/bash\n" + body + "\n"); p.chmod(p.stat().st_mode | stat.S_IEXEC)

    def run_module(self, ua=None, dry=False, script=FAKE_INSTALLER, rc="0", api=API, extra_env=None):
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.d), "STUB_LOG": str(self.log),
               "FAKE_API": api, "FAKE_SCRIPT": script, "FAKE_RC": rc, "UA_TUNE_INSTALL": "Y",
               "TUNE_STATE_FILE": str(self.d / "state" / "tune.env")}
        env.update({f"UA_{k}": v for k, v in (ua or {}).items()}); env.update(extra_env or {})
        cmd = f'set -euo pipefail; SCRIPT_DIR={ROOT}; UNATTENDED=1; DRY_RUN={1 if dry else 0}; ' \
              f'source {ROOT}/lib/common.sh; LOG_FILE=/dev/null; source {ROOT}/modules/14-install-tune-server.sh'
        r = subprocess.run(["bash", "-c", cmd], env=env, capture_output=True, text=True, cwd=ROOT)
        return r, (self.log.read_text() if self.log.exists() else "")

    def test_default_off(self):
        r, log = self.run_module({"TUNE_INSTALL": "N"})
        self.assertEqual(r.returncode, 0); self.assertEqual(log, "")

    def test_state_file_records_what_was_installed(self):
        st = self.d / "tune.env"
        r, _ = self.run_module({"TUNE_PORT": "8889"}, extra_env={"TUNE_STATE_FILE": str(st)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(st.read_text().splitlines(), ["TUNE_VERSION=1.0.0-rc21", "TUNE_DIRETTA=1", "TUNE_PORT=8889", "TUNE_MUSIC_DIR="])
        st.unlink()
        r, _ = self.run_module(dry=True, extra_env={"TUNE_STATE_FILE": str(st)})
        self.assertFalse(st.exists())                                            # dry-run writes nothing
        r, _ = self.run_module(rc="1", extra_env={"TUNE_STATE_FILE": str(st)})
        self.assertNotEqual(r.returncode, 0); self.assertFalse(st.exists())      # failed installer: no state

    def test_samba_client_installed_only_if_missing(self):
        r, log = self.run_module()
        self.assertIn("dnf -y install samba-client", log); self.assertIn("dnf -y install cifs-utils", log)
        self.stub("rpm", 'for a in "$@"; do [ "$a" = samba-client ] && exit 0; done; exit 1')   # already installed
        self.log.unlink()
        r, log = self.run_module()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("samba-client", log); self.assertIn("cifs-utils", log)   # only the missing one

    def test_latest_published_and_args_passed(self):
        r, log = self.run_module({"TUNE_PORT": "8889", "TUNE_MUSIC_DIR": str(self.d / "music")})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("download.tune.audio/1.0.0-rc21/install-tune-server.sh", log)    # draft rc22 skipped
        self.assertIn(f"INSTALLER-ARGS: --version 1.0.0-rc21 --diretta --port 8889 --music-dir {self.d}/music", log)
        self.assertIn("dnf -y install minisign", log)                                   # signature check enabled

    def test_no_diretta(self):
        r, log = self.run_module({"TUNE_DIRETTA": "N", "TUNE_VERSION": "v1.0.0-rc20"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("INSTALLER-ARGS: --version 1.0.0-rc20\n", log)
        self.assertNotIn("--diretta", log)

    def test_music_acl_under_home(self):
        r, log = self.run_module({"TUNE_MUSIC_DIR": "/home/alice/Music"}, dry=False)
        # dir does not exist -> refused before anything runs
        self.assertNotEqual(r.returncode, 0); self.assertNotIn("INSTALLER-ARGS", log)

    def test_invalid_inputs_refused(self):
        for ua in ({"TUNE_VERSION": "1.0; rm -rf /"}, {"TUNE_PORT": "80;ls"}, {"TUNE_MUSIC_DIR": "/a/../b"},
                   {"TUNE_MUSIC_DIR": "/a b"}, {"TUNE_MUSIC_DIR": "relative/dir"}):
            r, log = self.run_module(ua)
            self.assertNotEqual(r.returncode, 0, ua); self.assertNotIn("INSTALLER-ARGS", log)

    def test_installer_failure_propagates(self):
        r, log = self.run_module(rc="3")
        self.assertNotEqual(r.returncode, 0); self.assertIn("installer failed", r.stdout + r.stderr)

    def test_non_script_refused(self):
        r, log = self.run_module(script="<html>404</html>")
        self.assertNotEqual(r.returncode, 0); self.assertNotIn("INSTALLER-ARGS", log)

    def test_diretta_picks_newest_release_that_has_it(self):
        r, log = self.run_module(api=API_NEWEST_NO_DIRETTA)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("INSTALLER-ARGS: --version 1.0.0-rc21 --diretta", log)          # rc22 has no Diretta archive

    def test_without_diretta_takes_the_newest_release(self):
        r, log = self.run_module({"TUNE_DIRETTA": "N"}, api=API_NEWEST_NO_DIRETTA)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("INSTALLER-ARGS: --version 1.0.0-rc22\n", log)

    def test_cannot_resolve_latest(self):
        r, _ = self.run_module(api="[]")
        self.assertNotEqual(r.returncode, 0); self.assertIn("latest Tune Server version", r.stdout + r.stderr)

    def test_dry_run_downloads_nothing(self):
        r, log = self.run_module({"TUNE_VERSION": "1.0.0-rc21"}, dry=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("install-tune-server.sh", log); self.assertNotIn("dnf", log)
        self.assertIn("DRY-RUN: would download", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
