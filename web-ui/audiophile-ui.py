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
import concurrent.futures
import fcntl
import shutil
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


TUNE_STATE = Path(os.environ.get("AUI_TUNE_STATE", "/var/lib/audiophile-setup/tune.env"))
TUNE_API = os.environ.get("AUI_TUNE_API", "https://mozaiklabs.fr/api/tune/releases?per_page=10")
TUNE_DIRETTA_DROPIN = Path("/etc/systemd/system/tune-server.service.d/diretta.conf")
TUNE_UNIT = Path("/etc/systemd/system/tune-server.service")
_TUNE_TAG = re.compile(r"^v?\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$")


def tune_key(v: str):
    """Sortable key for 1.2.3 / 1.2.3-rc21 / 1.2.3-rc17.1 (a final release beats its release candidates)."""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:-(.+))?", (v or "").strip())
    if not m:
        return None
    pre = m.group(4)
    nums = tuple(int(n) for n in re.findall(r"\d+", pre)) if pre else ()
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 1 if pre is None else 0, nums)


def pick_tune_release(releases, diretta: bool) -> str | None:
    """Newest published release (draft/pre-release excluded) that ships the wanted build."""
    best = None
    for r in releases if isinstance(releases, list) else []:
        if not isinstance(r, dict) or r.get("draft") or r.get("prerelease"):
            continue
        t = r.get("tag_name", "")
        if not isinstance(t, str) or not _TUNE_TAG.match(t):
            continue
        names = [a.get("name", "") for a in r.get("assets", []) if isinstance(a, dict)]
        if diretta and not any("diretta-linux-x64" in n and n.endswith(".tar.gz") for n in names):
            continue
        if best is None or tune_key(t) > tune_key(best):
            best = t
    return best.lstrip("v") if best else None


def tune_update_available(installed: str | None, latest: str | None) -> bool:
    a, b = tune_key(installed or ""), tune_key(latest or "")
    if b is None:
        return False
    return a is None or b > a      # unknown installed version: let the user reinstall the latest


def tune_state() -> dict:
    try:
        return parse_env_file(TUNE_STATE.read_text())
    except OSError:
        return {}


def tune_remote(diretta: bool) -> str | None:
    key = f"tune-{int(diretta)}"
    hit = _tag_cache.get(key)
    if hit and time.time() - hit[0] < TAG_CACHE_SECONDS:
        return hit[1]
    pick = None
    try:
        import urllib.request
        with urllib.request.urlopen(TUNE_API, timeout=8) as r:
            pick = pick_tune_release(json.loads(r.read(6_000_000)), diretta)
    except Exception:
        pick = None
    _tag_cache[key] = (time.time(), pick)
    return pick


TUNE_BIN = Path(os.environ.get("AUI_TUNE_BIN", "/opt/tune/tune-server"))
_TUNE_VER = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?")
_bin_cache: dict = {}


def tune_binary_version() -> str | None:
    """Version reported by the installed binary (`tune-server --version`), or None.
    Authoritative: it stays right after a manual update, which the wizard's state file cannot see.
    Cached per binary (mtime+size) so the status poll does not spawn it every time."""
    try:
        stt = TUNE_BIN.stat()
    except OSError:
        return None
    key = (stt.st_mtime_ns, stt.st_size)
    if _bin_cache.get("key") == key:
        return _bin_cache["ver"]
    ver = None
    if TUNE_BIN.is_file() and os.access(TUNE_BIN, os.X_OK):
        try:
            r = subprocess.run([str(TUNE_BIN), "--version"], capture_output=True, text=True, timeout=5,
                               stdin=subprocess.DEVNULL, cwd="/", env={"PATH": "/usr/bin:/bin"})
            m = _TUNE_VER.search((r.stdout or "") + " " + (r.stderr or "")) if r.returncode == 0 else None
            ver = m.group(0) if m else None
        except (OSError, subprocess.SubprocessError):
            ver = None
    _bin_cache.update(key=key, ver=ver)
    return ver


def tune_status() -> dict:
    st = tune_state()
    present = bool(st) or TUNE_UNIT.exists() or TUNE_BIN.exists()
    diretta = st.get("TUNE_DIRETTA") == "1" if st else TUNE_DIRETTA_DROPIN.exists()
    installed = tune_binary_version() or st.get("TUNE_VERSION") or None
    latest = tune_remote(diretta)
    return {"name": "tune", "label": "Tune Server" + (" (Diretta build)" if diretta else ""), "dir": None,
            "installed": installed, "latest": latest, "present": present,
            "update_available": present and bool(latest) and tune_update_available(installed, latest),
            "service": "tune-server.service", "service_active": service_active("tune-server.service")}


SDK_BASE = os.environ.get("AUI_SDK_BASE", "https://preview.diretta.link/")
SDK_TERMS_URL = "https://help.diretta.link/en/support/solutions/articles/73000661107-diretta-host-sdk"
_SDK_NAME = re.compile(r"^DirettaHostSDK_(\d+)_(\d+)_(\d+)$")
_SDK_FILE = re.compile(r"^DirettaHostSDK_[0-9_]+\.tar\.zst$")
_SDK_PATH = re.compile(r"^[A-Za-z0-9_-]+/DirettaHostSDK_[0-9_]+\.tar\.zst$")


def pick_sdk(entries, base: str = SDK_BASE):
    """Newest DirettaHostSDK entry of Diretta's published checkdl.json, or None.
    Only the advertised shape is accepted: anything else is ignored."""
    best = None
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict):
            continue
        name, url, fn = e.get("name", ""), e.get("url", ""), e.get("filename", "")
        m = _SDK_NAME.match(name) if isinstance(name, str) else None
        if not (m and isinstance(url, str) and _SDK_PATH.match(url) and isinstance(fn, str) and _SDK_FILE.match(fn)):
            continue
        ver = tuple(int(x) for x in m.groups())
        if best is None or ver > best[0]:
            best = (ver, {"name": name, "filename": fn, "url": base + url})
    return best[1] if best else None


def safe_sdk_members(names) -> bool:
    """Every archive member must live under a DirettaHostSDK_* top directory."""
    names = list(names)
    if not names:
        return False
    for n in names:
        parts = n.split("/")
        if n.startswith("/") or ".." in parts or not parts[0].startswith("DirettaHostSDK_"):
            return False
    return True


_SDK_DIR = re.compile(r"^DirettaHostSDK_(\d+(?:_\d+)*)$")


def sdk_key(name: str):
    """Comparable version of a DirettaHostSDK_* name. Mirrors diretta_sdk_key()
    in lib/common.sh: a leading 0 on a 3+-part name is dropped, so the newer
    scheme (0_160_4 -> 160.4) outranks the old ones (160_3 -> 160.3, 160 -> 160.0).
    `sort -V` gets this wrong, which is why neither is used here."""
    m = _SDK_DIR.match(name or "")
    if not m:
        return None
    n = [int(x) for x in m.group(1).split("_")]
    if len(n) >= 3 and n[0] == 0:
        n = n[1:]
    return tuple((n + [0, 0, 0])[:3])


def sdk_installed(home: str) -> list[str]:
    """Installed SDK directories, oldest first (by sdk_key)."""
    try:
        names = [p.name for p in Path(home).glob("DirettaHostSDK_*") if p.is_dir() and sdk_key(p.name)]
    except OSError:
        return []
    return sorted(names, key=sdk_key)


def sdk_update_available(installed: list[str], available: dict | None) -> bool:
    if not available:
        return False
    if not installed:
        return True
    return (sdk_key(available.get("name", "")) or (0, 0, 0)) > sdk_key(installed[-1])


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
                    if callable(argv):
                        rc = argv(log)
                    else:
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
        st["setup_mode"] = setup_mode_open()
        st["autooff"] = (STATE_DIR / AUTOOFF_FLAG).exists() and st["setup_mode"]
        st["end"] = self.base + len(self.buf)
        return st

    # -- run ----------------------------------------------------------------
    def start(self, cfg: dict, mode: str, answers: dict, dry_run: bool, lang: str = "") -> None:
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
            if lang in ("en", "fr"):
                env["UA_LANG"] = lang      # the wizard's own questions follow the page's language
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


