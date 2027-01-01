import getpass, re, http.server, importlib.util, io, json, os, shutil, subprocess, tempfile, threading, time, types, unittest, urllib.request, urllib.error
from pathlib import Path

spec = importlib.util.spec_from_file_location("aui", Path(__file__).resolve().parents[1] / "audiophile-ui.py")
aui = importlib.util.module_from_spec(spec); spec.loader.exec_module(aui)


class Pure(unittest.TestCase):
    def test_semver_and_latest(self):
        self.assertEqual(aui.latest_tag(["v2.5.9", "v2.5.31", "nightly", "v2.10.0", "v2.5.30-rc1"]), "v2.10.0")
        self.assertIsNone(aui.latest_tag(["foo"]))

    def test_update_available(self):
        self.assertTrue(aui.update_available("v2.5.30", "v2.5.31"))
        self.assertFalse(aui.update_available("v2.5.31", "v2.5.31"))
        self.assertFalse(aui.update_available(None, "v2.5.31"))
        self.assertFalse(aui.update_available("v2.5.31", None))

    def test_lan_peer(self):
        for ok in ("127.0.0.1", "::1", "192.168.1.20", "10.0.0.5", "172.16.3.1", "fe80::1%eth0", "fd00::1", "::ffff:192.168.1.5"):
            self.assertTrue(aui.is_lan_peer(ok), ok)
        for bad in ("8.8.8.8", "2001:4860:4860::8888", "::ffff:8.8.8.8", "garbage"):
            self.assertFalse(aui.is_lan_peer(bad), bad)

    def test_host_ok(self):
        for ok in ("192.168.1.20:8090", "10.0.0.5", "[fd00::1]:8090", "[fe80::1]:8090", "localhost:8090",
                   "fedora:8090", "tune-ab12.local:8090", "box.localdomain", "127.0.0.1"):
            self.assertTrue(aui.host_ok(ok), ok)
        for bad in ("", "evil.example.com:8090", "attacker.com", "8.8.8.8:8090", "[2001:4860:4860::8888]:8090",
                    "192.168.1.20.evil.com"):
            self.assertFalse(aui.host_ok(bad), bad)

    def test_build_env(self):
        self.assertTrue(aui.build_env_ok(""))
        self.assertTrue(aui.build_env_ok("LLVM=1 ARCH_NAME=x64-linux-15v3"))
        for bad in ("LLVM=1; rm -rf /", "$(id)", "A=`id`", "a=1", "LLVM=1 && x"):
            self.assertFalse(aui.build_env_ok(bad), bad)

    def test_env_file(self):
        d = aui.parse_env_file('# c\nA=1\nB="two words"\nC=\'x\'\nbad\n')
        self.assertEqual(d, {"A": "1", "B": "two words", "C": "x"})

    def test_alsa(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t, "card0/pcm0p/sub0"); p.mkdir(parents=True)
            (p / "status").write_text("closed\n")
            self.assertFalse(aui.alsa_running(t))
            (p / "status").write_text("state: RUNNING\nowner_pid: 1\n")
            self.assertTrue(aui.alsa_running(t))


