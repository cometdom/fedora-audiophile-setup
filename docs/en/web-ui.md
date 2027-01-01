# Web UI (optional)

(**Français :** [interface web](../fr/web-ui.md))

An optional browser page on your LAN with two screens:

- **Setup** — runs this wizard from the browser (no terminal needed after the first command).
- **Updates** — shows whether **DirettaRendererUPnP**, **slim2Diretta**, **Tune Server** and **this repository** have a newer release, and applies the update.

## Language

The page is available in **English and French**: the *EN | FR* switch at the top right is remembered by the browser; the first time, the page follows the browser's language (or the language chosen in the terminal wizard). The wizard's own questions shown in *Step by step* follow the page's language. In the terminal, the wizard asks "Language / Langue" at start-up (or `--lang en|fr`, `UA_LANG=fr`).

## Starting it

On a fresh install, run the usual command:

```bash
sudo ./setup.sh
```

Interactively it first asks **web browser or terminal?**. Pick the browser: the wizard prints an address (`http://<host-ip>:8090/`) — no password in this mode — then you continue from another device on your network. Shortcuts: `sudo ./setup.sh --web` (browser) and `sudo ./setup.sh --cli` (terminal, no question). The question is skipped with `--unattended`, `--only` or `--dry-run`, so the Tune OS / kickstart integrations are unaffected.

When the setup finishes, the page offers a **Keep this page available** switch. Turn it on and the page switches to persistent mode on the spot: it stays available after the reboot, protected by an access code that is shown once (and stored in `/etc/audiophile-ui/token`). Leave it off and the page closes by itself, as described below.

On an already-set-up host the **Updates** screen can also be installed by module `15-web-ui` (asked at the end of the wizard, default **N**).

## Diretta Host SDK

DirettaRendererUPnP and slim2Diretta are built against the **Diretta Host SDK**, which this repository cannot bundle (licence: not for redistribution). The Setup screen has a *Diretta Host SDK* card that downloads it for you from Diretta's own published list (`https://preview.diretta.link/checkdl.json`), so there is nothing to copy over SSH:

- It shows whether an SDK is already in your home folder, and which one Diretta currently offers.
- **You must tick the box accepting the Diretta Host SDK Terms** (the card links to them) before *Download* is enabled — the server also refuses the request without an explicit acceptance, and records it in the job log. It is never accepted on your behalf.
- Only the advertised shape of the list is trusted (`DirettaHostSDK_<n>_<n>_<n>.tar.zst` under the Diretta host); the archive is extracted as your unprivileged user, and refused if any member escapes a `DirettaHostSDK_*` top directory.
- This is Diretta's **preview** channel: it may be unstable, and commercial hardware needs a paid licence — read their terms.

**Updating the SDK.** When Diretta publishes a newer SDK than the newest one in your home folder, the card shows *Update available* and the button becomes *Update the SDK*. Old and new naming schemes (`DirettaHostSDK_160_3`, `DirettaHostSDK_0_160_4`) are compared by their real version numbers. The new SDK is unpacked next to the old ones (nothing is deleted). It only takes effect for DirettaRendererUPnP / slim2Diretta once rebuilt: press **Rebuild** on their line in the Updates tab. Rebuilds, and modules 10/11 of the wizard, now pass the newest SDK explicitly (`DIRETTA_SDK_PATH`), because a plain `sort -V` ranks `0_160_4` *below* `149` and would keep building against an old SDK.

If the list is unreachable (offline), the card says so; copy the SDK into your home folder yourself, as before (`tar --zstd -xf DirettaHostSDK_*.tar.zst`).

## Tune Server (free edition, with Diretta)

Module `14-install-tune-server` (asked in the wizard, default **N**; a form entry in the *Advanced form*) installs **Tune Server** by running Tune's own official installer, `install-tune-server.sh`, published with every release at `download.tune.audio`. The module only picks the version (the latest published, or `UA_TUNE_VERSION`), installs `minisign` so the release signature is actually verified, and passes your answers on. Premium options are unlocked inside Tune Server itself; nothing about licences lives here.

