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
        self.sysnet = self.d / "sysnet" / "enp1s0"; self.sysnet.mkdir(parents=True)     # fake NIC: the Diretta build sets up the network
        for f, v in (("address", "aa:bb:cc:00:00:01"), ("type", "1"), ("operstate", "down")): (self.sysnet / f).write_text(v + "\n")
        self.link = self.d / "net" / "10-diretta.link"
        (self.d / "fstab").write_text("UUID=abc / ext4 defaults 0 1\n")
        self.stub("smbclient", r"""echo "smbclient $*" >> "$STUB_LOG"
if [ "$FAKE_SMB_FAIL" = 1 ]; then echo "session setup failed: NT_STATUS_LOGON_FAILURE"; exit 1; fi
printf 'Disk|Music|\nDisk|Films Series|\nDisk|IPC$|\nIPC|IPC$|\n'""")
        self.stub("mount", r"""echo "mount $*" >> "$STUB_LOG"
if [ "$FAKE_MOUNT_FAIL" = 1 ]; then echo "mount error(13): Permission denied" >&2; exit 32; fi
if [ "$FAKE_NEEDS_VERS" = 1 ]; then case "$*" in *vers=*) ;; *) echo "mount error(95): Operation not supported" >&2; exit 32;; esac; fi
exit 0""")
        self.stub("umount", 'echo "umount $*" >> "$STUB_LOG"')
        self.stub("mountpoint", "exit 1")
        self.stub("systemctl", 'echo "systemctl $*" >> "$STUB_LOG"')
        self.stub("systemd-escape", 'echo "mnt-music.automount"')
        self.stub("runuser", 'echo "runuser $*" >> "$STUB_LOG"')

    def tearDown(self):
        self.t.cleanup()

    def stub(self, name, body):
        p = self.bin / name; p.write_text("#!/bin/bash\n" + body + "\n"); p.chmod(p.stat().st_mode | stat.S_IEXEC)

    def run_module(self, ua=None, dry=False, script=FAKE_INSTALLER, rc="0", api=API, extra_env=None):
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.d), "STUB_LOG": str(self.log),
               "FAKE_API": api, "FAKE_SCRIPT": script, "FAKE_RC": rc, "UA_TUNE_INSTALL": "Y",
               "TUNE_STATE_FILE": str(self.d / "state" / "tune.env"),
               "DIRETTA_LINK_FILE": str(self.link), "DIRETTA_SYS_NET": str(self.d / "sysnet"),
               "TUNE_FSTAB": str(self.d / "fstab"), "TUNE_SMB_CRED": str(self.d / "tune-smb.cred"), "TUNE_MNT_ROOT": str(self.d / "mnt")}
        env.update({f"UA_{k}": v for k, v in (ua or {}).items()}); env.update(extra_env or {})
        cmd = f'set -euo pipefail; SCRIPT_DIR={ROOT}; UNATTENDED=1; DRY_RUN={1 if dry else 0}; ' \
              f'source {ROOT}/lib/i18n.sh; i18n_init "${{TEST_LANG:-en}}"; source {ROOT}/lib/common.sh; LOG_FILE=/dev/null; source {ROOT}/modules/14-install-tune-server.sh'
        r = subprocess.run(["bash", "-c", cmd], env=env, capture_output=True, text=True, cwd=ROOT)
        return r, (self.log.read_text() if self.log.exists() else "")

    def test_diretta_build_sets_the_shared_network_up(self):
        r, _ = self.run_module({"DIRETTA_MTU": "3"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("MTUBytes=16128", self.link.read_text())               # no DRUP / slim2Diretta needed
        self.link.write_text("[Match]\nMACAddress=aa:bb:cc:00:00:01\n[Link]\nMTUBytes=9014\n")
        r, _ = self.run_module({"DIRETTA_MTU": "1"})                         # MTU chosen elsewhere is reused, not re-asked
        self.assertIn("MTUBytes=9014", self.link.read_text()); self.assertNotIn("Reconfigure", r.stdout)

    def test_standard_build_and_dry_run_leave_the_network_alone(self):
        r, _ = self.run_module({"TUNE_DIRETTA": "N"}, api=API)
        self.assertFalse(self.link.exists())
        r, _ = self.run_module(dry=True); self.assertFalse(self.link.exists())

    def test_warns_when_var_is_in_ram_but_still_installs(self):
        r, log = self.run_module(extra_env={"TUNE_VAR_FSTYPE": "tmpfs"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("LOST at the next reboot", r.stdout + r.stderr); self.assertIn("INSTALLER-ARGS", log)   # warning only
        r, _ = self.run_module(extra_env={"TUNE_VAR_FSTYPE": "xfs"})
        self.assertNotIn("LOST at the next reboot", r.stdout + r.stderr)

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

    def test_french_messages_and_prompts(self):
        (self.d / "mnt").mkdir()
        r, _ = self.run_module(self.SMB, extra_env={"TEST_LANG": "fr", "UA_TUNE_SMB_PASSWORD": "x", "TUNE_MUSIC_DIR": ""})
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        for want in ("Version de Tune Server : 1.0.0-rc21", "Téléchargement de https://download.tune.audio/1.0.0-rc21/install-tune-server.sh",
                     "[non interactif] Installer Tune Server (édition gratuite", "Recherche des partages sur nas", "Musique réseau montée"):
            self.assertIn(want, out)
        # the log FILE-style English text is untouched by the language (only the console changes)
        r, _ = self.run_module(self.SMB, extra_env={"UA_TUNE_SMB_PASSWORD": "x"})
        self.assertIn("Tune Server version: 1.0.0-rc21", r.stdout + r.stderr)

    SMB = {"TUNE_SMB": "Y", "TUNE_SMB_HOST": "nas", "TUNE_SMB_USER": "bob", "TUNE_SMB_SHARE": "Music"}

    def test_smb_off_by_default_touches_nothing(self):
        r, log = self.run_module()
        self.assertEqual(r.returncode, 0)
        self.assertNotIn("smbclient", log); self.assertNotIn("mount ", log)
        self.assertEqual((self.d / "fstab").read_text(), "UUID=abc / ext4 defaults 0 1\n")

    def test_smb_share_is_mounted_and_made_permanent(self):
        (self.d / "mnt").mkdir()
        r, log = self.run_module(self.SMB, extra_env={"UA_TUNE_SMB_PASSWORD": "p@ss,w0rd"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("smbclient -L //nas -U bob -g", log)
        self.assertNotIn("p@ss", log); self.assertNotIn("p@ss", r.stdout + r.stderr)          # secret never on a command line or in a log
        cred = self.d / "tune-smb.cred"
        self.assertEqual(cred.read_text(), "username=bob\npassword=p@ss,w0rd\n")
        self.assertEqual(oct(cred.stat().st_mode & 0o777), "0o600")
        self.assertIn(f"mount -t cifs //nas/Music {self.d}/mnt/music -o credentials={cred},ro,uid=tune,gid=tune", log)
        fstab = (self.d / "fstab").read_text()
        self.assertIn("UUID=abc / ext4 defaults 0 1", fstab)
        line = [l for l in fstab.splitlines() if "tune-smb" in l][0]
        for want in ("//nas/Music", f"{self.d}/mnt/music cifs", "ro,", "nofail", "_netdev", "x-systemd.automount", f"credentials={cred}"):
            self.assertIn(want, line)
        self.assertNotIn("p@ss", fstab)
        state = (self.d / "state" / "tune.env").read_text()
        self.assertIn("TUNE_SMB_HOST=nas", state); self.assertIn(f"TUNE_SMB_MOUNT={self.d}/mnt/music", state)
        # re-run: the entry is replaced, not duplicated
        r, log = self.run_module(self.SMB, extra_env={"UA_TUNE_SMB_PASSWORD": "x"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sum("tune-smb" in l for l in (self.d / "fstab").read_text().splitlines()), 1)

    def test_smb_guest_and_share_with_space_and_old_server(self):
        (self.d / "mnt").mkdir()
        r, log = self.run_module({"TUNE_SMB": "Y", "TUNE_SMB_HOST": "192.168.1.20", "TUNE_SMB_SHARE": "Films Series"},
                                 extra_env={"FAKE_NEEDS_VERS": "1"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("smbclient -L //192.168.1.20 -N -g", log)
        self.assertFalse((self.d / "tune-smb.cred").exists())
        line = [l for l in (self.d / "fstab").read_text().splitlines() if "tune-smb" in l][0]
        self.assertIn(r"//192.168.1.20/Films\040Series", line); self.assertIn("guest,", line); self.assertIn("vers=3.0", line)

    def test_smb_failures_are_explained_and_leave_no_trace(self):
        (self.d / "mnt").mkdir()
        r, _ = self.run_module(self.SMB, extra_env={"FAKE_SMB_FAIL": "1", "UA_TUNE_SMB_PASSWORD": "bad"})
        self.assertNotEqual(r.returncode, 0); self.assertIn("refused the user name or password", r.stdout + r.stderr)
        r, _ = self.run_module(self.SMB, extra_env={"FAKE_MOUNT_FAIL": "1", "UA_TUNE_SMB_PASSWORD": "bad"})
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.d / "tune-smb.cred").exists())                                  # no credentials left behind
        self.assertEqual((self.d / "fstab").read_text(), "UUID=abc / ext4 defaults 0 1\n")
        for bad in ({"TUNE_SMB_HOST": "nas;rm"}, {"TUNE_SMB_SHARE": "../etc"}, {"TUNE_SMB_MOUNT": "/etc/x"}):
            r, _ = self.run_module({**self.SMB, **bad}, extra_env={"UA_TUNE_SMB_PASSWORD": "x"})
            self.assertNotEqual(r.returncode, 0, bad)
            self.assertEqual((self.d / "fstab").read_text(), "UUID=abc / ext4 defaults 0 1\n")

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