def keep_persistent() -> str:
    """Setup mode -> persistent mode: from now on the UI needs the access token and
    no longer switches itself off. Returns the token (generated if missing)."""
    token = load_token()
    if not token:
        token = os.urandom(24).hex()
        CONF_DIR.mkdir(parents=True, exist_ok=True)
        fd = os.open(CONF_DIR / "token", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(token)
    conf = CONF_DIR / "components.env"
    try:
        lines = [l for l in conf.read_text().splitlines() if not l.startswith("AUTH=")]
    except OSError:
        lines = []
    lines.append("AUTH=token")
    tmp = conf.with_name("components.env.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, conf)
    (STATE_DIR / AUTOOFF_FLAG).unlink(missing_ok=True)
    return token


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
    out = run_out(["git", "ls-remote", "--tags", "--refs", repo], timeout=8)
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


def unit_known(unit: str | None) -> bool:
    if not unit:
        return False
    r = subprocess.run(["systemctl", "list-unit-files", "--no-legend", unit], capture_output=True, text=True)
    return r.returncode == 0 and bool(r.stdout.strip())


def unit_enabled(unit: str | None) -> bool:
    return bool(unit) and subprocess.run(["systemctl", "is-enabled", "--quiet", unit]).returncode == 0


def service_steps(unit: str, kind: str):
    """(stop, start/keep-state) steps for an update that restarts `unit`. The update must leave the
    service as it found it: a renderer the owner disabled on purpose (e.g. Tune drives the Diretta
    target instead) must not be started — two hosts on one target — nor re-enabled by the deployer."""
    known, was_active, was_enabled = unit_known(unit), service_active(unit), unit_enabled(unit)
    stop = ("stop service", ["systemctl", "stop", unit])
    if not known or was_active:
        return stop, ("start service", ["systemctl", "restart", unit]), None

    def leave_stopped(log):
        log.write(f"{unit} was not running before the update — left stopped.\n")
        return 0

    def keep_disabled(log):
        if was_enabled or not unit_known(unit):
            return 0
        r = subprocess.run(["systemctl", "disable", unit], stdout=log, stderr=subprocess.STDOUT)
        log.write(f"{unit} was disabled before the update — kept disabled.\n")
        return r.returncode

    return stop, ("start service", leave_stopped), ("keep service disabled", keep_disabled)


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


def _as_user(user: str, argv: list) -> list:
    return ["runuser", "-u", user, "--"] + argv if os.geteuid() == 0 else argv


def sdk_remote() -> dict | None:
    hit = _tag_cache.get("sdk-index")
    if hit and time.time() - hit[0] < TAG_CACHE_SECONDS:
        return hit[1]
    pick = None
    try:
        import urllib.request
        with urllib.request.urlopen(SDK_BASE + "checkdl.json", timeout=8) as r:
            pick = pick_sdk(json.loads(r.read(200_000)), SDK_BASE)
    except Exception:       # offline, bad JSON, TLS...: "unknown", never an error page
        pick = None
    _tag_cache["sdk-index"] = (time.time(), pick)
    return pick


def sdk_steps(cfg: dict, entry: dict, client: str):
    """[(desc, callable(log)->rc)] — download as root into the user's home,
    check the archive layout, extract as the unprivileged user."""
    user = cfg.get("USER_NAME", "")
    try:
        pw = pwd.getpwnam(user)
    except KeyError:
        raise ValueError("configured user does not exist") from None
    home, fn = pw.pw_dir, entry["filename"]
    target = Path(home) / fn

    def download(log):
        import urllib.request
        log.write(f"User accepted the Diretta Host SDK Terms via the web UI ({client}, {time.ctime()}).\n")
        log.write(f"Downloading {entry['url']}\n")
        tmp = target.with_suffix(".part")
        done = 0
        with urllib.request.urlopen(entry["url"], timeout=60) as r, open(tmp, "wb") as f:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                done += len(chunk)
                if done > 600 * 1024 * 1024:
                    log.write("Refusing: archive larger than 600 MB.\n")
                    return 1
                f.write(chunk)
        os.replace(tmp, target)
        os.chown(target, pw.pw_uid, pw.pw_gid)
        log.write(f"Saved {target} ({done} bytes)\n")
        return 0

    def extract(log):
        # `tar` shells out to the zstd program for .tar.zst; a minimal Fedora may not have it.
        if not shutil.which("zstd"):
            if os.geteuid() != 0:
                log.write("The 'zstd' program is missing (sudo dnf install zstd).\n")
                return 1
            log.write("Installing zstd (needed to unpack the SDK)…\n")
            r = subprocess.run(["dnf", "-y", "install", "zstd"], stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            if r.returncode != 0 or not shutil.which("zstd"):
                log.write("Could not install zstd.\n")
                return 1
        listing = subprocess.run(_as_user(user, ["tar", "-tf", str(target)]), capture_output=True, text=True)
        if listing.returncode != 0:
            log.write("Cannot read the archive: " + listing.stderr[-500:] + "\n")
            return 1
        if not safe_sdk_members(listing.stdout.splitlines()):
            log.write("Unexpected archive layout — refusing to extract.\n")
            return 1
        r = subprocess.run(_as_user(user, ["tar", "-xf", str(target), "-C", home]), stdout=log, stderr=subprocess.STDOUT)
        if r.returncode == 0:
            log.write("Extracted. Installed: " + ", ".join(sdk_installed(home)) + "\n")
        return r.returncode

    return [("download SDK", download), ("extract SDK", extract)]


def tune_steps(cfg: dict):
    """Update Tune Server by re-running wizard module 14 with the answers of the first install
    (same flavour, port, music folder), pinned to the newest release that has that flavour."""
    st = tune_state()
    if not st and not TUNE_UNIT.exists():
        raise ValueError("Tune Server is not installed")
    selfdir = cfg.get("SELF_DIR", "")
    if not selfdir or not Path(selfdir, "setup.sh").is_file():
        raise ValueError("setup.sh not found (SELF_DIR in components.env)")
    diretta = st.get("TUNE_DIRETTA") == "1" if st else TUNE_DIRETTA_DROPIN.exists()
    ans = {"UA_TUNE_INSTALL": "Y", "UA_TUNE_DIRETTA": "Y" if diretta else "N", "UA_TUNE_VERSION": ""}
    if re.fullmatch(r"\d{4,5}", st.get("TUNE_PORT", "")):
        ans["UA_TUNE_PORT"] = st["TUNE_PORT"]
    music = st.get("TUNE_MUSIC_DIR", "")
    if music and music.startswith("/") and ".." not in music and not re.search(r"\s", music) and Path(music).is_dir():
        ans["UA_TUNE_MUSIC_DIR"] = music
        ans["UA_TUNE_MUSIC_ACL"] = "Y"
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    f = STATE_DIR / "tune-answers.env"
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(render_answers(ans))
    return [("re-run module 14 (Tune's official installer)",
             ["bash", str(Path(selfdir) / "setup.sh"), "--cli", "--only", "install-tune-server",
              "--unattended", "--answers", str(f)])]


NET_LINK = Path(os.environ.get("AUI_LINK_FILE", "/etc/systemd/network/10-diretta.link"))
NET_LIVE = Path(os.environ.get("AUI_NET_LIVE", "/sys/class/net/eth-diretta/mtu"))
NET_MTU_MIN, NET_MTU_MAX = 1400, 16128             # any value in between is accepted by wizard module 09-diretta-network


def diretta_net_status() -> dict:
    """The ONE MTU shared by DRUP, slim2Diretta and Tune (udev .link written by the wizard)."""
    mtu = None
    try:
        m = re.search(r"^MTUBytes=(\d+)\s*$", NET_LINK.read_text(), re.M)
        mtu = int(m.group(1)) if m else None
    except OSError:
        pass
    try:
        live = int(NET_LIVE.read_text().strip())
    except (OSError, ValueError):
        live = None
    return {"configured": mtu is not None, "mtu": mtu, "live": live,
            "reboot_needed": mtu is not None and live != mtu}


def net_steps(cfg: dict, mtu):
    """Change the shared Diretta MTU by re-running wizard module 09 (it also keeps the NIC choice)."""
    if not isinstance(mtu, int) or isinstance(mtu, bool) or not NET_MTU_MIN <= mtu <= NET_MTU_MAX:
        raise ValueError("MTU must be a number from 1400 to 16128")
    if not diretta_net_status()["configured"]:
        raise ValueError("The Diretta network is not configured yet — run the setup first")
    selfdir = cfg.get("SELF_DIR", "")
    if not selfdir or not Path(selfdir, "setup.sh").is_file():
        raise ValueError("setup.sh not found (SELF_DIR in components.env)")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    f = STATE_DIR / "net-answers.env"
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(render_answers({"UA_DIRETTA_NET": "Y", "UA_DIRETTA_MTU": str(mtu), "UA_MTU_RECONFIGURE": "Y"}))
    return [("set the Diretta MTU (wizard module 09)",
             ["bash", str(Path(selfdir) / "setup.sh"), "--cli", "--only", "diretta-network",
              "--unattended", "--answers", str(f)])]


UI_INSTALL_DIR = Path(os.environ.get("AUI_LIB_DIR", "/usr/local/lib/audiophile-ui"))
UI_UNIT_DIR = Path(os.environ.get("AUI_UNIT_DIR", "/etc/systemd/system"))
SYSTEMCTL, SYSTEMD_RUN = "systemctl", "systemd-run"
UI_UNITS = ("audiophile-ui.socket", "audiophile-ui.service", "audiophile-ui-autooff.service")


def _install_file(src: Path, dst: Path, mode: int) -> bool:
    """Atomically copy src over dst (mode set); True if the content changed."""
    new = src.read_bytes()
    try:
        if dst.read_bytes() == new:
            return False
    except OSError:
        pass
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as fh:
        fh.write(new)
    os.chmod(tmp, mode)
    os.replace(tmp, dst)
    return True


def redeploy_ui(directory: str):
    """Step run after `git pull` of this repo: the web interface runs from an INSTALLED copy
    (/usr/local/lib/audiophile-ui), so a pull alone changes nothing the user sees. Copy the new
    files over it, then restart the service a few seconds later (this very process is serving
    the job); the socket brings it back with the new code on the next request."""
    def run(log):
        src = Path(directory) / "web-ui"
        ui = src / "audiophile-ui.py"
        if not ui.is_file():
            log.write("web-ui/audiophile-ui.py not found in the repository — nothing to redeploy.\n")
            return 1
        try:
            compile(ui.read_text(), str(ui), "exec")          # never install a file that does not even parse
        except (SyntaxError, ValueError) as e:
            log.write(f"The new web interface does not compile ({e}) — keeping the installed one.\n")
            return 1
        changed = _install_file(ui, UI_INSTALL_DIR / "audiophile-ui.py", 0o755)
        ex = Path(directory) / "extras" / "answers-example.env"
        if ex.is_file():
            changed = _install_file(ex, UI_INSTALL_DIR / "answers-example.env", 0o644) or changed
        units = False
        for u in UI_UNITS:
            if (src / u).is_file():
                units = _install_file(src / u, UI_UNIT_DIR / u, 0o644) or units
        if not (changed or units):
            log.write("The installed web interface is already up to date.\n")
            return 0
        if units:
            subprocess.run([SYSTEMCTL, "daemon-reload"], stdout=log, stderr=subprocess.STDOUT)
        log.write("Web interface updated. It restarts in a few seconds — then reload this page (Ctrl+F5).\n")
        r = subprocess.run([SYSTEMD_RUN, "--quiet", "--on-active=4", "--unit=audiophile-ui-restart",
                            SYSTEMCTL, "stop", "audiophile-ui.service"], stdout=log, stderr=subprocess.STDOUT)
        if r.returncode != 0:
            log.write("Could not schedule the restart: run  sudo systemctl stop audiophile-ui.service  and reload the page.\n")
        return 0

    return run


def plan_steps(name: str, cfg: dict):
    """Return [(description, argv)] for the update of `name`, or raise ValueError."""
    if name == "tune":
        return tune_steps(cfg)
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
    pull_cmd = f"cd {q(directory)} && git fetch --tags --prune --force && git pull --ff-only"
    prefix = f"{env} " if env else ""
    if name in ("drup", "s2d"):
        sdk = sdk_installed(pwd.getpwnam(user).pw_dir)
        if sdk:     # upstream picks its SDK with `sort -V`, which mis-ranks the 0_* naming
            prefix = f"DIRETTA_SDK_PATH={q(str(Path(pwd.getpwnam(user).pw_dir) / sdk[-1]))} " + prefix
    steps = [("git pull", as_user(pull_cmd))]
    if name == "self":
        steps.append(("redeploy the installed web interface", redeploy_ui(directory)))
    if name == "drup":
        stop, start, keep = service_steps(c["service"], name)
        steps += [stop,
                  ("build", as_user(f"cd {q(directory)} && {prefix}./install.sh --build")),
                  ("deploy", ["bash", str(Path(directory) / "systemd" / "install-systemd.sh")])]
        steps += [keep] if keep else []
        steps.append(start)
    elif name == "s2d":
        stop, start, keep = service_steps(c["service"], name)
        steps += [stop, ("update", as_user(f"cd {q(directory)} && {prefix}./install.sh --update"))]
        steps += [keep] if keep else []
        steps.append(start)
    return steps


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

PAGE = r"""<!doctype html><html lang="en" data-default-lang=""><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark light">
<title>Audiophile Setup</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='8' fill='%23151720'/%3E%3Cpath d='M5 16h3l2-7 4 14 4-18 3 11h6' fill='none' stroke='%23f0a93a' stroke-width='2.4' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E">
<style>
:root{
 --bg:#0d0e11;--bg2:#13151a;--surface:#171a20;--raised:#1e222a;--line:#2a2f39;--line2:#383e4a;
 --text:#ebe8e2;--muted:#8d93a0;--accent:#f0a93a;--accent-ink:#1a1204;--accent-soft:rgba(240,169,58,.13);
 --ok:#5cc08b;--ok-soft:rgba(92,192,139,.14);--bad:#ee6b73;--bad-soft:rgba(238,107,115,.14);--info:#7aa8f0;
 --warn:#f0a93a;--shadow:0 1px 0 rgba(255,255,255,.03) inset,0 10px 30px -12px rgba(0,0,0,.6);
 --sans:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
 --mono:ui-monospace,"SF Mono","JetBrains Mono",Menlo,Consolas,"Liberation Mono",monospace;
 --r:14px;color-scheme:dark}
@media (prefers-color-scheme:light){:root{
 --bg:#f4f1ea;--bg2:#ece8de;--surface:#fffdf9;--raised:#f6f2e9;--line:#e0dacb;--line2:#cfc7b3;
 --text:#23201a;--muted:#6f6a5d;--accent:#b8680a;--accent-ink:#fff;--accent-soft:rgba(184,104,10,.1);
 --ok:#1f7a4d;--ok-soft:rgba(31,122,77,.1);--bad:#b4232f;--bad-soft:rgba(180,35,47,.09);--info:#2a62b8;--warn:#b8680a;
 --shadow:0 1px 2px rgba(60,40,0,.06),0 8px 24px -14px rgba(60,40,0,.25);color-scheme:light}}
*{box-sizing:border-box}
html{background:var(--bg)}
body{margin:0;font:15px/1.55 var(--sans);color:var(--text);background:radial-gradient(1100px 420px at 50% -120px,var(--accent-soft),transparent 70%),var(--bg);min-height:100vh;-webkit-font-smoothing:antialiased}
.wrap{max-width:880px;margin:0 auto;padding:0 18px 56px}
/* header */
header{position:sticky;top:0;z-index:5;backdrop-filter:blur(14px);background:color-mix(in srgb,var(--bg) 80%,transparent);border-bottom:1px solid var(--line)}
.bar{max-width:880px;margin:0 auto;padding:12px 18px;display:flex;align-items:center;gap:14px}
.brand{display:flex;align-items:center;gap:10px;font-weight:650;letter-spacing:.01em}
.brand svg{width:30px;height:30px;flex:none}.brand small{display:block;font-weight:500;color:var(--muted);font-size:.74rem;letter-spacing:.06em;text-transform:uppercase}
.sp{flex:1}
.seg{display:inline-flex;background:var(--bg2);border:1px solid var(--line);border-radius:11px;padding:3px;gap:2px}
.seg button{border:0;background:transparent;color:var(--muted);padding:.38rem .95rem;border-radius:8px;font:inherit;font-weight:600;cursor:pointer}
.seg button[aria-pressed=true]{background:var(--raised);color:var(--text);box-shadow:0 1px 0 var(--line2) inset,0 1px 3px rgba(0,0,0,.25)}
.icons{display:flex;gap:6px}
/* controls */
button{font:inherit;cursor:pointer}
.btn{display:inline-flex;align-items:center;gap:.5rem;border:1px solid var(--line2);background:var(--raised);color:var(--text);padding:.5rem .95rem;border-radius:10px;font-weight:600;transition:transform .06s,border-color .15s,background .15s}
.btn:hover:not(:disabled){border-color:var(--muted)}.btn:active:not(:disabled){transform:translateY(1px)}
.btn:disabled{opacity:.45;cursor:not-allowed}
.btn.primary{background:var(--accent);border-color:var(--accent);color:var(--accent-ink);box-shadow:0 6px 20px -8px var(--accent)}
.btn.primary:hover:not(:disabled){filter:brightness(1.06);border-color:var(--accent)}
.btn.lg{padding:.8rem 1.5rem;font-size:1.02rem;border-radius:12px}
.btn.ghost{background:transparent}.btn.danger{color:var(--bad)}.btn.sm{padding:.3rem .65rem;font-size:.85rem;border-radius:8px}
.ibtn{width:38px;height:38px;padding:0;justify-content:center;border-radius:10px}
.ibtn svg{width:18px;height:18px}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
svg.i{width:1.1em;height:1.1em;flex:none;stroke:currentColor;fill:none;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
/* cards */
.card{background:var(--surface);border:1px solid var(--line);border-radius:var(--r);padding:18px 20px;margin:16px 0;box-shadow:var(--shadow)}
.hero{padding:26px 24px}
.hero h1{margin:0 0 6px;font-size:1.55rem;line-height:1.2;letter-spacing:-.01em}
.hero p{margin:.2rem 0;color:var(--muted)}
.facts{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0 4px}
.fact{display:inline-flex;gap:.45rem;align-items:center;background:var(--bg2);border:1px solid var(--line);border-radius:999px;padding:.28rem .8rem;font-size:.86rem;color:var(--muted)}
.fact svg{color:var(--accent)}
.modes{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin:18px 0}
@media (max-width:640px){.modes{grid-template-columns:1fr}.bar{flex-wrap:wrap}.brand small{display:none}}
.mode{position:relative;display:block;border:1.5px solid var(--line);border-radius:12px;padding:14px 16px 14px 46px;cursor:pointer;background:var(--bg2);transition:border-color .15s,background .15s}
.mode:hover{border-color:var(--line2)}
.mode input{position:absolute;opacity:0}
.mode::before{content:"";position:absolute;left:16px;top:17px;width:18px;height:18px;border-radius:50%;border:2px solid var(--line2);background:transparent}
.mode:has(input:checked){border-color:var(--accent);background:var(--accent-soft)}
.mode:has(input:checked)::before{border-color:var(--accent);background:radial-gradient(circle,var(--accent) 0 4px,transparent 5px)}
.mode:has(input:focus-visible){outline:2px solid var(--accent);outline-offset:2px}
.mode b{display:block}.mode span{color:var(--muted);font-size:.9rem}
.tag{display:inline-block;margin-left:.4rem;font-size:.7rem;font-weight:700;letter-spacing:.05em;text-transform:uppercase;color:var(--accent);background:var(--accent-soft);border-radius:999px;padding:.05rem .5rem;vertical-align:1px}
.row{display:flex;align-items:center;gap:14px;flex-wrap:wrap}
/* switch */
.sw{position:relative;display:inline-flex;align-items:center;gap:.7rem;cursor:pointer;user-select:none}
.sw input{position:absolute;opacity:0}
.sw i{width:40px;height:23px;border-radius:999px;background:var(--line2);position:relative;flex:none;transition:background .15s}
.sw i::after{content:"";position:absolute;left:3px;top:3px;width:17px;height:17px;border-radius:50%;background:#fff;transition:transform .15s;box-shadow:0 1px 3px rgba(0,0,0,.4)}
.sw input:checked+i{background:var(--accent)}.sw input:checked+i::after{transform:translateX(17px)}
.sw input:focus-visible+i{outline:2px solid var(--accent);outline-offset:2px}
/* form */
details.mod{border:1px solid var(--line);border-radius:12px;margin:8px 0;background:var(--bg2)}
details.mod summary{cursor:pointer;padding:.7rem 1rem;font-weight:650;display:flex;align-items:center;gap:.6rem;list-style:none}
details.mod summary::-webkit-details-marker{display:none}
details.mod summary::before{content:"";width:7px;height:7px;border-right:2px solid var(--muted);border-bottom:2px solid var(--muted);transform:rotate(-45deg);transition:transform .15s}
details.mod[open] summary::before{transform:rotate(45deg)}
details.mod summary small{color:var(--muted);font-weight:500;margin-left:auto;font-family:var(--mono);font-size:.74rem}
.opts{padding:2px 16px 12px;border-top:1px solid var(--line)}
.opt{display:flex;gap:14px;align-items:center;padding:.6rem 0;border-bottom:1px dashed var(--line)}.opt:last-child{border:0}
.opt .d{flex:1;min-width:0}.opt .d small{display:block;color:var(--muted);font-family:var(--mono);font-size:.72rem;word-break:break-all}
.opt input[type=text]{width:12rem;max-width:42vw}
input[type=text],input[type=password]{font:inherit;color:var(--text);background:var(--bg);border:1px solid var(--line2);border-radius:9px;padding:.5rem .7rem}
input[type=text]:focus{border-color:var(--accent);outline:none;box-shadow:0 0 0 3px var(--accent-soft)}
/* run */
.status{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.pill{display:inline-flex;align-items:center;gap:.4rem;padding:.2rem .7rem;border-radius:999px;font-size:.82rem;font-weight:650;border:1px solid transparent}
.pill.run{color:var(--accent);background:var(--accent-soft);border-color:color-mix(in srgb,var(--accent) 35%,transparent)}
.pill.ok{color:var(--ok);background:var(--ok-soft)}.pill.bad{color:var(--bad);background:var(--bad-soft)}.pill.idle{color:var(--muted);background:var(--bg2);border-color:var(--line)}
.dot{width:8px;height:8px;border-radius:50%;background:currentColor}.pill.run .dot{animation:pulse 1.4s infinite}
@keyframes pulse{50%{opacity:.25}}
.prog{height:7px;border-radius:999px;background:var(--bg2);border:1px solid var(--line);overflow:hidden;margin:12px 0 4px}
.prog>div{height:100%;width:0;background:linear-gradient(90deg,var(--accent),color-mix(in srgb,var(--accent) 60%,#fff));border-radius:999px;transition:width .5s}
.pcap{color:var(--muted);font-size:.86rem;display:flex;justify-content:space-between;gap:1rem}
.term{background:#0a0b0e;color:#d7d9de;border:1px solid var(--line);border-radius:12px;padding:12px 14px;font:12.5px/1.55 var(--mono);max-height:25rem;min-height:9rem;overflow:auto;white-space:pre-wrap;word-break:break-word;margin-top:14px}
@media (prefers-color-scheme:light){.term{background:#17181c;border-color:#17181c}}
.term .ln{display:block}.term .t{color:#6b7080}
.term .lv{display:inline-block;min-width:3.7em;font-weight:700}
.term .STEP .lv,.term .STEP .m{color:#f0a93a;font-weight:700}.term .INFO .lv{color:#7aa8f0}.term .WARN .lv,.term .WARN .m{color:#f6c25b}
.term .ERROR .lv,.term .ERROR .m{color:#ff7b83}.term .part{color:#fff;display:block}
.term .part::after{content:"▍";color:#f0a93a;animation:pulse 1s infinite;margin-left:1px}
.ask{border:1.5px solid var(--accent);background:var(--accent-soft);border-radius:12px;padding:14px 16px;margin-top:14px}
.ask .q{font-weight:650;margin-bottom:10px;white-space:pre-wrap;word-break:break-word}
.ask .row{gap:8px}.ask input[type=text]{flex:1;min-width:10rem}
.banner{display:flex;gap:14px;align-items:flex-start;border-radius:12px;padding:14px 16px;margin-top:14px;border:1px solid}
.banner.ok{background:var(--ok-soft);border-color:color-mix(in srgb,var(--ok) 35%,transparent)}
.banner.bad{background:var(--bad-soft);border-color:color-mix(in srgb,var(--bad) 35%,transparent)}
.banner svg{width:22px;height:22px;margin-top:2px;flex:none}.banner.ok svg{color:var(--ok)}.banner.bad svg{color:var(--bad)}
.banner h3{margin:0 0 2px;font-size:1rem}.banner p{margin:.1rem 0;color:var(--muted)}.banner .row{margin-top:10px;gap:8px}
/* updates */
.comp{display:flex;align-items:center;gap:16px;flex-wrap:wrap}
.comp h3{margin:0;font-size:1.02rem}.comp .meta{color:var(--muted);font-size:.86rem;font-family:var(--mono)}
.muted{color:var(--muted)}.small{font-size:.86rem}
.note{display:flex;gap:.6rem;color:var(--muted);font-size:.86rem;margin:14px 2px}
.note svg{color:var(--accent);margin-top:3px}
h2.sec{font-size:.78rem;letter-spacing:.09em;text-transform:uppercase;color:var(--muted);margin:26px 2px 8px}
/* overlay */
#pw{position:fixed;inset:0;z-index:20;background:color-mix(in srgb,var(--bg) 86%,transparent);backdrop-filter:blur(8px);display:flex;align-items:center;justify-content:center;padding:24px;text-align:center}
#pw[hidden]{display:none}
#pw .box{max-width:30rem}#pw h2{margin:14px 0 6px}#pw p{color:var(--muted)}
.spin{width:38px;height:38px;border-radius:50%;border:3px solid var(--line2);border-top-color:var(--accent);animation:sp 1s linear infinite;margin:0 auto}
@keyframes sp{to{transform:rotate(360deg)}}
#login{max-width:26rem;margin:12vh auto 0}
[hidden]{display:none!important}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
</style></head><body>
<svg width="0" height="0" style="position:absolute" aria-hidden="true"><defs>
<symbol id="i-reboot" viewBox="0 0 24 24"><path d="M21 12a9 9 0 1 1-3-6.7"/><path d="M21 4v5h-5"/></symbol>
<symbol id="i-power" viewBox="0 0 24 24"><path d="M12 3v9"/><path d="M6.4 6.6a8 8 0 1 0 11.2 0"/></symbol>
<symbol id="i-clock" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></symbol>
<symbol id="i-bolt" viewBox="0 0 24 24"><path d="M13 3 5 14h6l-1 7 8-11h-6z"/></symbol>
<symbol id="i-net" viewBox="0 0 24 24"><path d="M5 12a10 10 0 0 1 14 0"/><path d="M8.5 15.5a5 5 0 0 1 7 0"/><circle cx="12" cy="19" r="1"/></symbol>
<symbol id="i-check" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="m8 12.5 3 3 5-6"/></symbol>
<symbol id="i-alert" viewBox="0 0 24 24"><path d="M12 3 2 20h20z"/><path d="M12 10v4"/><path d="M12 17.5v.01"/></symbol>
<symbol id="i-info" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 11v5"/><path d="M12 8v.01"/></symbol>
<symbol id="i-copy" viewBox="0 0 24 24"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/></symbol>
<symbol id="i-play" viewBox="0 0 24 24"><path d="M7 4v16l13-8z"/></symbol>
</defs></svg>

<header><div class="bar">
 <div class="brand"><svg viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="9" fill="var(--raised)" stroke="var(--line2)"/><path d="M5 16h3l2-7 4 14 4-18 3 11h6" fill="none" stroke="var(--accent)" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>
  <div>Audiophile Setup<small>Fedora · Diretta</small></div></div>
 <div class="sp"></div>
 <div class="seg" role="tablist"><button id="t-setup" aria-pressed="true" data-t="tab.setup">Setup</button><button id="t-upd" aria-pressed="false" data-t="tab.upd">Updates</button></div>
 <div class="seg" role="group" aria-label="Language"><button id="l-en" aria-pressed="true">EN</button><button id="l-fr" aria-pressed="false">FR</button></div>
 <div class="icons">
  <button class="btn ibtn" id="reboot" title="Reboot this machine" aria-label="Reboot" data-tt="reboot.t"><svg class="i"><use href="#i-reboot"/></svg></button>
  <button class="btn ibtn danger" id="poweroff" title="Shut this machine down" aria-label="Shut down" data-tt="off.t"><svg class="i"><use href="#i-power"/></svg></button>
 </div>
</div></header>

<div class="wrap">
<div id="login" class="card" hidden><h2 style="margin-top:0" data-t="login.h">Sign in</h2>
 <p class="muted" data-t="login.p">Enter the access token (<code>sudo cat /etc/audiophile-ui/token</code> on the host).</p>
 <div class="row"><input id="tok" type="password" autocomplete="current-password" style="flex:1"><button class="btn primary" id="go" data-t="login.h">Sign in</button></div><p id="err" class="small" style="color:var(--bad)"></p></div>

<div id="app" hidden>
<section id="setup">
  <div class="card" id="sdkcard" style="margin-top:20px">
   <div class="row" style="justify-content:space-between">
    <div><b data-t="sdk.title">Diretta Host SDK</b><div class="muted small" data-t="sdk.sub">Needed to build DirettaRendererUPnP and slim2Diretta. Skip it if you will not use them.</div></div>
    <span id="sdk-pill" class="pill idle"><span class="dot"></span><span id="sdk-pilltxt">…</span></span></div>
   <div id="sdk-ask" hidden>
    <p class="small muted" id="sdk-info" style="margin:.7rem 0 .4rem"></p>
    <label class="sw" style="align-items:flex-start"><input type="checkbox" id="sdk-ok"><i style="margin-top:2px"></i>
     <span class="small"><span data-t="sdk.l1">I have read and accept the </span><a id="sdk-terms" href="#" target="_blank" rel="noopener noreferrer" style="color:var(--accent)"><span data-t="sdk.l2">Diretta Host SDK Terms</span></a><span data-t="sdk.l3">. The SDK is a preview, not for redistribution, and commercial hardware needs a paid licence.</span></span></label>
    <div class="row" style="margin-top:12px"><button class="btn" id="sdk-go" disabled>Download the SDK</button></div>
   </div>
   <p id="sdk-offline" class="small muted" data-t="sdk.off" hidden style="margin:.7rem 0 0">Diretta's download list could not be reached. Check the network, or copy the SDK to your home folder yourself.</p>
   <div class="term" id="sdk-log" hidden style="min-height:3rem;max-height:9rem"></div>
   <p id="sdk-note" class="small" data-t="sdk.note" hidden style="margin:.7rem 0 0;color:var(--accent)">New SDK installed. DirettaRendererUPnP and slim2Diretta only use it once rebuilt: open <b>Updates</b> and press <b>Rebuild</b> on each.</p>
  </div>
 <div id="setup-start">
  <div class="card hero">
   <h1 data-t="hero.h">Set this machine up for audio</h1>
   <p data-t="hero.p">Installs a real-time kernel and tunes the system for the lowest jitter. You can follow everything from this page.</p>
   <div class="facts">
    <span class="fact"><svg class="i"><use href="#i-clock"/></svg><span data-t="f1">20–60 minutes</span></span>
    <span class="fact"><svg class="i"><use href="#i-reboot"/></svg><span data-t="f2">at least one reboot</span></span>
    <span class="fact"><svg class="i"><use href="#i-bolt"/></svg><span data-t="f3">this page comes back by itself</span></span>
   </div>
   <div class="modes" role="radiogroup" aria-label="Setup mode" data-ta="mode.a">
    <label class="mode"><input type="radio" name="mode" value="interactive" checked><b><span data-t="m1.t">Step by step</span> <span class="tag" data-t="m1.tag">recommended</span></b><span data-t="m1.d">The wizard asks its questions here, one at a time. Nothing to prepare.</span></label>
    <label class="mode"><input type="radio" name="mode" value="guided"><b data-t="m2.t">Advanced form</b><span data-t="m2.d">Choose every option up front, then run without questions.</span></label>
   </div>
   <div id="form" hidden></div>
   <div class="row" style="justify-content:space-between;margin-top:8px">
    <label class="sw"><input type="checkbox" id="dry"><i></i><span><b data-t="dry.t">Preview only</b> <span class="muted small" data-t="dry.d">— show what would change, change nothing</span></span></label>
    <button class="btn primary lg" id="start"><svg class="i"><use href="#i-play"/></svg><span data-t="start">Start setup</span></button>
   </div>
   <p id="serr" class="small" style="color:var(--bad);margin:10px 0 0"></p>
   <p class="note"><svg class="i"><use href="#i-net"/></svg><span data-t="net.note">The network may drop for a few seconds while the setup runs; this page reconnects on its own.</span></p>
  </div>
 </div>

 <div id="run" hidden>
  <div class="card">
   <div class="status"><span id="pill" class="pill idle"><span class="dot"></span><span id="pilltxt">—</span></span>
    <span id="cur" class="muted small"></span><span class="sp"></span>
    <button class="btn sm danger" id="stop" data-t="stop">Stop</button><button class="btn sm" id="again3" data-t="back" hidden>Back to start</button></div>
   <div class="prog" id="progw" hidden><div id="prog"></div></div>
   <div class="pcap" id="pcap" hidden><span id="pc1"></span><span id="pc2"></span></div>
   <div class="term" id="term" tabindex="0" aria-live="polite"></div>
   <div class="ask" id="ask" hidden>
    <div class="q" id="askq"></div>
    <div class="row"><span id="yn" class="row" hidden><button class="btn primary" id="yes" data-t="yes">Yes</button><button class="btn" id="no" data-t="no">No</button></span>
     <input type="text" id="ans" placeholder="Type your answer…" data-tp="ans.ph" autocomplete="off" aria-label="Your answer" data-ta="ans.a">
     <button class="btn" id="send" data-t="send">Send</button><button class="btn ghost" id="enter" title="Accept the default (just press Enter)" data-tt="enter.t" data-t="enter">Enter</button></div>
   </div>
   <div class="banner ok" id="bok" hidden><svg class="i"><use href="#i-check"/></svg><div><h3 id="bokt" data-t="ok.h">Setup finished</h3><p id="bokp"></p>
     <div class="row"><button class="btn primary" id="b-reboot" data-t="rebootnow">Reboot now</button><button class="btn" id="offnow" data-t="offnow" hidden>Switch this web page off</button></div>
     <label class="sw" id="keeprow" hidden style="align-items:flex-start;margin-top:10px"><input type="checkbox" id="keep"><i style="margin-top:2px"></i><span><b data-t="keep.t">Keep this page available</b> <span class="muted small" data-t="keep.d">— after the reboot too, protected by an access code (handy for updates later)</span></span></label>
     <p id="keptbox" hidden><span data-t="kept1">Done. Your access code is </span><code id="keptcode"></code><span data-t="kept2"> — write it down. You will be asked for it next time; you can also read it on the PC with <code>sudo cat /etc/audiophile-ui/token</code>.</span></p></div></div>
   <div class="banner bad" id="bsdk" hidden><svg class="i"><use href="#i-info"/></svg><div><h3 data-t="nosdk.h">The Diretta Host SDK is missing</h3><p data-t="nosdk.p">Use the <b>Diretta Host SDK</b> card at the top of this page to download it, then start the setup again — finished steps are skipped.</p></div></div>
   <div class="banner bad" id="bbad" hidden><svg class="i"><use href="#i-alert"/></svg><div><h3 data-t="bad.h">The setup stopped with an error</h3><p data-t="bad.p">Nothing is lost: fix the cause below (or send the log to support), then start again — finished steps are skipped.</p>
     <div class="row"><button class="btn" id="copy"><svg class="i"><use href="#i-copy"/></svg><span data-t="copy">Copy the log</span></button></div></div></div>
  </div>
 </div>
</section>

<section id="upd" hidden>
 <h2 class="sec" data-t="upd.h1">Installed software</h2>
 <div id="play" class="pill idle" style="margin:4px 2px"></div>
 <div id="list"></div>
 <p class="note"><svg class="i"><use href="#i-info"/></svg><span data-t="upd.note">System packages (<code>dnf update</code>) are intentionally not offered here: they can pull a non-RT kernel.</span></p>
 <h2 class="sec" data-t="upd.h2">Update log</h2>
 <div class="term" id="log">—</div>
</section>
</div>
</div>
<div id="pw" hidden><div class="box"><div class="spin" id="spin"></div><h2 id="pwt"></h2><p id="pwp"></p></div></div>

<script>
const FR={
 'tab.setup':'Installation','tab.upd':'Mises à jour','reboot.t':'Redémarrer cette machine','off.t':'Éteindre cette machine',
 'login.h':'Connexion','login.p':'Saisissez le code d’accès (<code>sudo cat /etc/audiophile-ui/token</code> sur la machine).',
 'sdk.title':'SDK Diretta Host','sdk.sub':'Nécessaire pour compiler DirettaRendererUPnP et slim2Diretta. Ignorez-le si vous ne les utilisez pas.',
 'sdk.l1':'J’ai lu et j’accepte les ','sdk.l2':'conditions du SDK Diretta Host','sdk.l3':'. Le SDK est une préversion, non redistribuable, et le matériel commercial exige une licence payante.',
 'sdk.off':'La liste de téléchargement de Diretta est injoignable. Vérifiez le réseau, ou copiez vous-même le SDK dans votre dossier personnel.',
 'sdk.note':'Nouveau SDK installé. DirettaRendererUPnP et slim2Diretta ne l’utilisent qu’après recompilation : ouvrez <b>Mises à jour</b> et appuyez sur <b>Recompiler</b> pour chacun.',
 'hero.h':'Préparer cette machine pour l’audio','hero.p':'Installe un noyau temps réel et règle le système pour une gigue minimale. Vous pouvez tout suivre depuis cette page.',
 'f1':'20 à 60 minutes','f2':'au moins un redémarrage','f3':'cette page revient toute seule',
 'mode.a':'Mode d’installation','m1.t':'Pas à pas','m1.tag':'recommandé','m1.d':'L’assistant pose ses questions ici, une à la fois. Rien à préparer.',
 'm2.t':'Formulaire avancé','m2.d':'Choisissez toutes les options d’avance, puis lancez sans questions.',
 'dry.t':'Simulation seulement','dry.d':'— montre ce qui changerait, ne change rien','start':'Lancer l’installation',
 'net.note':'Le réseau peut se couper quelques secondes pendant l’installation ; cette page se reconnecte toute seule.',
 'stop':'Arrêter','back':'Retour au début','yes':'Oui','no':'Non','ans.ph':'Tapez votre réponse…','ans.a':'Votre réponse','send':'Envoyer','enter':'Entrée','enter.t':'Accepter la valeur par défaut (simplement Entrée)',
 'ok.h':'Installation terminée','rebootnow':'Redémarrer maintenant','offnow':'Désactiver cette page web',
 'keep.t':'Garder cette page disponible','keep.d':'— aussi après le redémarrage, protégée par un code d’accès (pratique pour les mises à jour)',
 'kept1':'C’est fait. Votre code d’accès est ','kept2':' — notez-le. Il vous sera demandé la prochaine fois ; vous pouvez aussi le lire sur le PC avec <code>sudo cat /etc/audiophile-ui/token</code>.',
 'nosdk.h':'Le SDK Diretta Host est absent','nosdk.p':'Utilisez la carte <b>SDK Diretta Host</b> en haut de cette page pour le télécharger, puis relancez l’installation — les étapes terminées sont ignorées.',
 'bad.h':'L’installation s’est arrêtée sur une erreur','bad.p':'Rien n’est perdu : corrigez la cause ci-dessous (ou envoyez le journal au support), puis relancez — les étapes terminées sont ignorées.',
 'copy':'Copier le journal','upd.h1':'Logiciels installés','upd.note':'Les paquets système (<code>dnf update</code>) ne sont volontairement pas proposés ici : ils peuvent installer un noyau non temps réel.','upd.h2':'Journal des mises à jour',
 /* JS-generated texts: keyed by their English text */
 'Real-time kernel':'Noyau temps réel','CPU isolation':'Isolation des cœurs','Network':'Réseau','Fewer disk writes':'Moins d’écritures disque','Services':'Services',
 'CPU power states':'États d’énergie du CPU','RAM mode':'Mode RAM','Web interface':'Interface web','Finish':'Fin',
 'Audio is playing. {0} anyway?':'Un flux audio est en cours. {0} quand même ?','Reboot':'Redémarrer','Shut down':'Éteindre','refused':'refusé',
 'Shutting down':'Extinction','You can close this tab. Switch the machine back on with its power button.':'Vous pouvez fermer cet onglet. Rallumez la machine avec son bouton d’alimentation.',
 'Rebooting…':'Redémarrage…','This page reconnects by itself. If the setup was already finished, the web page stays switched off after the reboot — that is expected (to reopen it later: sudo ./setup.sh --web).':'Cette page se reconnecte toute seule. Si l’installation était déjà terminée, la page web reste désactivée après le redémarrage — c’est normal (pour la rouvrir : sudo ./setup.sh --web).',
 'Reboot the machine now?':'Redémarrer la machine maintenant ?','Shut the machine down now? You will need to press its power button to start it again.':'Éteindre la machine maintenant ? Il faudra appuyer sur son bouton d’alimentation pour la rallumer.',
 'Start the real setup now? This changes the system and needs a reboot.':'Lancer la vraie installation maintenant ? Elle modifie le système et nécessite un redémarrage.',
 'Not installed':'Non installé','Update available':'Mise à jour disponible','Up to date · {0}':'À jour · {0}','Update the SDK':'Mettre à jour le SDK','Download the SDK':'Télécharger le SDK',
 'Installed: {0}. Newer: {1} — preview channel ({2}), may be unstable.':'Installé : {0}. Plus récent : {1} — canal préversion ({2}), peut être instable.',
 'Available: {0} — preview channel ({1}), may be unstable.':'Disponible : {0} — canal préversion ({1}), peut être instable.',
 'Not while the setup is running':'Pas pendant l’installation','Step {0} of {1}':'Étape {0} sur {1}',
 'Interrupt the setup? You can start it again later; finished steps are skipped safely.':'Interrompre l’installation ? Vous pourrez la relancer plus tard ; les étapes terminées sont ignorées sans risque.',
 'failed':'échec','Could not keep the page: {0}':'Impossible de garder la page : {0}',
 'Switch the web interface off now? Re-enable it later with: sudo ./setup.sh --web':'Désactiver l’interface web maintenant ? Pour la réactiver plus tard : sudo ./setup.sh --web',
 'Web interface switched off':'Interface web désactivée','You can close this tab.':'Vous pouvez fermer cet onglet.','Copied ✓':'Copié ✓',
 'Running':'En cours','Finished':'Terminé','Failed':'Échec','Interrupted':'Interrompu','Preview · ':'Simulation · ',
 '(reboot or restart) — start again; finished steps are skipped':'(redémarrage) — relancez ; les étapes terminées sont ignorées',
 'This was a preview: nothing was changed.':'C’était une simulation : rien n’a été modifié.','Reboot to start on the real-time kernel.':'Redémarrez pour utiliser le noyau temps réel.','Reconnecting…':'Reconnexion…',
 'Checking for updates…':'Recherche de mises à jour…','Audio stream running — updates are refused':'Flux audio en cours — les mises à jour sont refusées','No audio stream — safe to update':'Aucun flux audio — mise à jour possible',
 'installed {0}  ·  latest {1}':'installé {0}  ·  dernière {1}','not installed':'non installé','unknown (offline?)':'inconnue (hors ligne ?)','Version unknown':'Version inconnue','Up to date':'À jour',
 'Update':'Mettre à jour','Update {0}? The service is restarted.':'Mettre à jour {0} ? Le service est redémarré.','Update {0}? The service is restarted (playback through Tune stops for a moment).':'Mettre à jour {0} ? Le service est redémarré (la lecture via Tune s’interrompt un instant).',
 'Rebuild':'Recompiler','Rebuild with {0}':'Recompiler avec {0}','Rebuild {0} with the Diretta SDK {1}? It takes several minutes; the service is stopped and restarted.':'Recompiler {0} avec le SDK Diretta {1} ? Cela prend plusieurs minutes ; le service est arrêté puis redémarré.',
 'Invalid token':'Code d’accès invalide','Tune Server':'Tune Server','Tune Server (Diretta build)':'Tune Server (version Diretta)','Not installed.':'Non installé.',
 'a setup run is in progress':'une installation est en cours','another update is already running':'une autre mise à jour est déjà en cours','an audio stream is running — refusing to update':'un flux audio est en cours — mise à jour refusée',
 'You must accept the Diretta Host SDK Terms first.':'Vous devez d’abord accepter les conditions du SDK Diretta Host.','Could not read Diretta\'s download list (offline?).':'Impossible de lire la liste de téléchargement de Diretta (hors ligne ?).',
 'another job is already running':'une autre tâche est déjà en cours','only in setup mode':'uniquement en mode installation','LAN only':'réseau local uniquement',
 /* texts of the Advanced form (extras/answers-example.env) */
 '-nosmt tuner variant, disables SMT/HT (default N)':'variante -nosmt du tuner, désactive SMT/HT (défaut N)',
 '/var/log + /var/tmp on tmpfs (default Y)':'/var/log + /var/tmp en tmpfs (défaut Y)',
 '1=1500, 2=9014, 3=16128 (default 2)':'1=1500, 2=9014, 3=16128 (défaut 2)',
 'Absolute music folder, no spaces (default: none, set it in Tune later)':'Dossier de musique absolu, sans espaces (défaut : aucun, à régler plus tard dans Tune)',
 'Accept the proposed NIC roles (default Y)':'Accepter les rôles proposés pour les cartes réseau (défaut Y)',
 'Add a custom source:target pair not in the preset list (default N)':'Ajouter une paire source:cible personnalisée hors de la liste prédéfinie (défaut N)',
 'Apply the DRUP CPU tuning (default Y; N when DRUP_INSTALL=N and DRUP absent)':'Appliquer le réglage CPU de DRUP (défaut Y ; N si DRUP_INSTALL=N et DRUP absent)',
 'Build from source instead of prebuilt (default N)':'Compiler depuis les sources plutôt que le binaire précompilé (défaut N)',
 'Build options replayed on DRUP rebuilds (default LLVM=1; empty = plain)':'Options de compilation rejouées lors des recompilations de DRUP (défaut LLVM=1 ; vide = simple)',
 'Build with Clang + LTO (default Y)':'Compiler avec Clang + LTO (défaut Y)',
 'Cap percent 1-100 (default: suggested value)':'Pourcentage du plafond 1-100 (défaut : valeur suggérée)',
 'Cap the CPU max frequency, opt-in (default N)':'Plafonner la fréquence max du CPU, facultatif (défaut N)',
 'Confirm the plan (default Y)':'Confirmer le plan (défaut Y)',
 'Continue past warnings (default N)':'Continuer malgré les avertissements (défaut N)',
 'Cores list (default: keep/skip)':'Liste des cœurs (défaut : conserver/ignorer)',
 'Diretta device number (default 1)':'Numéro de l\'appareil Diretta (défaut 1)',
 'Diretta-enabled build, x86_64 + glibc 2.38+ (default Y)':'Version avec Diretta, x86_64 + glibc 2.38+ (défaut Y)',
 'Disable SELinux (default Y)':'Désactiver SELinux (défaut Y)',
 'Disable firewalld (default Y)':'Désactiver firewalld (défaut Y)',
 'Final confirmation (default N)':'Confirmation finale (défaut N)',
 'Give the \'tune\' account read access to a music folder under /home (default Y)':'Donner au compte \'tune\' un accès en lecture à un dossier de musique sous /home (défaut Y)',
 'Install DirettaRendererUPnP (default Y)':'Installer DirettaRendererUPnP (défaut Y)',
 'Install Tune Server, free edition, via Tune\'s official installer (default N)':'Installer Tune Server, édition gratuite, via l\'installateur officiel de Tune (défaut N)',
 'Install slim2Diretta (default Y)':'Installer slim2Diretta (défaut Y)',
 'Install slim2UPnP (default N)':'Installer slim2UPnP (défaut N)',
 'Install the PREEMPT_RT kernel (default Y)':'Installer le noyau PREEMPT_RT (défaut Y)',
 'Install the optional update web UI on :8090 (default N)':'Installer l\'interface web de mises à jour facultative sur :8090 (défaut N)',
 'K=keep NetworkManager, s=systemd-networkd, n=skip (default K)':'K=garder NetworkManager, s=systemd-networkd, n=ignorer (défaut K)',
 'Keep an existing cap (default Y)':'Conserver un plafond existant (défaut Y)',
 'Keep existing pins (default Y)':'Conserver les verrouillages existants (défaut Y)',
 'Keep existing poll-mode cores (default Y)':'Conserver les cœurs en poll-mode existants (défaut Y)',
 'LMS IP; empty = Slimproto auto-discovery':'IP du LMS ; vide = découverte automatique Slimproto',
 'Local mount folder under /mnt (default /mnt/music)':'Dossier de montage local sous /mnt (défaut /mnt/music)',
 'Mount a network (SMB/NAS) music share read-only for Tune (default N)':'Monter un partage musical réseau (SMB/NAS) en lecture seule pour Tune (défaut N)',
 'NAS name or IP address':'Nom ou adresse IP du NAS',
 'NAS user (empty = guest access)':'Utilisateur du NAS (vide = accès invité)',
 'NIC number in the roles menu (default: first)':'Numéro de la carte dans le menu des rôles (défaut : la première)',
 'Offer to remove an already-configured pair (default N)':'Proposer de supprimer une paire déjà configurée (défaut N)',
 'Only asked if CUSTOM=Y, e.g. /home/myapp-data':'Demandé seulement si CUSTOM=Y, par ex. /home/myapp-data',
 'Only asked if CUSTOM=Y, e.g. /var/lib/myapp':'Demandé seulement si CUSTOM=Y, par ex. /var/lib/myapp',
 'Override the default source (/home/lyrionmusicserver) — only needed if /home isn\'t a separate mount on this host; a plain env var, never prompted for':'Remplace la source par défaut (/home/lyrionmusicserver) — utile seulement si /home n\'est pas un montage séparé sur cet hôte ; simple variable d\'environnement, jamais demandée',
 'Override the default source (/home/tune-data) — same as above, e.g. for an appliance with no /home at all (Tune OS: no user accounts, single root partition — use a dedicated mount instead, e.g. /persist/tune-data)':'Remplace la source par défaut (/home/tune-data) — comme ci-dessus, par ex. pour un appareil sans /home (Tune OS : pas de comptes utilisateur, une seule partition racine — utilisez plutôt un montage dédié, par ex. /persist/tune-data)',
 'Persist Lyrion Music Server\'s /var/lib/lyrionmusicserver (default N)':'Rendre persistant /var/lib/lyrionmusicserver de Lyrion Music Server (défaut N)',
 'Persist Tune Server\'s data in RAM mode: /var/lib/tune, or /opt/tune on Tune OS (default N)':'Rendre persistantes les données de Tune Server en mode RAM : /var/lib/tune, ou /opt/tune sur Tune OS (défaut N)',
 'Pin per-core frequencies, advanced (default N)':'Verrouiller les fréquences par cœur, avancé (défaut N)',
 'Poll-mode on specific cores, advanced (default N)':'Poll-mode sur des cœurs précis, avancé (défaut N)',
 'Re-run its install.sh when present (default N)':'Relancer son install.sh s\'il est présent (défaut N)',
 'Re-run the DRUP tuner when already applied (default N)':'Relancer le tuner DRUP s\'il est déjà appliqué (défaut N)',
 'Reboot at the end (default N)':'Redémarrer à la fin (défaut N)',
 'Reboot immediately after disable (default Y)':'Redémarrer immédiatement après la désactivation (défaut Y)',
 'Configure the Diretta NIC name + the ONE MTU shared by DRUP, slim2Diretta and Tune (default Y)':'Configurer le nom de la carte Diretta + l’UNIQUE MTU commun à DRUP, slim2Diretta et Tune (défaut Y)',
 '1=1500, 2=9014, 3=16128, 4=other (see next line), or directly a value 1400-16128 (default 2)':'1=1500, 2=9014, 3=16128, 4=autre (voir la ligne suivante), ou directement une valeur de 1400 à 16128 (défaut 2)',
 'MTU 1400-16128, asked only when UA_DIRETTA_MTU=4':'MTU de 1400 à 16128, demandé seulement si UA_DIRETTA_MTU=4',
 'Diretta NIC number (default 1; no question with a single NIC)':'Numéro de la carte Diretta (défaut 1 ; aucune question avec une seule carte)',
 'Diretta network':'Réseau Diretta','MTU {0} — shared by DirettaRendererUPnP, slim2Diretta and Tune Server':'MTU {0} — commun à DirettaRendererUPnP, slim2Diretta et Tune Server',
 'standard':'standard','jumbo':'jumbo','maximum':'maximum','Applied at next reboot':'Appliqué au prochain redémarrage','Apply':'Appliquer',
 'Set the Diretta MTU to {0}? It applies at the next reboot, and the Diretta target must use the same value.':'Régler le MTU Diretta sur {0} ? Il s’applique au prochain redémarrage, et la cible Diretta doit utiliser la même valeur.',
 'MTU must be a number from 1400 to 16128':'Le MTU doit être un nombre de 1400 à 16128','The Diretta network is not configured yet — run the setup first':'Le réseau Diretta n’est pas encore configuré — lancez d’abord l’installation',
 'Reconfigure an already-set Diretta MTU (default N)':'Reconfigurer un MTU Diretta déjà réglé (défaut N)',
 'Same for slim2Diretta (default LLVM=1)':'Idem pour slim2Diretta (défaut LLVM=1)',
 'Share name (as listed by the NAS)':'Nom du partage (tel que listé par le NAS)',
 'Stable NIC names by MAC (default Y)':'Noms de cartes réseau stables par adresse MAC (défaut Y)',
 'Try the GCC16-built SDK variant, experimental (default N)':'Essayer la variante du SDK compilée avec GCC16, expérimental (défaut N)',
 'Web config UI on port 8080 (default Y)':'Interface web de configuration sur le port 8080 (défaut Y)',
 'Web port (default 8888)':'Port web (défaut 8888)',
 'X.Y.Z or X.Y.Z-rcN (default: latest published)':'X.Y.Z ou X.Y.Z-rcN (défaut : dernière publiée)',
 'core:freq_khz,... (default: keep/skip)':'cœur:freq_khz,... (défaut : conserver/ignorer)',
 'e=enable, d=disable, p=persistent paths, N=skip (default N)':'e=activer, d=désactiver, p=chemins persistants, N=ignorer (défaut N)',
 'o=overlayfs full root, V=systemd.volatile (default V)':'o=racine entière en overlayfs, V=systemd.volatile (défaut V)',
 'Tune Server is not installed':'Tune Server n\'est pas installé',
 'a setup run is already in progress':'une installation est déjà en cours',
 'action must be reboot or poweroff':'l\'action doit être reboot ou poweroff',
 'an audio stream is running':'un flux audio est en cours',
 'an update is running':'une mise à jour est en cours',
 'answers must be an object':'les réponses doivent former un objet',
 'clone is not owned by the configured build user':'le clone n\'appartient pas à l\'utilisateur de compilation configuré',
 'configured build user does not exist':'l\'utilisateur de compilation configuré n\'existe pas',
 'configured user does not exist':'l\'utilisateur configuré n\'existe pas',
 'invalid build options in components.env':'options de compilation invalides dans components.env',
 'invalid input':'saisie invalide',
 'invalid token':'code d\'accès invalide',
 'missing header':'en-tête manquant',
 'no setup run in progress':'aucune installation en cours',
 'not found':'introuvable',
 'setup.sh not found (SELF_DIR in components.env)':'setup.sh introuvable (SELF_DIR dans components.env)',
 'the wizard has just finished':'l\'assistant vient de se terminer',
 'unexpected Host header':'en-tête Host inattendu',
 'unknown mode':'mode inconnu',
 'a setup or update is running — wait for it to finish (or stop it) first':'une installation ou mise à jour est en cours — attendez la fin (ou arrêtez-la) d’abord','auth required':'authentification requise','Preview':'Simulation'
};
/* ---------- i18n: ids (data-t) and English texts are keys of FR; English is the fallback ---------- */
let LANG=localStorage.getItem('aui_lang')||document.documentElement.dataset.defaultLang||((navigator.language||'').toLowerCase().startsWith('fr')?'fr':'en');
const EN={};
function t(s,...a){let r=(LANG=='fr'&&FR[s])||s;a.forEach((v,i)=>{r=r.split('{'+i+'}').join(v)});return r}
function applyLang(){document.documentElement.lang=LANG;
 for(const e of document.querySelectorAll('[data-t]')){const k=e.dataset.t;if(!(k in EN))EN[k]=e.innerHTML;e.innerHTML=LANG=='fr'&&FR[k]?FR[k]:EN[k]}
 for(const [a,attr] of [['tt','title'],['ta','aria-label'],['tp','placeholder']])for(const e of document.querySelectorAll('[data-'+a+']')){
  const k=e.dataset[a],ek='@'+a+k;if(!(ek in EN))EN[ek]=e.getAttribute(attr);e.setAttribute(attr,LANG=='fr'&&FR[k]?FR[k]:EN[ek])}
 $('l-en').setAttribute('aria-pressed',LANG=='en');$('l-fr').setAttribute('aria-pressed',LANG=='fr')}
function setLang(l){LANG=l;localStorage.setItem('aui_lang',l);applyLang();if(typeof rerender=='function')rerender()}
const H={'X-AUI':'1'},$=id=>document.getElementById(id);
async function api(p,o={}){const r=await fetch(p,{...o,headers:{...H,'Content-Type':'application/json',...(o.headers||{})}});
 if(r.status==401){$('login').hidden=false;$('app').hidden=true;throw new Error('auth')}return r}
const post=(p,b)=>api(p,{method:'POST',body:JSON.stringify(b||{})});
function el(t,c,x){const e=document.createElement(t);if(c)e.className=c;if(x!==undefined)e.textContent=x;return e}
function svg(id){const s=document.createElementNS('http://www.w3.org/2000/svg','svg');s.setAttribute('class','i');
 const u=document.createElementNS('http://www.w3.org/2000/svg','use');u.setAttribute('href','#'+id);s.append(u);return s}
function tab(n){$('setup').hidden=n!='setup';$('upd').hidden=n!='upd';
 $('t-setup').setAttribute('aria-pressed',n=='setup');$('t-upd').setAttribute('aria-pressed',n=='upd');if(n=='upd')refreshUpd()}
$('t-setup').onclick=()=>tab('setup');$('t-upd').onclick=()=>tab('upd');

/* ---------- Power ---------- */
function overlay(title,text,spin){$('pw').hidden=false;$('pwt').textContent=title;$('pwp').textContent=text;$('spin').hidden=!spin}
async function power(action,force){
 const r=await post('/api/power',{action,force:!!force});const j=await r.json().catch(()=>({}));
 if(r.status==409&&j.playing){if(confirm(t('Audio is playing. {0} anyway?',t(action=='reboot'?'Reboot':'Shut down'))))return power(action,true);return}
 if(!r.ok){alert(t(j.error||'refused'));return}
 clearTimeout(pollT);
 if(action=='poweroff'){overlay(t('Shutting down'),t('You can close this tab. Switch the machine back on with its power button.'),false);return}
 overlay(t('Rebooting…'),t('This page reconnects by itself. If the setup was already finished, the web page stays switched off after the reboot — that is expected (to reopen it later: sudo ./setup.sh --web).'),true);
 let down=false;const iv=setInterval(async()=>{try{const x=await fetch('/',{cache:'no-store'});if(x.ok&&down){clearInterval(iv);location.reload()}}catch(e){down=true}},3000)}
$('reboot').onclick=()=>{if(confirm(t('Reboot the machine now?')))power('reboot')};
$('poweroff').onclick=()=>{if(confirm(t('Shut the machine down now? You will need to press its power button to start it again.')))power('poweroff')};
$('b-reboot').onclick=$('reboot').onclick;

/* ---------- Setup: form ---------- */
const NAMES={'01-kernel-rt':'Real-time kernel','02-system-tuning':'CPU isolation','03-network-stack':'Network','04-tmpfs-disk':'Fewer disk writes',
 '05-services-cleanup':'Services','09-diretta-network':'Diretta network','06-cpu-states':'CPU power states','10-install-drup':'DirettaRendererUPnP','11-install-slim2diretta':'slim2Diretta',
 '12-install-slim2upnp':'slim2UPnP','13-ram-mode':'RAM mode','14-install-tune-server':'Tune Server','15-web-ui':'Web interface','99-finalize':'Finish'};
let offset=0,catalog=[],pollT=null,viewing=false,lastStarted='',sdkBusy=false;
const dismissed=()=>sessionStorage.getItem('aui_dismissed')===String(lastStarted);
async function loadCatalog(){const c=await(await api('/api/catalog')).json();catalog=c.options;const f=$('form');f.replaceChildren();
 const by={};for(const o of catalog)(by[o.module]=by[o.module]||[]).push(o);
 for(const m of Object.keys(by).sort()){const d=el('details','mod'),s=el('summary','',t(NAMES[m]||m));s.append(el('small','',m));d.append(s);
  const box=el('div','opts');
  for(const o of by[m]){const r=el('div','opt'),dd=el('div','d'),inp=document.createElement('input');inp.dataset.key=o.key;inp.dataset.def=o.default;
   dd.append(document.createTextNode(o.desc?t(o.desc):o.key),el('small','',o.key));
   if(o.type=='bool'){inp.type='checkbox';inp.checked=o.default=='Y';const w=el('label','sw');w.append(inp,document.createElement('i'));r.append(dd,w)}
   else{inp.type='text';inp.value=o.default;r.append(dd,inp)}
   box.append(r)}
  d.append(box);f.append(d)}}
function collect(){const a={};for(const i of $('form').querySelectorAll('[data-key]')){
 const v=i.type=='checkbox'?(i.checked?'Y':'N'):i.value;if(v!==i.dataset.def)a[i.dataset.key]=v}return a}
document.querySelectorAll('input[name=mode]').forEach(r=>r.onchange=()=>{$('form').hidden=document.querySelector('input[name=mode]:checked').value!='guided'});
$('start').onclick=async()=>{$('serr').textContent='';const mode=document.querySelector('input[name=mode]:checked').value;
 if(!$('dry').checked&&!confirm(t('Start the real setup now? This changes the system and needs a reboot.')))return;
 const r=await post('/api/setup/start',{mode,dry_run:$('dry').checked,answers:mode=='guided'?collect():{},lang:LANG});
 if(!r.ok){$('serr').textContent=t((await r.json()).error);return}
 resetTerm();sessionStorage.removeItem('aui_dismissed');showRun();poll()};

/* ---------- Diretta SDK ---------- */
async function loadSdk(){let s;try{s=await(await api('/api/sdk')).json()}catch(e){return}
 const inst=s.installed||[],av=s.available,upd=!!s.update_available;
 $('sdk-pill').className='pill '+(!inst.length?'idle':upd?'run':'ok');
 $('sdk-pilltxt').textContent=!inst.length?t('Not installed'):upd?t('Update available'):t('Up to date · {0}',s.latest);
 $('sdk-terms').href=s.terms_url;$('sdk-ask').hidden=!av||(inst.length>0&&!upd);$('sdk-offline').hidden=!!av||inst.length>0;
 $('sdk-go').textContent=inst.length?t('Update the SDK'):t('Download the SDK');
 if(av)$('sdk-info').textContent=inst.length?t('Installed: {0}. Newer: {1} — preview channel ({2}), may be unstable.',s.latest,av.name,s.source):t('Available: {0} — preview channel ({1}), may be unstable.',av.name,s.source);
 syncSdk()}
function syncSdk(){$('sdk-go').disabled=!$('sdk-ok').checked||sdkBusy;$('sdk-go').title=sdkBusy?t('Not while the setup is running'):''}
$('sdk-ok').onchange=syncSdk;
$('sdk-go').onclick=async()=>{const r=await post('/api/sdk/download',{accept:$('sdk-ok').checked});if(!r.ok){alert(t((await r.json()).error));return}
 $('sdk-go').disabled=true;pollSdk()};
async function pollSdk(){const j=await(await api('/api/job')).json();$('sdk-log').hidden=false;$('sdk-log').textContent=(j.log||'').slice(-1500);
 if(j.running)setTimeout(pollSdk,1500);else{$('sdk-ok').checked=false;$('sdk-note').hidden=!/Extracted/.test(j.log||'');loadSdk()}}

/* ---------- Setup: run view ---------- */
let partial='',total=0,cur=0,curName='',nLines=0;
function resetTerm(){offset=0;partial='';total=0;cur=0;curName='';nLines=0;$('term').replaceChildren();progress()}
function addLine(l){const m=/^\[(\d\d:\d\d:\d\d)\]\s+(STEP|INFO|WARN|ERROR)\s?(.*)$/.exec(l);const d=el('span','ln');
 if(m){const msg=m[3].trim();d.className='ln '+m[2];d.append(el('span','t',m[1]+' '),el('span','lv',m[2]),el('span','m',' '+msg));
  let x=/(?:Running|Exécution de) (\d+) module/.exec(msg);if(x)total=+x[1];
  x=/^→\s*(\S+)/.exec(msg);if(x&&m[2]=='STEP'){cur++;curName=x[1]}}
 else d.textContent=l;
 $('term').append(d);if(++nLines>4000){$('term').firstChild.remove();nLines--}}
function feed(text){if(!text)return;const t=$('term');const near=t.scrollTop+t.clientHeight>=t.scrollHeight-40;
 const old=t.querySelector('.part');if(old)old.remove();
 const parts=(partial+text).split('\n');partial=parts.pop();for(const l of parts)addLine(l);
 if(partial){const p=el('span','part',partial);t.append(p)}
 progress();if(near)t.scrollTop=t.scrollHeight}
function progress(){const has=total>0&&cur>0;$('progw').hidden=$('pcap').hidden=!has;if(!has)return;
 $('prog').style.width=Math.min(100,Math.round(cur/total*100))+'%';$('pc1').textContent=t('Step {0} of {1}',Math.min(cur,total),total);$('pc2').textContent=t(NAMES[curName]||curName)||''}
function showRun(){viewing=true;$('setup-start').hidden=true;$('run').hidden=false}
function back(){viewing=false;sessionStorage.setItem('aui_dismissed',String(lastStarted));$('run').hidden=true;$('setup-start').hidden=false}
$('again3').onclick=back;
const send=t=>post('/api/setup/input',{text:t}).then(()=>{$('ans').value='';$('ans').type='text';poll()});
$('send').onclick=()=>send($('ans').value);$('enter').onclick=()=>send('');$('yes').onclick=()=>send('y');$('no').onclick=()=>send('n');
$('ans').onkeydown=e=>{if(e.key=='Enter')send($('ans').value)};
$('stop').onclick=()=>{if(confirm(t('Interrupt the setup? You can start it again later; finished steps are skipped safely.')))post('/api/setup/interrupt')};
let keptCode='';
$('keep').onchange=async()=>{const c=$('keep');if(!c.checked)return;c.disabled=true;
 try{const r=await post('/api/keep');const j=await r.json();if(!r.ok)throw new Error(t(j.error||'failed'));keptCode=j.token;$('keptcode').textContent=keptCode;$('keptbox').hidden=false;$('keeprow').hidden=true;$('offnow').hidden=true}
 catch(e){c.checked=false;c.disabled=false;alert(t('Could not keep the page: {0}',e.message))}};
$('offnow').onclick=async()=>{if(!confirm(t('Switch the web interface off now? Re-enable it later with: sudo ./setup.sh --web')))return;await post('/api/shutdown');overlay(t('Web interface switched off'),t('You can close this tab.'),false)};
$('copy').onclick=async()=>{const txt=$('term').innerText;try{await navigator.clipboard.writeText(txt)}catch(e){const a=document.createElement('textarea');a.value=txt;document.body.append(a);a.select();document.execCommand('copy');a.remove()}$('copy').lastChild.textContent=t('Copied ✓')};
const LABEL={running:['run','Running'],done:['ok','Finished'],failed:['bad','Failed'],interrupted:['idle','Interrupted']};
async function poll(){clearTimeout(pollT);let again=true;
 try{const L=await(await api('/api/setup/log?offset='+offset)).json();feed(L.text);offset=L.offset;
  const s=await(await api('/api/setup/status')).json();lastStarted=s.started||'';
  if(s.status&&(viewing||s.running||!dismissed())){showRun();const [c,lb]=LABEL[s.status]||['idle',s.status];
   $('pill').className='pill '+c;$('pilltxt').textContent=(s.dry_run?t('Preview · '):'')+t(lb);
   $('cur').textContent=s.status=='interrupted'?t('(reboot or restart) — start again; finished steps are skipped'):'';
   sdkBusy=!!s.running;syncSdk();const ended=!s.running;$('stop').hidden=ended;$('again3').hidden=!ended;
   const yn=/\[(Y\/n|y\/N|O\/n|o\/N)\]\s*$/.test(partial);
   const asking=s.running&&partial&&(L.waiting||yn);
   $('ask').hidden=!asking;if(asking){$('askq').textContent=partial.trim();$('yn').hidden=!yn;$('ans').type=/password|mot de passe/i.test(partial)?'password':'text'}
   const noSdk=ended&&s.status=='failed'&&/Diretta SDK not found|SDK Diretta introuvable/.test($('term').textContent);$('bsdk').hidden=!noSdk;$('bok').hidden=!(ended&&s.status=='done');$('bbad').hidden=!(ended&&s.status=='failed'&&!noSdk);
   if(ended&&s.status=='done'){$('bokp').textContent=s.dry_run?t('This was a preview: nothing was changed.'):t('Reboot to start on the real-time kernel.');
    $('b-reboot').hidden=!!s.dry_run;$('offnow').hidden=!s.autooff;$('keeprow').hidden=!(s.setup_mode&&!s.dry_run&&!keptCode);$('keptbox').hidden=!keptCode}
   again=s.running}
 }catch(e){if(e.message=='auth')return;$('pilltxt').textContent=t('Reconnecting…');$('pill').className='pill idle'}
 pollT=setTimeout(poll,again?1000:4000)}
async function initSetup(){await loadCatalog();loadSdk();
 const s=await(await api('/api/setup/status')).json();lastStarted=s.started||'';
 if(s.status){resetTerm();const t=await(await api('/api/setup/log?offset=0')).json();feed(t.text);offset=t.offset;if(s.running||!dismissed())showRun()}
 poll()}

/* ---------- Updates ---------- */
async function refreshUpd(){
 if(!$('list').childElementCount){const c=el('div','card comp');const sp=el('div','spin');sp.style.cssText='width:20px;height:20px;border-width:2px;margin:0';
  c.append(sp,el('span','muted',t('Checking for updates…')));$('list').append(c)}
 const s=await(await api('/api/status')).json();
 $('play').className='pill '+(s.playing?'bad':'ok');$('play').replaceChildren(el('span','dot'),document.createTextNode(s.playing?t('Audio stream running — updates are refused'):t('No audio stream — safe to update')));
 const L=$('list');L.replaceChildren();
 for(const c of s.components){const d=el('div','card comp'),l=el('div');l.style.flex='1';
  l.append(el('h3','',c.label));
  l.append(el('div','meta',c.present?t('installed {0}  ·  latest {1}',c.installed||'?',c.latest||t('unknown (offline?)')):t('not installed')));
  d.append(l);
  const unk=c.present&&!c.installed,st=!c.present?['idle',t('Not installed')]:unk?['idle',t('Version unknown')]:c.update_available?['run',t('Update available')]:['ok',t('Up to date')];
  const pill=el('span','pill '+st[0]);pill.append(el('span','dot'),document.createTextNode(st[1]));d.append(pill);
  if(c.present){const b=el('button','btn'+(c.update_available?' primary':''),t('Update'));b.disabled=!c.update_available||s.job.running||s.playing;
   b.onclick=async()=>{if(!confirm(t(c.name=='tune'?'Update {0}? The service is restarted (playback through Tune stops for a moment).':'Update {0}? The service is restarted.',c.label)))return;
    const r=await post('/api/update/'+c.name);if(!r.ok)alert(t((await r.json()).error));refreshUpd()};d.append(b);
   if((c.name=='drup'||c.name=='s2d')&&s.sdk_latest){const rb=el('button','btn',t('Rebuild'));rb.title=t('Rebuild with {0}',s.sdk_latest);rb.disabled=s.job.running||s.playing;
    rb.onclick=async()=>{if(!confirm(t('Rebuild {0} with the Diretta SDK {1}? It takes several minutes; the service is stopped and restarted.',c.label,s.sdk_latest)))return;
     const r=await post('/api/update/'+c.name);if(!r.ok)alert(t((await r.json()).error));refreshUpd()};d.append(rb)}}
  L.append(d)}
 const n=s.diretta_net;
 if(n&&n.configured){const d=el('div','card comp'),l=el('div');l.style.flex='1';l.append(el('h3','',t('Diretta network')));
  l.append(el('div','meta',t('MTU {0} — shared by DirettaRendererUPnP, slim2Diretta and Tune Server',n.mtu)));d.append(l);
  const sel=document.createElement('input');sel.type='number';sel.min=1400;sel.max=16128;sel.step=1;sel.value=n.mtu;sel.style.width='7rem';sel.setAttribute('list','mtus');
  const dl=document.createElement('datalist');dl.id='mtus';for(const v of [1500,9014,16128]){const o=document.createElement('option');o.value=v;o.label=v==1500?t('standard'):v==9014?t('jumbo'):t('maximum');dl.append(o)}
  d.append(sel,dl);
  if(n.reboot_needed){const p=el('span','pill run');p.append(el('span','dot'),document.createTextNode(t('Applied at next reboot')));d.append(p)}
  const b=el('button','btn',t('Apply'));b.disabled=s.job.running||s.playing;
  b.onclick=async()=>{const v=Number(sel.value);if(!Number.isInteger(v)||v<1400||v>16128){alert(t('MTU must be a number from 1400 to 16128'));return}
   if(v==n.mtu)return;if(!confirm(t('Set the Diretta MTU to {0}? It applies at the next reboot, and the Diretta target must use the same value.',sel.value)))return;
   const r=await post('/api/diretta-net',{mtu:v});if(!r.ok)alert(t((await r.json()).error));refreshUpd()};d.append(b);L.append(d)}
 const j=await(await api('/api/job')).json();$('log').textContent=j.log||'—';
 if(s.job.running&&!$('upd').hidden)setTimeout(refreshUpd,2000)}

$('go').onclick=async()=>{const r=await fetch('/login',{method:'POST',headers:{...H,'Content-Type':'application/json'},body:JSON.stringify({token:$('tok').value})});
 if(r.ok)start();else $('err').textContent=t('Invalid token')};
$('tok').onkeydown=e=>{if(e.key=='Enter')$('go').click()};
async function start(){try{await api('/api/setup/status');$('login').hidden=true;$('app').hidden=false;initSetup()}catch(e){}}
$('l-en').onclick=()=>setLang('en');$('l-fr').onclick=()=>setLang('fr');
function rerender(){loadSdk();if(!$('upd').hidden)refreshUpd();if($('err').textContent)$('err').textContent=t('Invalid token');poll();progress()}
applyLang();start();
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
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'")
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
            dl = load_config().get("UI_LANG", "")
            page = PAGE.replace('data-default-lang=""', f'data-default-lang="{dl}"', 1) if dl in ("en", "fr") else PAGE
            return self._send(200, page.encode(), "text/html; charset=utf-8")
        if not self._authed():
            return self._json(401, {"error": "auth required"})
        if path == "/api/status":
            cfg = load_config()
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(COMPONENTS) + 1) as ex:
                tune_f = ex.submit(tune_status)
                comps = list(ex.map(lambda n: component_status(n, cfg), COMPONENTS))
            comps.append(tune_f.result())
            try:
                _home = pwd.getpwnam(cfg.get("USER_NAME", "")).pw_dir
            except KeyError:
                _home = ""
            _sdk = sdk_installed(_home) if _home else []
            return self._json(200, {
                "components": comps, "playing": alsa_running(), "sdk_latest": _sdk[-1] if _sdk else None,
                "diretta_net": diretta_net_status(),
                "job": {"running": JOB.running or SETUP.running, "component": JOB.component, "rc": JOB.rc}})
        if path == "/api/catalog":
            try:
                cat = parse_catalog((Path(os.environ.get("AUI_LIB_DIR", "/usr/local/lib/audiophile-ui")) / "answers-example.env").read_text())
            except OSError:
                cat = []
            return self._json(200, {"options": cat})
        if path == "/api/sdk":
            cfg = load_config()
            try:
                home = pwd.getpwnam(cfg.get("USER_NAME", "")).pw_dir
            except KeyError:
                home = ""
            inst = sdk_installed(home) if home else []
            avail = sdk_remote()
            return self._json(200, {"installed": inst, "latest": inst[-1] if inst else None, "available": avail,
                                    "update_available": sdk_update_available(inst, avail),
                                    "terms_url": SDK_TERMS_URL, "source": SDK_BASE})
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
        if path == "/api/sdk/download":
            body = self._body()
            if body.get("accept") is not True:
                return self._json(400, {"error": "You must accept the Diretta Host SDK Terms first."})
            if SETUP.running:
                return self._json(409, {"error": "a setup run is in progress"})
            entry = sdk_remote()
            if not entry:
                return self._json(502, {"error": "Could not read Diretta's download list (offline?)."})
            try:
                steps = sdk_steps(load_config(), entry, self.client_address[0])
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            if not JOB.start("sdk", steps):
                return self._json(409, {"error": "another job is already running"})
            return self._json(202, {"started": entry["name"]})
        if path.startswith("/api/setup/") or path in ("/api/shutdown", "/api/power", "/api/keep"):
            return self._setup_post(path)
        if path == "/api/diretta-net":
            if SETUP.running:
                return self._json(409, {"error": "a setup run is in progress"})
            try:
                steps = net_steps(load_config(), self._body().get("mtu"))
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            if not JOB.start("net", steps):
                return self._json(409, {"error": "another update is already running"})
            return self._json(202, {"started": "net"})
        m = re.fullmatch(r"/api/update/(drup|s2d|self|tune)", path)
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
                SETUP.start(load_config(), body.get("mode", "interactive"), answers, bool(body.get("dry_run")),
                            str(body.get("lang", "")))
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
            if path == "/api/keep":
                if not setup_mode_open():
                    return self._json(400, {"error": "only in setup mode"})
                token = keep_persistent()
                cookie = f"{COOKIE}={session_value(token)}; HttpOnly; SameSite=Strict; Path=/; Max-Age=86400"
                return self._json(200, {"ok": True, "token": token}, extra=[("Set-Cookie", cookie)])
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
