#!/usr/bin/env python3
"""audiophile-ui — optional web UI of fedora-audiophile-setup.

v1 scope: check for, and apply, updates of DirettaRendererUPnP, slim2Diretta
and this repository. Fedora's own `dnf update` is deliberately NOT offered
(it can pull a stock non-RT kernel and move the default GRUB entry).

Design constraints (see docs/en/web-ui.md):
  * Python 3 standard library only.
  * Socket-activated by systemd and exits when idle: nothing is resident
    while music plays.
  * LAN only (loopback / private / link-local / ULA peers) AND authenticated
    with a generated secret.
  * One update job at a time, refused while an ALSA stream is running.
"""
from __future__ import annotations

import hashlib
import hmac
import http.server
import ipaddress
import json
import os
import pwd
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

CONF_DIR = Path(os.environ.get("AUI_CONF_DIR", "/etc/audiophile-ui"))
STATE_DIR = Path(os.environ.get("AUI_STATE_DIR", "/var/lib/audiophile-ui"))
IDLE_EXIT_SECONDS = int(os.environ.get("AUI_IDLE_EXIT", "300"))
TAG_CACHE_SECONDS = 600
COOKIE = "aui_session"

# name -> static description. Per-host values (user/dirs/build env) come from
# CONF_DIR/components.env, written by modules/15-web-ui.sh.
COMPONENTS = {
    "drup": {
        "label": "DirettaRendererUPnP",
        "repo": "https://github.com/cometdom/DirettaRendererUPnP.git",
        "service": "diretta-renderer.service",
        "conf_dir": "DRUP_DIR", "conf_env": "DRUP_BUILD_ENV",
    },
    "s2d": {
        "label": "slim2Diretta",
        "repo": "https://github.com/cometdom/slim2Diretta.git",
        "service": "slim2diretta.service",
        "conf_dir": "S2D_DIR", "conf_env": "S2D_BUILD_ENV",
    },
    "self": {
        "label": "fedora-audiophile-setup",
        "repo": "https://github.com/cometdom/fedora-audiophile-setup.git",
        "service": None,
        "conf_dir": "SELF_DIR", "conf_env": None,
    },
}

_SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


# --------------------------------------------------------------------------
# Pure helpers (unit-tested)
# --------------------------------------------------------------------------

def parse_semver(tag: str):
    m = _SEMVER.match(tag.strip())
    return tuple(int(x) for x in m.groups()) if m else None


def latest_tag(tags):
    best = None
    for t in tags:
        v = parse_semver(t)
        if v and (best is None or v > best[0]):
            best = (v, t)
    return best[1] if best else None


def update_available(installed: str | None, latest: str | None) -> bool:
    a = parse_semver(installed or "")
    b = parse_semver(latest or "")
    return bool(a and b and b > a)


