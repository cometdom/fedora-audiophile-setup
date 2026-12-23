import getpass, importlib.util, json, os, tempfile, threading, time, unittest, urllib.request, urllib.error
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
        self.assertEqual(names, ["drup", "s2d", "self"])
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
        self.assertEqual(self.req("/api/update/evil", "POST", {}, {"X-AUI": "1", "Cookie": cookie})[0], 404)


if __name__ == "__main__":
    unittest.main()
