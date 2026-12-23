import importlib.util, json, os, tempfile, threading, unittest, urllib.request, urllib.error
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
        self.assertEqual(self.req("/api/update/evil", "POST", {}, {"X-AUI": "1", "Cookie": cookie})[0], 404)


if __name__ == "__main__":
    unittest.main()