- **Diretta build** (default *yes*, x86_64, glibc ≥ 2.38 — every supported Fedora): Tune Server compiled with the Diretta output, so it can play to a Diretta target. It embeds its own SDK: the **Diretta Host SDK is not needed** for it (that SDK is only for DirettaRendererUPnP / slim2Diretta).
- Installed by Tune's installer: `/opt/tune`, data in `/var/lib/tune`, settings in `/etc/default/tune-server`, system user `tune`, `tune-server.service`, and (Diretta build) a separate drop-in granting only `CAP_NET_RAW`. The web interface is on port **8888**.
- **Prerequisite:** the module installs `samba-client` and `cifs-utils` if missing (Tune needs them to reach music on network shares).
- **Music on a NAS (SMB share):** Tune's service runs unprivileged (and its unit forbids privilege escalation), so it cannot mount network shares itself. The module asks *Is your music on a NAS / network share?* (default **N**). If yes: NAS name or IP, user (empty = guest), password (typed hidden — the web page switches the box to a password field and nothing is logged), then it **lists the NAS's shares as a numbered menu**, tests the login with plain-language errors (wrong password / NAS unreachable / SMB version — older servers are retried automatically on SMB 3.0, 2.1, 2.0), and mounts the share **read-only** on `/mnt/music`. The mount is permanent (`/etc/fstab`, mounted on first use, `nofail`: a switched-off NAS never blocks boot); the password goes into `/etc/tune-smb.cred` (root-only, 0600), never into `fstab` or the logs. Finally, add `/mnt/music` as a music folder in *Tune → Settings*. Re-running the module replaces the entry. Unattended keys: `UA_TUNE_SMB`, `UA_TUNE_SMB_HOST`, `UA_TUNE_SMB_USER`, `UA_TUNE_SMB_SHARE`, `UA_TUNE_SMB_MOUNT`; the password is read from the **environment** (`UA_TUNE_SMB_PASSWORD`), not from the answers file.
- A music folder under `/home` is closed to other accounts on Fedora; the module offers to give the `tune` account read access to that folder only (`setfacl`).
- **Diretta network (MTU):** when the Diretta NIC is configured, the Updates tab shows the one MTU shared by DirettaRendererUPnP, slim2Diretta and Tune Server and lets you change it (any value from 1400 to 16128; 1500, 9014 and 16128 are suggested). It re-runs wizard module `09-diretta-network` and applies at the next reboot (the line says so); the Diretta target must use the same value.
- **Updating the Diretta build:** the **Updates** tab lists *Tune Server* with the installed and the latest published version (the newest release that actually ships the Diretta build). **Update** re-runs this module with the same choices as the first install (build, port, music folder); the service restarts, and the button is refused while an audio stream is running. The installed version is read from the installed program itself (`/opt/tune/tune-server --version`), so it stays right after a manual update; the module also records it in `/var/lib/audiophile-setup/tune.env` as a fallback. From a terminal: `sudo ./setup.sh --only install-tune-server`. Do **not** use Tune's in-app updater for the Diretta build: it would install the build without Diretta.
- Trust: the installer is fetched over HTTPS from Tune's download host and run as root, exactly as Tune's own download page instructs; its SHA-256 is logged. The signed `SHA256SUMS` it then verifies covers the program archive.

## Reboot and shut down

Two buttons at the top of every screen (with a confirmation). They are refused while a setup run or an update is live, and warn first if an audio stream is running. After **Reboot** the page waits for the machine and reloads by itself — unless the setup was already finished, in which case the web page has closed itself, as designed.

## Setup screen

Two modes:

- **Step by step** (default): the wizard runs in a pseudo-terminal and **every question is relayed to the browser** with an answer box — including the questions asked by DRUP's and slim2Diretta's own `install.sh`, which have no `UA_` key. Quick buttons: Enter / y / n.
- **Advanced form**: the options of the unattended-answers contract (generated from `extras/answers-example.env`, so it never drifts from it). Only options you change are sent; everything else keeps the wizard's default. Runs as `setup.sh --unattended --answers …`. Network-interface pickers fall back to their defaults in this mode — use *Step by step* if you need to choose NICs.