class Sdk(unittest.TestCase):
    INDEX = [
        {"name": "DirettaAlsaHost_0_160_4", "url": "x/DirettaAlsaHost_0_160_4.tar.xz", "filename": "DirettaAlsaHost_0_160_4.tar.xz"},
        {"name": "DirettaHostSDK_0_149_2", "url": "a1b2/DirettaHostSDK_0_149_2.tar.zst", "filename": "DirettaHostSDK_0_149_2.tar.zst"},
        {"name": "DirettaHostSDK_0_160_4", "url": "a1b2/DirettaHostSDK_0_160_4.tar.zst", "filename": "DirettaHostSDK_0_160_4.tar.zst"},
        {"name": "DirettaHostSDK_0_170_0", "url": "../evil/DirettaHostSDK_0_170_0.tar.zst", "filename": "DirettaHostSDK_0_170_0.tar.zst"},
        {"name": "DirettaHostSDK_0_171_0", "url": "a1b2/x.tar.zst", "filename": "../x.tar.zst"},
        "junk", {"name": 5},
    ]

    # names seen in a real developer home: old two-number scheme + the newer 0_* scheme
    REAL = ["DirettaHostSDK_148", "DirettaHostSDK_149", "DirettaHostSDK_150", "DirettaHostSDK_155", "DirettaHostSDK_157",
            "DirettaHostSDK_158", "DirettaHostSDK_160", "DirettaHostSDK_160_3", "DirettaHostSDK_0_160_4", "DirettaHostSDK_0_170_0"]

    def test_sdk_key_orders_both_naming_schemes(self):
        import random
        names = self.REAL[:]; random.Random(7).shuffle(names)
        self.assertEqual(sorted(names, key=aui.sdk_key), self.REAL)
        self.assertGreater(aui.sdk_key("DirettaHostSDK_0_160_4"), aui.sdk_key("DirettaHostSDK_160_3"))
        self.assertIsNone(aui.sdk_key("DirettaHostSDK_")); self.assertIsNone(aui.sdk_key("DirettaHostSDK_x"))
        self.assertIsNone(aui.sdk_key("Other_160"))
        # the reason this exists: plain version sort ranks the 0_* scheme BELOW the old ones
        vsorted = subprocess.run(["sort", "-V"], input="\n".join(self.REAL), capture_output=True, text=True).stdout.split()
        self.assertNotEqual(vsorted[-1], "DirettaHostSDK_0_170_0")

    def test_bash_and_python_agree(self):
        script = 'source lib/common.sh; for n in "$@"; do printf "%s %s\\n" "$(diretta_sdk_key "$n")" "$n"; done'
        out = subprocess.run(["bash", "-c", script, "_"] + self.REAL, capture_output=True, text=True, cwd=Path(__file__).resolve().parents[2]).stdout
        bash_order = [l.split()[1] for l in sorted(out.strip().splitlines())]
        self.assertEqual(bash_order, sorted(self.REAL, key=aui.sdk_key))

    def test_latest_dir_helpers_pick_the_newest(self):
        with tempfile.TemporaryDirectory() as t:
            for n in self.REAL[:9]:
                Path(t, n).mkdir()
            Path(t, "DirettaHostSDK_0_999_9.tar.zst").write_text("archive, not a dir")
            self.assertEqual(aui.sdk_installed(t)[-1], "DirettaHostSDK_0_160_4")
            r = subprocess.run(["bash", "-c", f'source lib/common.sh; latest_diretta_sdk_dir "{t}"'], capture_output=True, text=True,
                               cwd=Path(__file__).resolve().parents[2])
            self.assertEqual(r.stdout, f"{t}/DirettaHostSDK_0_160_4")

    def test_sdk_update_available(self):
        av = {"name": "DirettaHostSDK_0_160_4"}
        self.assertTrue(aui.sdk_update_available([], av))
        self.assertTrue(aui.sdk_update_available(["DirettaHostSDK_160", "DirettaHostSDK_160_3"], av))
        self.assertFalse(aui.sdk_update_available(["DirettaHostSDK_160_3", "DirettaHostSDK_0_160_4"], av))
        self.assertFalse(aui.sdk_update_available(["DirettaHostSDK_0_170_0"], av))
        self.assertFalse(aui.sdk_update_available(["DirettaHostSDK_160"], None))

    def test_tune_versions_and_release_pick(self):
        order = ["0.9.0", "1.0.0-rc9", "1.0.0-rc17", "1.0.0-rc17.1", "1.0.0-rc21", "1.0.0", "1.0.1-rc1"]
        import random; sh = order[:]; random.Random(3).shuffle(sh)
        self.assertEqual(sorted(sh, key=aui.tune_key), order)
        self.assertIsNone(aui.tune_key("latest"))
        rel = lambda tag, dir_=True, **k: {"tag_name": tag, "assets": [{"name": "tune-server-v1-diretta-linux-x64-glibc2.38.tar.gz"}] if dir_ else [{"name": "x.tar.gz"}], **k}
        rels = [rel("v1.0.0-rc22", dir_=False), rel("v1.0.0-rc23", draft=True), rel("v1.0.0-rc21"), rel("debloquer-v1"), rel("v1.0.0-rc20")]
        self.assertEqual(aui.pick_tune_release(rels, True), "1.0.0-rc21")      # newest WITH the Diretta archive
        self.assertEqual(aui.pick_tune_release(rels, False), "1.0.0-rc22")
        self.assertIsNone(aui.pick_tune_release("garbage", True))
        self.assertTrue(aui.tune_update_available("1.0.0-rc20", "1.0.0-rc21"))
        self.assertFalse(aui.tune_update_available("1.0.0-rc21", "1.0.0-rc21"))
        self.assertFalse(aui.tune_update_available("1.0.0", "1.0.0-rc22"))     # never "update" a release to its rc
        self.assertTrue(aui.tune_update_available(None, "1.0.0"))              # unknown installed version
        self.assertFalse(aui.tune_update_available("1.0.0", None))

    def test_tune_update_replays_the_install_answers(self):
        with tempfile.TemporaryDirectory() as t:
            tp = Path(t); (tp / "music").mkdir(); (tp / "self").mkdir(); (tp / "self" / "setup.sh").write_text("#!/bin/bash\n")
            old = (aui.TUNE_STATE, aui.STATE_DIR, aui.TUNE_UNIT)
            aui.TUNE_STATE, aui.STATE_DIR, aui.TUNE_UNIT = tp / "tune.env", tp / "state", tp / "no-unit"
            try:
                with self.assertRaises(ValueError):
                    aui.tune_steps({"SELF_DIR": str(tp / "self")})                  # not installed
                aui.TUNE_STATE.write_text(f"TUNE_VERSION=1.0.0-rc20\nTUNE_DIRETTA=1\nTUNE_PORT=8889\nTUNE_MUSIC_DIR={tp}/music\n")
                argv = aui.tune_steps({"SELF_DIR": str(tp / "self")})[0][1]
                self.assertEqual(argv[2:6], ["--cli", "--only", "install-tune-server", "--unattended"])
                ans = Path(argv[-1]).read_text()
                for want in ("UA_TUNE_INSTALL=Y", "UA_TUNE_DIRETTA=Y", "UA_TUNE_PORT=8889", f"UA_TUNE_MUSIC_DIR={tp}/music", "UA_TUNE_MUSIC_ACL=Y"):
                    self.assertIn(want, ans)
                self.assertEqual(oct(Path(argv[-1]).stat().st_mode & 0o777), "0o600")
                self.assertEqual(aui.plan_steps("tune", {"SELF_DIR": str(tp / "self")})[0][1][-1], argv[-1])
                aui.TUNE_STATE.write_text("TUNE_VERSION=1.0.0\nTUNE_DIRETTA=0\nTUNE_MUSIC_DIR=/etc/../x y\n")   # odd state is ignored
                ans = Path(aui.tune_steps({"SELF_DIR": str(tp / "self")})[0][1][-1]).read_text()
                self.assertIn("UA_TUNE_DIRETTA=N", ans); self.assertNotIn("MUSIC_DIR", ans)
            finally:
                aui.TUNE_STATE, aui.STATE_DIR, aui.TUNE_UNIT = old

    def test_diretta_net_status_and_mtu_change(self):
        with tempfile.TemporaryDirectory() as t:
            tp = Path(t); (tp / "self").mkdir(); (tp / "self" / "setup.sh").write_text("#!/bin/bash\n")
            old = (aui.NET_LINK, aui.NET_LIVE, aui.STATE_DIR)
            aui.NET_LINK, aui.NET_LIVE, aui.STATE_DIR = tp / "10-diretta.link", tp / "live-mtu", tp / "state"
            cfg = {"SELF_DIR": str(tp / "self")}
            try:
                self.assertEqual(aui.diretta_net_status(), {"configured": False, "mtu": None, "live": None, "reboot_needed": False})
                with self.assertRaises(ValueError):
                    aui.net_steps(cfg, 9014)                                        # nothing configured yet: setup first
                aui.NET_LINK.write_text("[Match]\nMACAddress=aa:bb:cc:00:00:01\n[Link]\nName=eth-diretta\nMTUBytes=9014\n")
                self.assertTrue(aui.diretta_net_status()["reboot_needed"])        # NIC not renamed/applied yet
                aui.NET_LIVE.write_text("9014\n")
                self.assertEqual(aui.diretta_net_status(), {"configured": True, "mtu": 9014, "live": 9014, "reboot_needed": False})
                aui.NET_LIVE.write_text("1500\n"); self.assertTrue(aui.diretta_net_status()["reboot_needed"])
                for bad in (1399, 16129, 162128, "9014", True, None, 0, 9014.5):
                    with self.assertRaises(ValueError):
                        aui.net_steps(cfg, bad)
                self.assertIn("UA_DIRETTA_MTU=9000", Path(aui.net_steps(cfg, 9000)[0][1][-1]).read_text())   # any value in range
                argv = aui.net_steps(cfg, 16128)[0][1]
                self.assertEqual(argv[2:6], ["--cli", "--only", "diretta-network", "--unattended"])
                ans = Path(argv[-1]).read_text()
                for want in ("UA_DIRETTA_NET=Y", "UA_DIRETTA_MTU=16128", "UA_MTU_RECONFIGURE=Y"):
                    self.assertIn(want, ans)
                self.assertEqual(oct(Path(argv[-1]).stat().st_mode & 0o777), "0o600")
            finally:
                aui.NET_LINK, aui.NET_LIVE, aui.STATE_DIR = old

    def test_self_update_redeploys_the_installed_interface(self):
        with tempfile.TemporaryDirectory() as t:
            tp = Path(t); repo = tp / "repo"; (repo / "web-ui").mkdir(parents=True); (repo / "extras").mkdir()
            (repo / "web-ui" / "audiophile-ui.py").write_text("X = 2\n")
            (repo / "web-ui" / "audiophile-ui.service").write_text("[Service]\nExecStart=/x\n")
            (repo / "extras" / "answers-example.env").write_text("#UA_A=1\n")
            calls = tp / "calls"; bindir = tp / "bin"; bindir.mkdir()
            for n in ("systemctl-stub", "systemd-run-stub"):
                f = bindir / n; f.write_text(f'#!/bin/bash\necho "{n} $*" >> {calls}\n'); f.chmod(0o755)
            old = (aui.UI_INSTALL_DIR, aui.UI_UNIT_DIR, aui.SYSTEMCTL, aui.SYSTEMD_RUN)
            aui.UI_INSTALL_DIR, aui.UI_UNIT_DIR = tp / "lib", tp / "units"
            aui.SYSTEMCTL, aui.SYSTEMD_RUN = str(bindir / "systemctl-stub"), str(bindir / "systemd-run-stub")
            try:
                (tp / "lib").mkdir(); (tp / "lib" / "audiophile-ui.py").write_text("X = 1\n")        # the stale installed copy
                log = open(tp / "log", "w+")
                self.assertEqual(aui.redeploy_ui(str(repo))(log), 0)
                self.assertEqual((tp / "lib" / "audiophile-ui.py").read_text(), "X = 2\n")
                self.assertEqual(oct((tp / "lib" / "audiophile-ui.py").stat().st_mode & 0o777), "0o755")
                self.assertEqual((tp / "lib" / "answers-example.env").read_text(), "#UA_A=1\n")
                self.assertTrue((tp / "units" / "audiophile-ui.service").exists())
                c = calls.read_text()
                self.assertIn("systemctl-stub daemon-reload", c); self.assertIn("stop audiophile-ui.service", c)   # delayed restart
                log.flush(); self.assertIn("Ctrl+F5", (tp / "log").read_text())
                calls.unlink(); log = open(tp / "log", "w+")
                self.assertEqual(aui.redeploy_ui(str(repo))(log), 0)                                  # nothing new: no restart
                log.flush(); self.assertFalse(calls.exists()); self.assertIn("already up to date", (tp / "log").read_text())
                (repo / "web-ui" / "audiophile-ui.py").write_text("def broken(:\n")
                log = open(tp / "log", "w+")
                self.assertEqual(aui.redeploy_ui(str(repo))(log), 1)                                   # never install a broken file
                self.assertEqual((tp / "lib" / "audiophile-ui.py").read_text(), "X = 2\n")
                self.assertFalse(calls.exists())
                self.assertEqual(aui.redeploy_ui(str(tp / "nope"))(open(tp / "log", "w+")), 1)
            finally:
                aui.UI_INSTALL_DIR, aui.UI_UNIT_DIR, aui.SYSTEMCTL, aui.SYSTEMD_RUN = old

    def test_tune_version_comes_from_the_installed_binary(self):
        with tempfile.TemporaryDirectory() as t:
            tp = Path(t); old = (aui.TUNE_BIN, aui.TUNE_STATE, aui.TUNE_UNIT)
            aui.TUNE_BIN, aui.TUNE_STATE, aui.TUNE_UNIT = tp / "tune-server", tp / "tune.env", tp / "no-unit"
            def fake(body, mtime):
                aui.TUNE_BIN.write_text("#!/bin/bash\n" + body + "\n"); aui.TUNE_BIN.chmod(0o755); os.utime(aui.TUNE_BIN, (mtime, mtime))
            try:
                self.assertIsNone(aui.tune_binary_version())                              # not installed
                fake('echo "tune-server v1.0.0-rc21 (build 123)"', 1000)
                self.assertEqual(aui.tune_binary_version(), "1.0.0-rc21")
                aui.TUNE_STATE.write_text("TUNE_VERSION=1.0.0-rc20\nTUNE_DIRETTA=1\n")     # stale: updated by hand since
                aui._tag_cache["tune-1"] = (time.time(), "1.0.0-rc21")
                st = aui.tune_status()
                self.assertEqual(st["installed"], "1.0.0-rc21"); self.assertFalse(st["update_available"])
                fake('echo 1.0.0-rc22', 2000); self.assertEqual(aui.tune_binary_version(), "1.0.0-rc22")   # re-read when the binary changes
                fake('echo "no version here"', 3000); self.assertIsNone(aui.tune_binary_version())
                self.assertEqual(aui.tune_status()["installed"], "1.0.0-rc20")             # falls back to the state file
                fake('echo 1.0.0; exit 3', 4000); self.assertIsNone(aui.tune_binary_version())  # failing binary: ignored
                fake('sleep 30', 5000)
                t0 = time.time(); self.assertIsNone(aui.tune_binary_version()); self.assertLess(time.time() - t0, 10)   # hang: killed
            finally:
                aui.TUNE_BIN, aui.TUNE_STATE, aui.TUNE_UNIT = old; aui._bin_cache.clear()

    def test_update_tolerates_moved_tags_and_keeps_the_service_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp); (home / "DirettaRendererUPnP" / ".git").mkdir(parents=True)
            old = (aui.pwd, aui.unit_known, aui.service_active, aui.unit_enabled)
            aui.pwd = types.SimpleNamespace(getpwnam=lambda u: types.SimpleNamespace(pw_dir=str(home), pw_uid=os.getuid(), pw_gid=os.getgid()))
            cfg = {"USER_NAME": "u", "DRUP_DIR": str(home / "DirettaRendererUPnP"), "DRUP_BUILD_ENV": "LLVM=1"}
            try:
                aui.unit_known, aui.service_active, aui.unit_enabled = (lambda u: True), (lambda u: True), (lambda u: True)
                steps = aui.plan_steps("drup", cfg)
                self.assertIn("git fetch --tags --prune --force", steps[0][1][-1])             # tags moved upstream: do not abort
                self.assertEqual([d for d, _ in steps], ["git pull", "stop service", "build", "deploy", "start service"])
                self.assertEqual(steps[-1][1], ["systemctl", "restart", "diretta-renderer.service"])   # a running service is restarted
                aui.unit_known, aui.service_active, aui.unit_enabled = (lambda u: True), (lambda u: False), (lambda u: False)
                steps = aui.plan_steps("drup", cfg); self.assertEqual([d for d, _ in steps][-2:], ["keep service disabled", "start service"])
                log = tempfile.TemporaryFile("w+")
                self.assertEqual(steps[-1][1](log), 0); log.seek(0); self.assertIn("left stopped", log.read())   # NOT started
                calls = []
                orig = aui.subprocess.run
                aui.subprocess.run = lambda *a, **k: (calls.append(a[0]), types.SimpleNamespace(returncode=0))[1]
                try:
                    self.assertEqual(steps[-2][1](tempfile.TemporaryFile("w+")), 0)
                finally:
                    aui.subprocess.run = orig
                self.assertIn(["systemctl", "disable", "diretta-renderer.service"], calls)             # the deployer's enable is undone
                aui.unit_known = lambda u: False                                                       # never deployed: old behaviour
                self.assertEqual(aui.plan_steps("drup", cfg)[-1][1], ["systemctl", "restart", "diretta-renderer.service"])
                s2 = {"USER_NAME": "u", "S2D_DIR": str(home / "DirettaRendererUPnP"), "S2D_BUILD_ENV": ""}
                aui.unit_known, aui.service_active, aui.unit_enabled = (lambda u: True), (lambda u: False), (lambda u: False)
                self.assertEqual([d for d, _ in aui.plan_steps("s2d", s2)][-2:], ["keep service disabled", "start service"])
            finally:
                aui.pwd, aui.unit_known, aui.service_active, aui.unit_enabled = old

    def test_rebuild_forces_the_newest_sdk(self):
        with tempfile.TemporaryDirectory() as t:
            home = Path(t); (home / "DirettaRendererUPnP" / ".git").mkdir(parents=True)
            for n in ("DirettaHostSDK_160_3", "DirettaHostSDK_0_160_4"):
                (home / n).mkdir()
            old = aui.pwd
            aui.pwd = types.SimpleNamespace(getpwnam=lambda u: types.SimpleNamespace(pw_dir=str(home), pw_uid=os.getuid(), pw_gid=os.getgid()))
            try:
                cfg = {"USER_NAME": "u", "DRUP_DIR": str(home / "DirettaRendererUPnP"), "DRUP_BUILD_ENV": "LLVM=1"}
                steps = aui.plan_steps("drup", cfg)
                build = [argv for desc, argv in steps if desc == "build"][0][-1]
                self.assertIn(f"DIRETTA_SDK_PATH='{home}/DirettaHostSDK_0_160_4' LLVM=1 ./install.sh --build", build)
            finally:
                aui.pwd = old

    def test_pick_sdk_newest_valid_only(self):
        e = aui.pick_sdk(self.INDEX, "https://h.example/")
        self.assertEqual(e["name"], "DirettaHostSDK_0_160_4")
        self.assertEqual(e["url"], "https://h.example/a1b2/DirettaHostSDK_0_160_4.tar.zst")
        self.assertIsNone(aui.pick_sdk([], "https://h/")); self.assertIsNone(aui.pick_sdk("nope", "https://h/"))

    def test_safe_members(self):
        self.assertTrue(aui.safe_sdk_members(["DirettaHostSDK_0_1_2/", "DirettaHostSDK_0_1_2/lib/a.a"]))
        for bad in (["/etc/passwd"], ["DirettaHostSDK_0_1_2/../../x"], ["other/a"], [], ["../DirettaHostSDK_0_1_2/a"]):
            self.assertFalse(aui.safe_sdk_members(bad), bad)

    def _serve(self, root):
        h = lambda *a, **k: http.server.SimpleHTTPRequestHandler(*a, directory=root, **k)
        h.log_message = lambda *a: None
        class Q(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a): pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), lambda *a, **k: Q(*a, directory=root, **k))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    @unittest.skipUnless(shutil.which("zstd"), "zstd not installed")
    def test_download_and_extract_end_to_end(self):
        with tempfile.TemporaryDirectory() as t:
            root, home = Path(t, "www"), Path(t, "home"); (root / "a1b2").mkdir(parents=True); home.mkdir()
            src = Path(t, "src", "DirettaHostSDK_0_160_4", "lib"); src.mkdir(parents=True); (src / "libDirettaHost_x64-linux-15v3.a").write_text("fake")
            subprocess.run(["tar", "--zstd", "-cf", str(root / "a1b2" / "DirettaHostSDK_0_160_4.tar.zst"), "-C", str(Path(t, "src")), "DirettaHostSDK_0_160_4"], check=True)
            (root / "checkdl.json").write_text(json.dumps([{"name": "DirettaHostSDK_0_160_4", "url": "a1b2/DirettaHostSDK_0_160_4.tar.zst", "filename": "DirettaHostSDK_0_160_4.tar.zst"}]))
            srv = self._serve(str(root))
            old = (aui.SDK_BASE, aui.pwd, dict(aui._tag_cache)); aui._tag_cache.clear()
            aui.SDK_BASE = f"http://127.0.0.1:{srv.server_address[1]}/"
            aui.pwd = types.SimpleNamespace(getpwnam=lambda u: types.SimpleNamespace(pw_dir=str(home), pw_uid=os.getuid(), pw_gid=os.getgid()))
            try:
                entry = aui.sdk_remote()
                self.assertEqual(entry["name"], "DirettaHostSDK_0_160_4")
                self.assertEqual(aui.sdk_installed(str(home)), [])
                log = tempfile.TemporaryFile("w+")
                for _, fn in aui.sdk_steps({"USER_NAME": "u"}, entry, "10.0.0.9"):
                    self.assertEqual(fn(log), 0)
                log.seek(0); out = log.read()
                self.assertEqual(aui.sdk_installed(str(home)), ["DirettaHostSDK_0_160_4"])
                self.assertTrue((home / "DirettaHostSDK_0_160_4" / "lib" / "libDirettaHost_x64-linux-15v3.a").exists())
                self.assertIn("accepted the Diretta Host SDK Terms", out)
            finally:
                srv.shutdown(); aui.SDK_BASE, aui.pwd = old[0], old[1]; aui._tag_cache.clear(); aui._tag_cache.update(old[2])

    def test_missing_zstd_is_reported_not_crashed(self):
        with tempfile.TemporaryDirectory() as t:
            home = Path(t, "home"); home.mkdir()
            (home / "DirettaHostSDK_0_1_2.tar.zst").write_bytes(b"x")
            old = (aui.pwd, aui.shutil.which, aui.os.geteuid)
            aui.pwd = types.SimpleNamespace(getpwnam=lambda u: types.SimpleNamespace(pw_dir=str(home), pw_uid=os.getuid(), pw_gid=os.getgid()))
            aui.shutil.which = lambda n: None; aui.os.geteuid = lambda: 1000
            try:
                log = tempfile.TemporaryFile("w+")
                steps = aui.sdk_steps({"USER_NAME": "u"}, {"name": "n", "filename": "DirettaHostSDK_0_1_2.tar.zst", "url": "http://x/"}, "c")
                self.assertEqual(steps[1][1](log), 1)
                log.seek(0); self.assertIn("zstd", log.read())
            finally:
                aui.pwd, aui.shutil.which, aui.os.geteuid = old

    @unittest.skipUnless(shutil.which("zstd"), "zstd not installed")
    def test_hostile_archive_refused(self):
        with tempfile.TemporaryDirectory() as t:
            home = Path(t, "home"); home.mkdir(); bad = Path(t, "DirettaHostSDK_0_1_2.tar.zst")
            d = Path(t, "w", "other"); d.mkdir(parents=True); (d / "evil").write_text("x")
            subprocess.run(["tar", "--zstd", "-cf", str(bad), "-C", str(Path(t, "w")), "other"], check=True)
            old = aui.pwd
            aui.pwd = types.SimpleNamespace(getpwnam=lambda u: types.SimpleNamespace(pw_dir=str(home), pw_uid=os.getuid(), pw_gid=os.getgid()))
            try:
                (home / bad.name).write_bytes(bad.read_bytes())
                log = tempfile.TemporaryFile("w+")
                steps = aui.sdk_steps({"USER_NAME": "u"}, {"name": "n", "filename": bad.name, "url": "http://x/"}, "c")
                self.assertEqual(steps[1][1](log), 1)             # extract step refuses
                log.seek(0); self.assertIn("Unexpected archive layout", log.read())
                self.assertFalse((home / "other").exists())
            finally:
                aui.pwd = old


