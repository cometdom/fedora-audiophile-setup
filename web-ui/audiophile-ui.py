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
import fcntl
import json
import os
import pwd
import pty
import re
import shlex
import signal
import socket
import struct
import subprocess
import sys
import termios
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


_LOCAL_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".localdomain", ".internal")


def host_ok(host_header: str) -> bool:
    """Accept the Host a browser sends when you type the machine's IP or its
    local name. A public DNS name (dns-rebinding attack pointing at a LAN IP)
    is refused."""
    h = (host_header or "").strip().lower()
    if not h:
        return False
    if h.startswith("["):                      # [ipv6]:port
        h = h[1:].split("]")[0]
    elif h.count(":") == 1:                    # name:port / v4:port
        h = h.split(":")[0]
    try:
        ipaddress.ip_address(h.split("%")[0])
    except ValueError:
        pass                                   # not an IP literal: judge the name
    else:
        return is_lan_peer(h)
    if "." not in h:
        return True                            # single-label hostname
    return h.endswith(_LOCAL_SUFFIXES)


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


_ANSI = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|[()][A-B0-2]|[=>78])")
_KEY = re.compile(r"^UA_[A-Z0-9_]+$")
_SECTION = re.compile(r"^#\s*---\s*([0-9]{2}-[a-z0-9-]+)\s*-+\s*$")
_ENTRY = re.compile(r"^#(UA_[A-Z0-9_]+)=([^#]*?)\s*(?:#\s*(.*))?$")


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text).replace("\r\n", "\n").replace("\r", "\n")


def parse_catalog(text: str) -> list[dict]:
    """Options of the unattended-answers contract, read from
    extras/answers-example.env (its documented single source of truth)."""
    out, module = [], ""
    for line in text.splitlines():
        m = _SECTION.match(line.strip())
        if m:
            module = m.group(1)
            continue
        m = _ENTRY.match(line.strip())
        if m:
            default = m.group(2).strip()
            out.append({
                "key": m.group(1), "module": module, "default": default,
                "desc": (m.group(3) or "").strip(),
                "type": "bool" if default in ("Y", "N") else "text",
            })
    return out


def render_answers(answers: dict) -> str:
    """UA_KEY=value lines, shell-quoted (setup.sh sources this file)."""
    lines = []
    for k, v in answers.items():
        if not isinstance(k, str) or not _KEY.match(k):
            raise ValueError(f"invalid key: {k!r}")
        if not isinstance(v, str) or "\n" in v or "\x00" in v or len(v) > 500:
            raise ValueError(f"invalid value for {k}")
        lines.append(f"{k}={shlex.quote(v)}")
    return "\n".join(lines) + ("\n" if lines else "")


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


