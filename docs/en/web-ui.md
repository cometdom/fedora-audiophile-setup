# Web UI (optional, v1: updates)

An optional browser page on your LAN that shows whether **DirettaRendererUPnP**, **slim2Diretta** and **this repository** have a newer release, and applies the update for you. Installed by module `15-web-ui` (asked at the end of the wizard, default **N**).

> **Status — read first.** The detection, authentication and HTTP layer are unit-tested (`python3 -I web-ui/tests/test_ui.py`). The **apply** path (rebuild + redeploy) replays the components' own non-interactive entry points (`./install.sh --build` + `systemd/install-systemd.sh` for DRUP, `./install.sh --update` for slim2Diretta) and has **not yet been validated on real hardware**. Try it on a non-critical moment first.

## What it does not do

- **No `dnf update`.** System packages can pull a stock non-RT kernel, move the default GRUB entry and undo tuning. Update Fedora yourself, deliberately.
- It never touches the DRUP / slim2Diretta source trees beyond a fast-forward `git pull` and their own build scripts. The UI lives only in this repository.

## Design

| Concern | Choice |
|---|---|
| Jitter | **Socket-activated** (`audiophile-ui.socket`, port **8090**) and the process **exits after 5 min idle**. Nothing is resident while music plays. |
| Exposure | Refuses any peer that is not loopback / private / link-local / ULA, **and** requires a token. |
| Auth | Random token in `/etc/audiophile-ui/token` (root, mode 0600). Sign in once; a `HttpOnly; SameSite=Strict` cookie follows. `Authorization: Bearer <token>` also works for scripts. State-changing requests need an `X-AUI: 1` header (no cross-site forms). |
| Playback guard | Updates are refused while an ALSA stream is `RUNNING`. This is best effort — Diretta traffic does not go through ALSA — so the UI also asks you to confirm, because applying an update **stops and restarts** the renderer service. |
| Build flavour | A rebuild replays the build options you chose at install (`DRUP_BUILD_ENV` / `S2D_BUILD_ENV` in `/etc/audiophile-ui/components.env`, default `LLVM=1`), so an update never silently changes Clang+LTO to a plain build. |
| Dependencies | Python 3 standard library only. |

## Install / use

```bash
sudo ./setup.sh --only web-ui
# then, from a LAN machine:
#   http://<host-ip>:8090/      token: sudo cat /etc/audiophile-ui/token
```

Unattended keys: `UA_WEBUI_INSTALL`, `UA_WEBUI_DRUP_BUILD_ENV`, `UA_WEBUI_S2D_BUILD_ENV` (see `extras/answers-example.env`).

The job log shown in the page is also in `/var/lib/audiophile-ui/job.log`.

## Roadmap (not implemented)

Setup screen driving `setup.sh --unattended` from the `UA_<KEY>` contract; optional Tune Server free-edition install.