class PageI18n(unittest.TestCase):
    """The page is bilingual: every marked element and every t('…') text must have a French entry."""
    def setUp(self):
        self.page = aui.PAGE
        m = re.search(r"const FR=\{(.*?)\n\};", self.page, re.S)
        self.fr_src = m.group(1)

    def fr_has(self, key):
        return ("'" + key.replace("'", "\\'") + "':") in self.fr_src

    def test_every_marked_element_is_translated(self):
        ids = set(re.findall(r'data-(?:t|tt|ta|tp)="([^"]+)"', self.page))
        self.assertGreater(len(ids), 40)
        missing = sorted(i for i in ids if not self.fr_has(i))
        self.assertEqual(missing, [])

    def test_every_js_text_is_translated(self):
        js = self.page[self.page.index("<script>"):]
        js = js[js.index("/* ---------- Power"):]
        texts = set()
        for m in re.finditer(r"\bt\(", js):
            depth, k = 1, m.end()
            while depth and k < len(js):
                depth += {"(": 1, ")": -1}.get(js[k], 0); k += 1
            for lit in re.findall(r"'((?:[^'\\]|\\.)*)'", js[m.end():k]):
                lit = lit.replace("\\'", "'")
                if " " in lit or lit[:1].isupper():          # skip identifiers such as 'reboot'
                    texts.add(lit)
        texts |= {"Real-time kernel", "Running", "Finished", "Failed", "Interrupted"}
        self.assertGreater(len(texts), 30)
        self.assertEqual(sorted(s for s in texts if not self.fr_has(s)), [])

    def test_advanced_form_texts_are_translated(self):
        cat = aui.parse_catalog((Path(__file__).resolve().parents[2] / "extras" / "answers-example.env").read_text())
        self.assertGreater(len(cat), 50)
        self.assertEqual(sorted({o["desc"] for o in cat if o["desc"] and not self.fr_has(o["desc"])}), [])

    def test_default_language_follows_the_config(self):
        with tempfile.TemporaryDirectory() as t:
            old = aui.CONF_DIR; aui.CONF_DIR = Path(t)
            try:
                (Path(t) / "components.env").write_text("UI_LANG=fr\n")
                self.assertEqual(aui.load_config().get("UI_LANG"), "fr")
            finally:
                aui.CONF_DIR = old