class SetupRun:
    """Runs the wizard (setup.sh) in a pseudo-terminal so that EVERY question —
    ours and the ones asked by DRUP/slim2Diretta's own install.sh — can be
    relayed to the browser. State survives a reboot: a run that was live when
    the machine went down is reported as "interrupted"."""

    MAX_BUF = 2_000_000

    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.master = None
        self.buf = ""          # ANSI-stripped output, capped
        self.base = 0          # absolute offset of buf[0]
        self.last_output = 0.0
        self.dry_run = False
        self.pump_done = threading.Event()
        self.state_path = STATE_DIR / "setup.json"
        self.log_path = STATE_DIR / "setup.log"

    # -- persistence -------------------------------------------------------
    def _save(self, **kw):
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        st = self._load_raw()
        st.update(kw)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(st))
        tmp.replace(self.state_path)

    def _load_raw(self) -> dict:
        try:
            return json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return {}

    @property
    def running(self) -> bool:
        # active until the output pump has drained the pty and saved the final state
        return self.proc is not None and not self.pump_done.is_set()

    def status(self) -> dict:
        st = self._load_raw()
        if st.get("status") == "running" and not self.running:
            st["status"] = "interrupted"      # service restarted / machine rebooted
            self._save(status="interrupted")
        st["running"] = self.running
        st["autooff"] = (STATE_DIR / AUTOOFF_FLAG).exists() and setup_mode_open()
        st["end"] = self.base + len(self.buf)
        return st

    # -- run ----------------------------------------------------------------
    def start(self, cfg: dict, mode: str, answers: dict, dry_run: bool) -> None:
        selfdir, user = cfg.get("SELF_DIR", ""), cfg.get("USER_NAME", "")
        if not selfdir or not Path(selfdir, "setup.sh").is_file():
            raise ValueError("setup.sh not found (SELF_DIR in components.env)")
        try:
            pwd.getpwnam(user)
        except KeyError:
            raise ValueError("configured user does not exist") from None
        argv = ["bash", str(Path(selfdir) / "setup.sh"), "--cli"]
        if mode == "guided":
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            ans = STATE_DIR / "answers.env"
            fd = os.open(ans, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(render_answers(answers))
            argv += ["--unattended", "--answers", str(ans)]
        elif mode != "interactive":
            raise ValueError("unknown mode")
        if dry_run:
            argv.append("--dry-run")
        with self.lock:
            if self.running:
                raise RuntimeError("a setup run is already in progress")
            master, slave = pty.openpty()
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 160, 0, 0))
            env = {**os.environ, "SUDO_USER": user, "TERM": "xterm", "LANG": "C.UTF-8",
                   "GIT_TERMINAL_PROMPT": "0"}
            self.proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave,
                                         start_new_session=True, env=env, cwd=selfdir, close_fds=True)
            os.close(slave)
            self.pump_done = threading.Event()
            self.master, self.buf, self.base = master, "", 0
            self.last_output = time.time()
        self.dry_run = dry_run
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        (STATE_DIR / AUTOOFF_FLAG).unlink(missing_ok=True)
        self.log_path.write_text("")
        self._save(status="running", mode=mode, dry_run=dry_run, started=time.time(), rc=None)
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        dec = __import__("codecs").getincrementaldecoder("utf-8")("replace")
        proc, master, done = self.proc, self.master, self.pump_done
        with open(self.log_path, "a", buffering=1) as log:
            while True:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                text = strip_ansi(dec.decode(chunk))
                log.write(text)
                if "→ finalize" in text and not self.dry_run:
                    mark_autooff()
                with self.lock:
                    self.buf += text
                    if len(self.buf) > self.MAX_BUF:
                        cut = len(self.buf) - self.MAX_BUF
                        self.buf, self.base = self.buf[cut:], self.base + cut
                    self.last_output = time.time()
        rc = proc.wait()
        try:
            os.close(master)
        except OSError:
            pass
        if rc == 0 and not self.dry_run:
            mark_autooff()
        self._save(status="done" if rc == 0 else "failed", rc=rc, finished=time.time())
        done.set()

    # -- interaction ----------------------------------------------------------
    def read(self, offset: int) -> dict:
        with self.lock:
            start = max(offset, self.base)
            text = self.buf[start - self.base:]
            end = self.base + len(self.buf)
            waiting = (self.running and time.time() - self.last_output > 2.0
                       and bool(self.buf) and not self.buf.endswith("\n"))
        return {"text": text, "offset": end, "waiting": waiting}

    def send(self, text: str) -> None:
        if not self.running:
            raise RuntimeError("no setup run in progress")
        if len(text) > 1000 or any(ord(c) < 32 for c in text):
            raise ValueError("invalid input")
        try:
            os.write(self.master, (text + "\n").encode())
        except OSError:
            raise RuntimeError("the wizard has just finished") from None

    def interrupt(self) -> None:
        if self.running:
            try:
                os.killpg(self.proc.pid, signal.SIGINT)
            except ProcessLookupError:
                pass


SETUP = SetupRun()

AUTOOFF_FLAG = "autooff"       # in STATE_DIR; honoured at idle-exit and at next boot


def setup_mode_open() -> bool:
    return load_config().get("AUTH", "token") == "none"


def disable_socket() -> None:
    subprocess.run(["systemctl", "disable", "--now", "audiophile-ui.socket"],
                   stdin=subprocess.DEVNULL, check=False)


POWER_ACTIONS = {"reboot": "reboot", "poweroff": "poweroff"}


def run_power(action: str) -> None:
    """Replaced in tests. Delayed so the HTTP answer reaches the browser first."""
    time.sleep(1.5)
    subprocess.run(["systemctl", POWER_ACTIONS[action]], stdin=subprocess.DEVNULL, check=False)