A **Preview** checkbox runs `--dry-run`. The output is streamed live. The kernel step needs a **reboot**: the UI is a socket-activated service, so it comes back at the same address after boot and shows the run as *interrupted* — start it again, finished modules are skipped. A **Stop** button sends Ctrl-C to the wizard.

> **Status — read first.** Detection, authentication, the HTTP layer and the terminal relay (driven by a fake `setup.sh`) are unit-tested (`python3 -I web-ui/tests/test_ui.py`). Not yet validated on real hardware: the **setup run** end to end (browser ↔ wizard ↔ reboot ↔ browser) and the **apply** path (rebuild + redeploy) replays the components' own non-interactive entry points (`./install.sh --build` + `systemd/install-systemd.sh` for DRUP, `./install.sh --update` for slim2Diretta) Try both at a non-critical moment first.

## What it does not do

- **No `dnf update`.** System packages can pull a stock non-RT kernel, move the default GRUB entry and undo tuning. Update Fedora yourself, deliberately.
- **Updates keep the service as they found it.** A DRUP / slim2Diretta service that is stopped and disabled (for instance because Tune drives the Diretta target instead) is updated but **not started or re-enabled**; tags that were moved upstream no longer make the `git pull` step fail (`git fetch --tags --force`).
- **Updating this repository** also refreshes the installed web interface (`/usr/local/lib/audiophile-ui/`), then restarts it a few seconds later: reload the page (Ctrl+F5). Interfaces installed **before v2.4.8** only did the `git pull`: run `sudo ./setup.sh --only web-ui` once to bring them up to date (answer the questions as at install time); after that the Updates tab keeps itself current.
- It never touches the DRUP / slim2Diretta source trees beyond a fast-forward `git pull` and their own build scripts. The UI lives only in this repository.

## Design

| Concern | Choice |
|---|---|
| Jitter | **Socket-activated** (`audiophile-ui.socket`, port **8090**) and the process **exits after 5 min idle**. Nothing is resident while music plays. |
| Exposure | Always refuses any peer that is not loopback / private / link-local / ULA (so a global IPv6 address reachable from the Internet is refused at application level, even with `firewalld` off), **and** any `Host` header that is a public DNS name (blocks DNS-rebinding). Neither check can be turned off. |
| Auth | Two modes, set when the UI is installed. **Setup mode** (`sudo ./setup.sh --web`): **no login** — type `<ip>:8090` like on GentooPlayer/AudioLinux — and the port **closes itself** when the setup has finished (at idle exit, at the next boot, or immediately with the *Switch it off now* button). **Persistent mode** (module `15-web-ui`, the Updates screen that stays on): a random token in `/etc/audiophile-ui/token` (root, 0600), `HttpOnly; SameSite=Strict` cookie, `Authorization: Bearer <token>` for scripts. State-changing requests need an `X-AUI: 1` header (no cross-site forms). |
| Playback guard | Updates are refused while an ALSA stream is `RUNNING`. This is best effort — Diretta traffic does not go through ALSA — so the UI also asks you to confirm, because applying an update **stops and restarts** the renderer service. |
| Build flavour | A rebuild replays the build options you chose at install (`DRUP_BUILD_ENV` / `S2D_BUILD_ENV` in `/etc/audiophile-ui/components.env`, default `LLVM=1`), so an update never silently changes Clang+LTO to a plain build. |
| Dependencies | Python 3 standard library only. |

## Install / use

```bash
sudo ./setup.sh --only web-ui      # Updates screen on an existing host
# then, from a LAN machine:
#   http://<host-ip>:8090/      token: sudo cat /etc/audiophile-ui/token   (persistent mode only)
```

Module 15 keys: `UA_WEBUI_INSTALL`, `UA_WEBUI_DRUP_BUILD_ENV`, `UA_WEBUI_S2D_BUILD_ENV` (see `extras/answers-example.env`).

The job log shown in the page is also in `/var/lib/audiophile-ui/job.log`.

## Roadmap (not implemented)

A non-interactive mode for DRUP / slim2Diretta installs (so the *Advanced form* needs no relayed questions).