class UnitFile(unittest.TestCase):
    def test_no_sandboxing_that_breaks_the_wizard(self):
        text = (Path(__file__).resolve().parents[1] / "audiophile-ui.service").read_text()
        active = [l.strip().split("=")[0] for l in text.splitlines() if l.strip() and not l.lstrip().startswith("#")]
        for bad in ("NoNewPrivileges", "ProtectKernelModules", "PrivateTmp", "ProtectControlGroups",
                    "ProtectSystem", "ProtectHome", "ReadOnlyPaths"):
            self.assertNotIn(bad, active)


class Catalog(unittest.TestCase):
    def test_real_catalog(self):
        text = (Path(__file__).resolve().parents[2] / "extras" / "answers-example.env").read_text()
        cat = aui.parse_catalog(text)
        keys = {c["key"]: c for c in cat}
        self.assertGreater(len(cat), 40)
        self.assertEqual(keys["UA_KERNEL_RT"]["type"], "bool")
        self.assertEqual(keys["UA_KERNEL_RT"]["module"], "01-kernel-rt")
        self.assertEqual(keys["UA_WEBUI_DRUP_BUILD_ENV"]["default"], "LLVM=1")

    def test_render_answers(self):
        self.assertEqual(aui.render_answers({"UA_A": "Y"}), "UA_A=Y\n")
        self.assertIn("'a b'", aui.render_answers({"UA_A": "a b"}))
        for bad in ({"A": "1"}, {"UA_A": "x\ny"}, {"UA_a": "1"}, {"UA_A": 1}):
            with self.assertRaises(ValueError):
                aui.render_answers(bad)
        # round-trip through a real shell: no injection
        out = aui.render_answers({"UA_A": "$(echo pwned); `id` 'q'"})
        r = __import__("subprocess").run(["bash", "-c", out + 'printf %s "$UA_A"'], capture_output=True, text=True)
        self.assertEqual(r.stdout, "$(echo pwned); `id` 'q'")

    def test_strip_ansi(self):
        self.assertEqual(aui.strip_ansi("\x1b[0;32m[1] STEP\x1b[0m ok\r\n"), "[1] STEP ok\n")


class SetupRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        aui.STATE_DIR = self.t / "state"
        (self.t / "setup.sh").write_text('''#!/bin/bash
[[ -t 0 ]] && echo "TTY=yes" || echo "TTY=no"
echo "ARGS: $*  SUDO_USER=$SUDO_USER"
while [[ $# -gt 0 ]]; do [[ "$1" == --answers ]] && source "$2"; shift; done
if [[ -n "${UA_COLOR:-}" ]]; then echo "answer=$UA_COLOR"; exit 0; fi
read -r -p "Name? " n; echo "hello $n"; exit 3
''')
        self.cfg = {"SELF_DIR": str(self.t), "USER_NAME": getpass.getuser()}
        self.run_ = aui.SetupRun()

    def tearDown(self):
        self.tmp.cleanup()

    def wait(self, pred, timeout=8):
        end = time.time() + timeout
        while time.time() < end:
            if pred():
                return True
            time.sleep(0.05)
        return False

    def test_interactive_relays_prompt_and_input(self):
        self.run_.start(self.cfg, "interactive", {}, False)
        self.assertTrue(self.wait(lambda: "Name?" in self.run_.read(0)["text"]))
        out = self.run_.read(0)["text"]
        self.assertIn("TTY=yes", out)            # the wizard sees a real terminal
        self.assertIn(f"SUDO_USER={getpass.getuser()}", out)
        self.assertIn("--cli", out)
        self.run_.send("bob")
        self.assertTrue(self.wait(lambda: not self.run_.running))
        self.assertIn("hello bob", self.run_.read(0)["text"])
        st = self.run_.status()
        self.assertEqual((st["status"], st["rc"]), ("failed", 3))   # rc!=0 is reported as failed

    def test_guided_passes_answers(self):
        self.run_.start(self.cfg, "guided", {"UA_COLOR": "blue sky"}, True)
        self.assertTrue(self.wait(lambda: not self.run_.running))
        out = self.run_.read(0)["text"]
        self.assertIn("answer=blue sky", out)
        self.assertIn("--unattended", out); self.assertIn("--dry-run", out)
        self.assertEqual(self.run_.status()["status"], "done")
        self.assertEqual(oct((aui.STATE_DIR / "answers.env").stat().st_mode & 0o777), "0o600")

    def test_autooff_flag_only_in_setup_mode(self):
        (self.t / "conf").mkdir(); aui.CONF_DIR = self.t / "conf"
        (aui.CONF_DIR / "components.env").write_text("AUTH=none\n")
        self.run_.start(self.cfg, "guided", {"UA_COLOR": "x"}, False)
        self.assertTrue(self.wait(lambda: not self.run_.running))
        self.assertTrue(self.wait(lambda: self.run_.status()["status"] == "done"))
        self.assertTrue((aui.STATE_DIR / "autooff").exists()); self.assertTrue(self.run_.status()["autooff"])
        # a dry run never arms the switch-off, and a new run clears a stale flag
        self.run_.start(self.cfg, "guided", {"UA_COLOR": "x"}, True)
        self.assertTrue(self.wait(lambda: not self.run_.running)); time.sleep(0.2)
        self.assertFalse((aui.STATE_DIR / "autooff").exists())
        # token mode (persistent UI) never arms it
        (aui.CONF_DIR / "components.env").write_text("AUTH=token\n")
        self.run_.start(self.cfg, "guided", {"UA_COLOR": "x"}, False)
        self.assertTrue(self.wait(lambda: not self.run_.running)); time.sleep(0.2)
        self.assertFalse((aui.STATE_DIR / "autooff").exists())

    def test_second_start_refused_and_reboot_is_interrupted(self):
        self.run_.start(self.cfg, "interactive", {}, False)
        self.assertTrue(self.wait(lambda: "Name?" in self.run_.read(0)["text"]))
        with self.assertRaises(RuntimeError):
            self.run_.start(self.cfg, "interactive", {}, False)
        # a new process (service restarted after reboot) sees a stale "running" state
        fresh = aui.SetupRun()
        self.assertEqual(fresh.status()["status"], "interrupted")
        self.run_.interrupt()
        self.assertTrue(self.wait(lambda: not self.run_.running))

    def test_rejects_bad_config_and_input(self):
        with self.assertRaises(ValueError):
            self.run_.start({"SELF_DIR": str(self.t / "nope"), "USER_NAME": "x"}, "interactive", {}, False)
        with self.assertRaises(ValueError):
            self.run_.start(self.cfg, "bogus", {}, False)
        with self.assertRaises(RuntimeError):
            self.run_.send("x")


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        aui.CONF_DIR = Path(cls.tmp.name); aui.STATE_DIR = Path(cls.tmp.name, "state")
        (aui.CONF_DIR / "token").write_text("s3cret\n")
        (aui.CONF_DIR / "components.env").write_text("USER_NAME=nobody-xyz\n")
        aui._tag_cache["https://github.com/cometdom/DirettaRendererUPnP.git"] = (1e18, "v9.9.9")
        aui._tag_cache["https://github.com/cometdom/slim2Diretta.git"] = (1e18, "v9.9.9")
        aui._tag_cache["https://github.com/cometdom/fedora-audiophile-setup.git"] = (1e18, "v9.9.9")
        aui._tag_cache["tune-0"] = aui._tag_cache["tune-1"] = (1e18, "9.9.9")      # never reach the real Tune API from tests
        import socket
        s = socket.create_server(("127.0.0.1", 0)); cls.port = s.getsockname()[1]
        cls.srv = aui.Server(s); cls.srv.timeout = 0.2
        cls.t = threading.Thread(target=lambda: [cls.srv.handle_request() for _ in iter(int, 1) if not cls.stop], daemon=True)
        cls.stop = False; cls.t.start()

    @classmethod
    def tearDownClass(cls):
        cls.stop = True; cls.tmp.cleanup()

    def req(self, path, method="GET", body=None, headers=None):
        h = dict(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    def test_flow(self):
        self.assertEqual(self.req("/")[0], 200)                       # page is public
        self.assertEqual(self.req("/api/status")[0], 401)             # API is not
        self.assertEqual(self.req("/login", "POST", {"token": "s3cret"})[0], 403)  # no X-AUI header
        c, _, _ = self.req("/login", "POST", {"token": "nope"}, {"X-AUI": "1"})
        self.assertEqual(c, 401)
        c, _, hd = self.req("/login", "POST", {"token": "s3cret"}, {"X-AUI": "1"})
        self.assertEqual(c, 200)
        cookie = hd["Set-Cookie"].split(";")[0]
        self.assertIn("HttpOnly", hd["Set-Cookie"]); self.assertIn("SameSite=Strict", hd["Set-Cookie"])
        c, body, _ = self.req("/api/status", headers={"Cookie": cookie})
        self.assertEqual(c, 200)
        names = [x["name"] for x in json.loads(body)["components"]]
        self.assertEqual(names, ["drup", "s2d", "self", "tune"])
        # Bearer works for scripts
        self.assertEqual(self.req("/api/status", headers={"Authorization": "Bearer s3cret"})[0], 200)
        # update of a component that is not installed -> 400, never starts a job
        c, body, _ = self.req("/api/update/drup", "POST", {}, {"X-AUI": "1", "Cookie": cookie})
        self.assertEqual(c, 400, body)
        os.environ["AUI_LIB_DIR"] = str(Path(__file__).resolve().parents[2] / "extras")
        c, body, _ = self.req("/api/catalog", headers={"Cookie": cookie})
        self.assertEqual(c, 200); self.assertGreater(len(json.loads(body)["options"]), 40)
        c, body, _ = self.req("/api/setup/start", "POST", {"mode": "interactive"}, {"X-AUI": "1", "Cookie": cookie})
        self.assertEqual(c, 400, body)   # no SELF_DIR configured → refused, nothing launched
        self.assertEqual(self.req("/api/setup/start", "POST", {}, {"X-AUI": "1"})[0], 401)
        # setup mode (AUTH=none): no token needed, but LAN-only + Host checks stay
        (aui.CONF_DIR / "components.env").write_text("USER_NAME=nobody-xyz\nAUTH=none\n")
        self.assertEqual(self.req("/api/status")[0], 200)
        self.assertEqual(self.req("/api/status", headers={"Host": "attacker.example.com"})[0], 403)
        self.assertEqual(self.req("/api/shutdown", "POST", {}, {})[0], 403)          # needs X-AUI
        (aui.CONF_DIR / "components.env").write_text("USER_NAME=nobody-xyz\n")        # back to token mode
        self.assertEqual(self.req("/api/status")[0], 401)
        self.assertEqual(self.req("/api/shutdown", "POST", {}, {"X-AUI": "1", "Cookie": cookie})[0], 400)  # only in setup mode
        # "keep this page": setup mode -> persistent mode, token required from then on
        (aui.CONF_DIR / "components.env").write_text("USER_NAME=nobody-xyz\nAUTH=none\n")
        aui.STATE_DIR.mkdir(parents=True, exist_ok=True); (aui.STATE_DIR / "autooff").write_text("1")
        self.assertEqual(self.req("/api/keep", "POST", {}, {})[0], 403)                  # needs X-AUI
        c, body, hd = self.req("/api/keep", "POST", {}, {"X-AUI": "1"})
        self.assertEqual(c, 200); self.assertEqual(json.loads(body)["token"], "s3cret")
        self.assertIn("HttpOnly", hd["Set-Cookie"])
        conf = (aui.CONF_DIR / "components.env").read_text()
        self.assertIn("AUTH=token", conf); self.assertNotIn("AUTH=none", conf); self.assertIn("USER_NAME=nobody-xyz", conf)
        self.assertEqual(oct((aui.CONF_DIR / "components.env").stat().st_mode & 0o777), "0o600")
        self.assertFalse((aui.STATE_DIR / "autooff").exists())
        self.assertEqual(self.req("/api/status")[0], 401)                                 # now needs the token
        c, body, _ = self.req("/api/setup/status", headers={"Cookie": hd["Set-Cookie"].split(";")[0]})
        self.assertEqual(c, 200); self.assertFalse(json.loads(body)["setup_mode"])
        self.assertEqual(self.req("/api/keep", "POST", {}, {"X-AUI": "1", "Cookie": cookie})[0], 400)  # only in setup mode
        # power: needs auth + header, validates the action, refuses while a run is live
        calls = []; aui.run_power = lambda a: calls.append(a)
        self.assertEqual(self.req("/api/power", "POST", {"action": "reboot"}, {"X-AUI": "1"})[0], 401)
        hdr = {"X-AUI": "1", "Cookie": cookie}
        self.assertEqual(self.req("/api/power", "POST", {"action": "format"}, hdr)[0], 400)
        self.assertEqual(self.req("/api/power", "POST", {"action": "reboot"}, hdr)[0], 202)
        self.assertEqual(self.req("/api/power", "POST", {"action": "poweroff"}, hdr)[0], 202)
        time.sleep(0.3); self.assertEqual(sorted(calls), ["poweroff", "reboot"])
        aui.alsa_running, orig = (lambda *a: True), aui.alsa_running
        c, body, _ = self.req("/api/power", "POST", {"action": "reboot"}, hdr)
        self.assertEqual(c, 409); self.assertTrue(json.loads(body)["playing"])
        self.assertEqual(self.req("/api/power", "POST", {"action": "reboot", "force": True}, hdr)[0], 202)
        aui.alsa_running = orig
        aui.JOB.running = True
        self.assertEqual(self.req("/api/power", "POST", {"action": "reboot", "force": True}, hdr)[0], 409)
        aui.JOB.running = False
        c, body, _ = self.req("/api/sdk/download", "POST", {}, hdr)
        self.assertEqual(c, 400); self.assertIn("accept", json.loads(body)["error"].lower())
        self.assertEqual(self.req("/api/sdk/download", "POST", {"accept": "yes"}, hdr)[0], 400)   # must be literally true
        self.assertEqual(self.req("/api/sdk", headers={"Cookie": cookie})[0], 200)
        self.assertEqual(self.req("/api/update/evil", "POST", {}, {"X-AUI": "1", "Cookie": cookie})[0], 404)


if __name__ == "__main__":
    unittest.main()