def mark_autooff() -> None:
    if setup_mode_open():
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        (STATE_DIR / AUTOOFF_FLAG).write_text(str(time.time()))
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
body{font:15px/1.5 system-ui,sans-serif;max-width:52rem;margin:1.5rem auto;padding:0 1rem}
h1{font-size:1.3rem;margin:.2rem 0 .8rem}h2{font-size:1.05rem}
.card{border:1px solid var(--b);border-radius:8px;padding:.7rem 1rem;margin:.7rem 0}
.row{display:flex;justify-content:space-between;gap:1rem;align-items:center;flex-wrap:wrap}
.m{color:var(--m);font-size:.85rem}button{font:inherit;padding:.35rem .8rem;border-radius:6px;cursor:pointer}
pre{background:rgba(127,127,127,.12);padding:.6rem;border-radius:6px;max-height:26rem;overflow:auto;white-space:pre-wrap;word-break:break-word}
.ok{color:#1a7f37}.up{color:#b35900;font-weight:600}.bad{color:#cf222e}input[type=text],input[type=password]{font:inherit;padding:.35rem}
nav{display:flex;gap:.4rem;margin-bottom:.6rem}nav button[aria-pressed=true]{font-weight:700;border-width:2px}
details{margin:.4rem 0}summary{cursor:pointer;font-weight:600}.opt{display:flex;gap:.6rem;align-items:flex-start;padding:.25rem 0}
.opt label{flex:1}.opt code{font-size:.78rem;color:var(--m)}
.wait{background:#fff8c5;color:#4d3800;padding:.1rem .5rem;border-radius:6px}
</style></head><body><h1>Audiophile setup</h1>
<div id="login" hidden><p>Enter the access token shown in the terminal (or <code>sudo cat /etc/audiophile-ui/token</code> on the host).</p>
<input id="tok" type="password" autocomplete="current-password"> <button id="go">Sign in</button> <span id="err" class="m"></span></div>
<div id="app" hidden>
<nav><button id="t-setup" aria-pressed="true">Setup</button><button id="t-upd" aria-pressed="false">Updates</button>
<span style="flex:1"></span><button id="reboot" title="Restart this machine">⟳ Reboot</button><button id="poweroff" title="Shut this machine down">⏻ Shut down</button></nav>
<p id="pw" class="card" hidden></p>

<section id="setup">
 <div id="setup-start">
  <p>The setup installs a real-time kernel and tunes this machine for audio. Plan on <b>20–60 minutes</b> and at least one reboot — this page comes back by itself after the reboot.</p>
  <div class="card"><label><input type="radio" name="mode" value="interactive" checked> <b>Step by step</b> — the wizard's questions appear here, one at a time (recommended).</label><br>
  <label><input type="radio" name="mode" value="guided"> <b>Advanced form</b> — set the options below, then run without questions (unset options keep the wizard's default).</label><br>
  <label><input type="checkbox" id="dry"> Preview only (<code>--dry-run</code>): show what would be done, change nothing.</label></div>
  <div id="form" hidden></div>
  <p class="m">The network may drop for a few seconds while the setup runs; this page reconnects on its own.</p>
  <button id="start">Start setup</button> <span id="serr" class="bad"></span>
 </div>
 <div id="run" hidden>
  <p><b id="st">—</b> <span id="wait" class="wait" hidden>⏳ waiting for your answer</span></p>
  <p id="off" class="card" hidden>Setup is finished. This web page switches itself off a few minutes after you leave it (the port closes). <button id="offnow">Switch it off now</button></p>
  <pre id="term">—</pre>
  <div class="row"><div><input type="text" id="ans" size="34" placeholder="Your answer…" autocomplete="off">
   <button id="send">Send</button> <button id="enter">Enter</button> <button id="yes">y</button> <button id="no">n</button></div>
   <div><button id="stop">Stop</button> <button id="again" hidden>Back</button></div></div>
 </div>
</section>

<section id="upd" hidden><p id="play" class="m"></p><div id="list"></div>
<p class="m">System packages (<code>dnf update</code>) are intentionally not offered here: they can pull a non-RT kernel.</p>
<h2>Job log</h2><pre id="log">—</pre></section>
</div>
<script>
const H={'X-AUI':'1'},$=id=>document.getElementById(id);
async function api(p,o={}){const r=await fetch(p,{...o,headers:{...H,'Content-Type':'application/json',...(o.headers||{})}});
 if(r.status==401){$('login').hidden=false;$('app').hidden=true;throw new Error('auth')}return r}
const post=(p,b)=>api(p,{method:'POST',body:JSON.stringify(b||{})});
function el(t,c,x){const e=document.createElement(t);if(c)e.className=c;if(x!==undefined)e.textContent=x;return e}
function tab(n){$('setup').hidden=n!='setup';$('upd').hidden=n!='upd';
 $('t-setup').setAttribute('aria-pressed',n=='setup');$('t-upd').setAttribute('aria-pressed',n=='upd');if(n=='upd')refreshUpd()}
$('t-setup').onclick=()=>tab('setup');$('t-upd').onclick=()=>tab('upd');

/* ---------- Power ---------- */
async function power(action,force){
 const r=await post('/api/power',{action,force:!!force});const j=await r.json().catch(()=>({}));
 if(r.status==409&&j.playing){if(confirm('Audio is playing. '+(action=='reboot'?'Reboot':'Shut down')+' anyway?'))return power(action,true);return}
 if(!r.ok){alert(j.error||'refused');return}
 const pw=$('pw');pw.hidden=false;$('reboot').disabled=$('poweroff').disabled=true;clearTimeout(pollT);
 if(action=='poweroff'){pw.textContent='The machine is shutting down. You can close this tab. Switch it back on with its power button.';return}
 pw.textContent='Rebooting… this page reconnects by itself. (If the setup was already finished, the web page stays switched off after the reboot — that is expected.)';
 let down=false;const t=setInterval(async()=>{try{const x=await fetch('/',{cache:'no-store'});if(x.ok&&down){clearInterval(t);location.reload()}}catch(e){down=true}},3000)}
$('reboot').onclick=()=>{if(confirm('Reboot the machine now?'))power('reboot')};
$('poweroff').onclick=()=>{if(confirm('Shut the machine down now? You will need to press its power button to start it again.'))power('poweroff')};

/* ---------- Setup ---------- */
let offset=0,catalog=[],pollT=null,viewing=false,lastStarted='';
const dismissed=()=>sessionStorage.getItem('aui_dismissed')===String(lastStarted);
async function loadCatalog(){const c=await(await api('/api/catalog')).json();catalog=c.options;const f=$('form');f.replaceChildren();
 const by={};for(const o of catalog)(by[o.module]=by[o.module]||[]).push(o);
 for(const m of Object.keys(by)){const d=el('details'),s=el('summary','',m);d.append(s);
  for(const o of by[m]){const r=el('div','opt'),lab=el('label'),inp=document.createElement('input');inp.dataset.key=o.key;inp.dataset.def=o.default;
   if(o.type=='bool'){inp.type='checkbox';inp.checked=o.default=='Y'}else{inp.type='text';inp.value=o.default;inp.size=18}
   lab.append(el('span','',o.desc||o.key),document.createElement('br'),el('code','',o.key));r.append(inp,lab);d.append(r)}
  f.append(d)}}
function collect(){const a={};for(const i of $('form').querySelectorAll('[data-key]')){
 const v=i.type=='checkbox'?(i.checked?'Y':'N'):i.value;if(v!==i.dataset.def)a[i.dataset.key]=v}return a}
document.querySelectorAll('input[name=mode]').forEach(r=>r.onchange=()=>{$('form').hidden=document.querySelector('input[name=mode]:checked').value!='guided'});
$('start').onclick=async()=>{$('serr').textContent='';const mode=document.querySelector('input[name=mode]:checked').value;
 if(!$('dry').checked&&!confirm('Start the real setup now? This changes the system and needs a reboot.'))return;
 const r=await post('/api/setup/start',{mode,dry_run:$('dry').checked,answers:mode=='guided'?collect():{}});
 if(!r.ok){$('serr').textContent=(await r.json()).error;return}offset=0;$('term').textContent='';sessionStorage.removeItem('aui_dismissed');showRun();poll()};
function showRun(){viewing=true;$('setup-start').hidden=true;$('run').hidden=false}
$('again').onclick=()=>{viewing=false;sessionStorage.setItem('aui_dismissed',String(lastStarted));$('run').hidden=true;$('setup-start').hidden=false};
const send=t=>post('/api/setup/input',{text:t}).then(()=>{$('ans').value='';poll()});
$('send').onclick=()=>send($('ans').value);$('enter').onclick=()=>send('');$('yes').onclick=()=>send('y');$('no').onclick=()=>send('n');
$('ans').onkeydown=e=>{if(e.key=='Enter')send($('ans').value)};
$('offnow').onclick=async()=>{if(!confirm('Switch the web interface off now? Re-enable later with: sudo ./setup.sh --web'))return;await post('/api/shutdown');document.body.textContent='Web interface switched off. You can close this tab.'};
$('stop').onclick=()=>{if(confirm('Interrupt the setup? You can start it again later; finished modules are skipped safely.'))post('/api/setup/interrupt')};
const LABEL={running:'Running…',done:'✓ Finished',failed:'✗ Failed — see the log above',interrupted:'Interrupted (reboot or restart) — you can start again; completed steps are skipped.'};
async function poll(){clearTimeout(pollT);let again=true;
 try{const L=await(await api('/api/setup/log?offset='+offset)).json();const t=$('term'),near=t.scrollTop+t.clientHeight>=t.scrollHeight-40;
  if(L.text){t.textContent+=L.text;if(near)t.scrollTop=t.scrollHeight}offset=L.offset;
  const s=await(await api('/api/setup/status')).json();
  lastStarted=s.started||'';
  if(s.status&&(viewing||s.running||!dismissed())){showRun();$('st').textContent=(s.dry_run?'[preview] ':'')+(LABEL[s.status]||s.status);$('st').className=s.status=='failed'?'bad':s.status=='done'?'ok':'';}
  $('wait').hidden=!L.waiting;$('off').hidden=!s.autooff;$('again').hidden=!!s.running;again=!!s.running;
  $('send').disabled=$('enter').disabled=$('yes').disabled=$('no').disabled=!s.running;$('stop').disabled=!s.running;
 }catch(e){if(e.message=='auth')return;$('st').textContent='Reconnecting… (the network may be restarting)'}
 pollT=setTimeout(poll,again?1000:4000)}
async function initSetup(){await loadCatalog();
 const s=await(await api('/api/setup/status')).json();
 lastStarted=s.started||'';
 if(s.status){const t=await(await api('/api/setup/log?offset=0')).json();$('term').textContent=t.text;offset=t.offset;if(s.running||!dismissed())showRun()}
 poll()}

/* ---------- Updates ---------- */
async function refreshUpd(){const s=await(await api('/api/status')).json();
 $('play').textContent=s.playing?'⚠ An audio stream is running — updates are refused.':'No audio stream detected.';
 const L=$('list');L.replaceChildren();
 for(const c of s.components){const d=el('div','card'),r=el('div','row'),l=el('div');
  l.append(el('strong','',c.label));
  l.append(el('div','m',c.present?`installed ${c.installed||'?'} · latest ${c.latest||'unknown (offline?)'}`:'not installed'));
  r.append(l);
  if(c.present){const b=el('button','',c.update_available?'Update':'Up to date');b.disabled=!c.update_available||s.job.running||s.playing;
   l.append(c.update_available?el('span','up','update available'):el('span','ok','✓'));
   b.onclick=async()=>{if(!confirm('Update '+c.label+'? The service is stopped and restarted.'))return;
    const r=await post('/api/update/'+c.name);if(!r.ok)alert((await r.json()).error);refreshUpd()};r.append(b)}
  d.append(r);L.append(d)}
 const j=await(await api('/api/job')).json();$('log').textContent=j.log||'—';
 if(s.job.running&&!$('upd').hidden)setTimeout(refreshUpd,2000)}

$('go').onclick=async()=>{const r=await fetch('/login',{method:'POST',headers:{...H,'Content-Type':'application/json'},body:JSON.stringify({token:$('tok').value})});
 if(r.ok)start();else $('err').textContent='Invalid token'};
async function start(){try{await api('/api/setup/status');$('login').hidden=true;$('app').hidden=false;initSetup()}catch(e){}}
start();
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
        if load_config().get("AUTH", "token") == "none":
            return True        # setup mode: LAN-only + Host check still enforced in _guard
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
        if not host_ok(self.headers.get("Host", "")):
            self._json(403, {"error": "unexpected Host header"})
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
                "job": {"running": JOB.running or SETUP.running, "component": JOB.component, "rc": JOB.rc}})
        if path == "/api/catalog":
            try:
                cat = parse_catalog((Path(os.environ.get("AUI_LIB_DIR", "/usr/local/lib/audiophile-ui")) / "answers-example.env").read_text())
            except OSError:
                cat = []
            return self._json(200, {"options": cat})
        if path == "/api/setup/status":
            return self._json(200, SETUP.status())
        if path == "/api/setup/log":
            q = self.path.partition("?")[2]
            off = 0
            for kv in q.split("&"):
                k, _, v = kv.partition("=")
                if k == "offset" and v.isdigit():
                    off = int(v)
            return self._json(200, SETUP.read(off))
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
        if path.startswith("/api/setup/") or path in ("/api/shutdown", "/api/power"):
            return self._setup_post(path)
        m = re.fullmatch(r"/api/update/(drup|s2d|self)", path)
        if not m:
            return self._json(404, {"error": "not found"})
        name = m.group(1)
        if SETUP.running:
            return self._json(409, {"error": "a setup run is in progress"})
        if alsa_running():
            return self._json(409, {"error": "an audio stream is running — refusing to update"})
        try:
            steps = plan_steps(name, load_config())
        except ValueError as e:
            return self._json(400, {"error": str(e)})
        if not JOB.start(name, steps):
            return self._json(409, {"error": "another update is already running"})
        self._json(202, {"started": name})

    def _body(self) -> dict:
        n = min(int(self.headers.get("Content-Length") or 0), 200_000)
        try:
            d = json.loads(self.rfile.read(n) or b"{}")
            return d if isinstance(d, dict) else {}
        except ValueError:
            return {}

    def _setup_post(self, path):
        body = self._body()
        try:
            if path == "/api/setup/start":
                if JOB.running:
                    return self._json(409, {"error": "an update is running"})
                answers = body.get("answers") or {}
                if not isinstance(answers, dict):
                    raise ValueError("answers must be an object")
                SETUP.start(load_config(), body.get("mode", "interactive"), answers, bool(body.get("dry_run")))
                return self._json(202, {"started": True})
            if path == "/api/setup/input":
                SETUP.send(str(body.get("text", "")))
                return self._json(200, {"ok": True})
            if path == "/api/power":
                action = body.get("action")
                if action not in POWER_ACTIONS:
                    raise ValueError("action must be reboot or poweroff")
                if SETUP.running or JOB.running:
                    return self._json(409, {"error": "a setup or update is running — wait for it to finish (or stop it) first"})
                if alsa_running() and not body.get("force"):
                    return self._json(409, {"error": "an audio stream is running", "playing": True})
                self._json(202, {"ok": True, "action": action})
                threading.Thread(target=run_power, args=(action,), daemon=True).start()
                return
            if path == "/api/shutdown":
                if not setup_mode_open():
                    return self._json(400, {"error": "only in setup mode"})
                self._json(200, {"ok": True})
                threading.Thread(target=lambda: (time.sleep(1), disable_socket()), daemon=True).start()
                return
            if path == "/api/setup/interrupt":
                SETUP.interrupt()
                return self._json(200, {"ok": True})
        except (ValueError, RuntimeError) as e:
            return self._json(400 if isinstance(e, ValueError) else 409, {"error": str(e)})
        self._json(404, {"error": "not found"})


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
        return not JOB.running and not SETUP.running and time.time() - self.last > IDLE_EXIT_SECONDS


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
    if setup_mode_open() and (STATE_DIR / AUTOOFF_FLAG).exists():
        disable_socket()          # setup finished and nobody is looking: close the port
    return 0


if __name__ == "__main__":
    sys.exit(main())