def is_lan_peer(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_private or ip.is_link_local


def session_value(token: str) -> str:
    return hmac.new(token.encode(), b"audiophile-ui-session", hashlib.sha256).hexdigest()


def parse_env_file(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k.strip()] = v
    return out


def build_env_ok(env: str) -> bool:
    """Build env is forwarded to a shell: allow only VAR=value pairs."""
    return all(re.fullmatch(r"[A-Z_][A-Z0-9_]*=[A-Za-z0-9_.+-]*", p) for p in env.split())


def alsa_running(proc_root: str = "/proc/asound") -> bool:
    try:
        for p in Path(proc_root).glob("card*/pcm*p/sub*/status"):
            try:
                if p.read_text().startswith("state: RUNNING"):
                    return True
            except OSError:
                continue
    except OSError:
        pass
    return False


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------

class Job:
    """At most one update at a time; log is appended to a file."""

    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.component = None
        self.rc = None
        self.log_path = STATE_DIR / "job.log"

    def start(self, component: str, steps) -> bool:
        with self.lock:
            if self.running:
                return False
            self.running, self.component, self.rc = True, component, None
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text(f"# update {component} — {time.ctime()}\n")
        threading.Thread(target=self._run, args=(steps,), daemon=True).start()
        return True

    def _run(self, steps):
        rc = 0
        with open(self.log_path, "a", buffering=1) as log:
            for desc, argv in steps:
                log.write(f"\n$ {desc}\n")
                try:
                    p = subprocess.run(argv, stdout=log, stderr=subprocess.STDOUT,
                                       stdin=subprocess.DEVNULL)
                    rc = p.returncode
                except OSError as e:
                    log.write(f"cannot run: {e}\n")
                    rc = 127
                if rc != 0:
                    log.write(f"\n!! step failed (rc={rc}) — stopping.\n")
                    break
            else:
                log.write("\n== done ==\n")
        with self.lock:
            self.rc, self.running = rc, False


JOB = Job()
_tag_cache: dict[str, tuple[float, str | None]] = {}


def load_config() -> dict:
    cfg = {}
    try:
        cfg = parse_env_file((CONF_DIR / "components.env").read_text())
    except OSError:
        pass
    return cfg


def load_token() -> str | None:
    try:
        t = (CONF_DIR / "token").read_text().strip()
        return t or None
    except OSError:
        return None


def run_out(argv, timeout=20) -> str | None:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        return p.stdout.strip() if p.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def remote_latest(repo: str) -> str | None:
    now = time.time()
    hit = _tag_cache.get(repo)
    if hit and now - hit[0] < TAG_CACHE_SECONDS:
        return hit[1]
    out = run_out(["git", "ls-remote", "--tags", "--refs", repo], timeout=15)
    tag = None
    if out:
        tag = latest_tag(line.split("refs/tags/")[-1] for line in out.splitlines() if "refs/tags/" in line)
    _tag_cache[repo] = (now, tag)
    return tag


def local_version(directory: str) -> str | None:
    if not directory or not Path(directory, ".git").exists():
        return None
    return run_out(["git", "-c", f"safe.directory={directory}", "-C", directory,
                    "describe", "--tags", "--abbrev=0"])


def service_active(unit: str | None) -> bool:
    if not unit:
        return False
    return subprocess.run(["systemctl", "is-active", "--quiet", unit]).returncode == 0


def component_status(name: str, cfg: dict) -> dict:
    c = COMPONENTS[name]
    directory = cfg.get(c["conf_dir"], "")
    installed = local_version(directory)
    latest = remote_latest(c["repo"])
    return {
        "name": name, "label": c["label"], "dir": directory or None,
        "installed": installed, "latest": latest,
        "present": installed is not None or bool(directory and Path(directory).exists()),
        "update_available": update_available(installed, latest),
        "service": c["service"], "service_active": service_active(c["service"]),
    }


def plan_steps(name: str, cfg: dict):
    """Return [(description, argv)] for the update of `name`, or raise ValueError."""
    c = COMPONENTS[name]
    directory = cfg.get(c["conf_dir"], "")
    user = cfg.get("USER_NAME", "")
    if not directory or not Path(directory, ".git").exists():
        raise ValueError(f"{c['label']} is not installed")
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        raise ValueError("configured build user does not exist") from None
    if Path(directory).stat().st_uid != uid:
        raise ValueError("clone is not owned by the configured build user")
    env = cfg.get(c["conf_env"], "") if c["conf_env"] else ""
    if not build_env_ok(env):
        raise ValueError("invalid build options in components.env")
    q = lambda s: "'" + s.replace("'", "'\\''") + "'"
    as_user = lambda script: ["runuser", "-u", user, "--", "bash", "-lc", script]
    pull_cmd = f"cd {q(directory)} && git fetch --tags --prune && git pull --ff-only"
    prefix = f"{env} " if env else ""
    steps = [("git pull", as_user(pull_cmd))]
    if name == "drup":
        steps += [
            ("stop service", ["systemctl", "stop", c["service"]]),
            ("build", as_user(f"cd {q(directory)} && {prefix}./install.sh --build")),
            ("deploy", ["bash", str(Path(directory) / "systemd" / "install-systemd.sh")]),
            ("start service", ["systemctl", "restart", c["service"]]),
        ]
    elif name == "s2d":
        steps += [
            ("stop service", ["systemctl", "stop", c["service"]]),
            ("update", as_user(f"cd {q(directory)} && {prefix}./install.sh --update")),
            ("start service", ["systemctl", "restart", c["service"]]),
        ]
    return steps


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Audiophile setup</title><style>
:root{color-scheme:light dark;--b:#d0d7de;--m:#6b7280}
body{font:15px/1.5 system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem}
h1{font-size:1.3rem}.card{border:1px solid var(--b);border-radius:8px;padding:.8rem 1rem;margin:.8rem 0}
.row{display:flex;justify-content:space-between;gap:1rem;align-items:center;flex-wrap:wrap}
.m{color:var(--m);font-size:.85rem}button{font:inherit;padding:.35rem .8rem;border-radius:6px;cursor:pointer}
pre{background:rgba(127,127,127,.12);padding:.6rem;border-radius:6px;max-height:20rem;overflow:auto;white-space:pre-wrap}
.ok{color:#1a7f37}.up{color:#b35900;font-weight:600}input{font:inherit;padding:.35rem}
</style></head><body><h1>Audiophile setup — updates</h1>
<div id="login" hidden><p>Enter the access token (see <code>/etc/audiophile-ui/token</code> on the host).</p>
<input id="tok" type="password" autocomplete="current-password"> <button id="go">Sign in</button> <span id="err" class="m"></span></div>
<div id="app" hidden><p id="play" class="m"></p><div id="list"></div>
<p class="m">System packages (<code>dnf update</code>) are intentionally not offered here: they can pull a non-RT kernel.</p>
<h2 style="font-size:1.05rem">Job log</h2><pre id="log">—</pre></div>
<script>
const H={'X-AUI':'1'};
const $=id=>document.getElementById(id);
async function api(p,o={}){const r=await fetch(p,{...o,headers:{...H,...(o.headers||{})}});
 if(r.status==401){$('login').hidden=false;$('app').hidden=true;throw 0}return r}
function el(t,c,x){const e=document.createElement(t);if(c)e.className=c;if(x!==undefined)e.textContent=x;return e}
async function refresh(){const s=await(await api('/api/status')).json();
 $('login').hidden=true;$('app').hidden=false;
 $('play').textContent=s.playing?'⚠ An audio stream is running — updates are refused.':'No audio stream detected.';
 const L=$('list');L.replaceChildren();
 for(const c of s.components){const d=el('div','card'),r=el('div','row'),l=el('div');
  l.append(el('strong','',c.label));
  l.append(el('div','m',c.present?`installed ${c.installed||'?'} · latest ${c.latest||'unknown (offline?)'}`:'not installed'));
  r.append(l);
  if(c.present){const b=el('button','',c.update_available?'Update':'Up to date');b.disabled=!c.update_available||s.job.running||s.playing;
   if(c.update_available){const w=el('span','up','update available');l.append(w)}else l.append(el('span','ok','✓'));
   b.onclick=async()=>{if(!confirm('Update '+c.label+'? The service is stopped and restarted.'))return;
    const r=await api('/api/update/'+c.name,{method:'POST'});if(!r.ok)alert((await r.json()).error);refresh()};r.append(b)}
  d.append(r);L.append(d)}
 const j=await(await api('/api/job')).json();$('log').textContent=j.log||'—';
 if(s.job.running)setTimeout(refresh,2000)}
$('go').onclick=async()=>{const r=await fetch('/login',{method:'POST',headers:{...H,'Content-Type':'application/json'},body:JSON.stringify({token:$('tok').value})});
 if(r.ok)refresh();else $('err').textContent='Invalid token'};
refresh().catch(()=>{});
</script></body></html>"""


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "audiophile-ui"
    sys_version = ""

    # -- plumbing ---------------------------------------------------------
    def log_message(self, fmt, *args):  # journald gets the unit's stderr
        sys.stderr.write("%s - %s\n" % (self.client_address[0], fmt % args))

    def _send(self, code, body: bytes, ctype="application/json", extra=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj, extra=()):
        self._send(code, json.dumps(obj).encode(), extra=extra)

    def _authed(self) -> bool:
        token = load_token()
        if not token:
            return False
        want = session_value(token)
        cookie = self.headers.get("Cookie", "")
        got = ""
        for part in cookie.split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                got = v
        bearer = self.headers.get("Authorization", "")
        if bearer.startswith("Bearer "):
            return hmac.compare_digest(bearer[7:].strip(), token)
        return hmac.compare_digest(got, want)

    def _guard(self, post=False) -> bool:
        self.server.touch()
        if not is_lan_peer(self.client_address[0]):
            self._json(403, {"error": "LAN only"})
            return False
        if post and self.headers.get("X-AUI") != "1":
            self._json(403, {"error": "missing header"})
            return False
        return True

    # -- routes -----------------------------------------------------------
    def do_GET(self):
        if not self._guard():
            return
        path = self.path.split("?")[0]
        if path == "/":
            return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
        if not self._authed():
            return self._json(401, {"error": "auth required"})
        if path == "/api/status":
            cfg = load_config()
            comps = [component_status(n, cfg) for n in COMPONENTS]
            return self._json(200, {
                "components": comps, "playing": alsa_running(),
                "job": {"running": JOB.running, "component": JOB.component, "rc": JOB.rc}})
        if path == "/api/job":
            try:
                log = JOB.log_path.read_text()[-20000:]
            except OSError:
                log = ""
            return self._json(200, {"log": log, "running": JOB.running, "rc": JOB.rc})
        self._json(404, {"error": "not found"})

    def do_POST(self):
        if not self._guard(post=True):
            return
        path = self.path.split("?")[0]
        if path == "/login":
            n = min(int(self.headers.get("Content-Length") or 0), 4096)
            try:
                tok = json.loads(self.rfile.read(n) or b"{}").get("token", "")
            except (ValueError, AttributeError):
                tok = ""
            real = load_token()
            time.sleep(0.5)  # blunt brute-force damper
            if real and isinstance(tok, str) and hmac.compare_digest(tok.strip(), real):
                cookie = f"{COOKIE}={session_value(real)}; HttpOnly; SameSite=Strict; Path=/; Max-Age=86400"
                return self._json(200, {"ok": True}, extra=[("Set-Cookie", cookie)])
            return self._json(401, {"error": "invalid token"})
        if not self._authed():
            return self._json(401, {"error": "auth required"})
        m = re.fullmatch(r"/api/update/(drup|s2d|self)", path)
        if not m:
            return self._json(404, {"error": "not found"})
        name = m.group(1)
        if alsa_running():
            return self._json(409, {"error": "an audio stream is running — refusing to update"})
        try:
            steps = plan_steps(name, load_config())
        except ValueError as e:
            return self._json(400, {"error": str(e)})
        if not JOB.start(name, steps):
            return self._json(409, {"error": "another update is already running"})
        self._json(202, {"started": name})


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, sock: socket.socket):
        super().__init__(sock.getsockname()[:2], Handler, bind_and_activate=False)
        self.socket.close()
        self.socket = sock
        self.last = time.time()

    def touch(self):
        self.last = time.time()

    def idle(self) -> bool:
        return not JOB.running and time.time() - self.last > IDLE_EXIT_SECONDS


def main() -> int:
    # systemd socket activation: LISTEN_FDS=1 → fd 3
    if os.environ.get("LISTEN_PID") == str(os.getpid()) and os.environ.get("LISTEN_FDS") == "1":
        sock = socket.socket(fileno=3)
    else:
        port = int(os.environ.get("AUI_PORT", "8090"))
        sock = socket.create_server(("::", port), family=socket.AF_INET6, dualstack_ipv6=True)
    srv = Server(sock)
    srv.timeout = 5
    while not srv.idle():
        srv.handle_request()
    return 0


if __name__ == "__main__":
    sys.exit(main())
