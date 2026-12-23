#!/bin/bash
#
# 14-install-tune-server — install Tune Server (free edition) with the Diretta
# output, by running Tune's OWN official installer (install-tune-server.sh,
# attached to every release at download.tune.audio). This module only picks
# the version, makes sure the release signature can be verified, and passes
# the answers on — it does not re-implement the installation.
#
# What the official installer does (Fedora / any systemd distro): program in
# /opt/tune, data in /var/lib/tune, settings in /etc/default/tune-server,
# system user `tune`, tune-server.service, firewalld port if firewalld runs,
# previous version kept in /opt/tune.precedent. With --diretta (x86_64,
# glibc >= 2.38) it installs the Diretta build and grants the service the one
# network capability it needs (CAP_NET_RAW) in a separate drop-in. The Diretta
# build embeds its own SDK: the Diretta Host SDK is NOT needed for it (it is
# only needed to build DirettaRendererUPnP / slim2Diretta).
#
# Prerequisites added here: samba-client and cifs-utils (SMB access to network
# music shares), each installed only if missing.
#
# Network music (NAS): Tune's service runs under the unprivileged `tune`
# account (and the official unit sets NoNewPrivileges), so it cannot mount
# network shares itself. The module offers to do it ONCE, as root: it lists
# the NAS's shares, tests the login, then writes a read-only /etc/fstab entry
# (systemd automount, nofail — a switched-off NAS never blocks boot) and a
# 0600 credentials file. Tune is then pointed at the local mount point.
#
# Premium options are unlocked inside Tune Server itself; nothing about
# licences or payment lives in this repository.
#
# IMPORTANT — updates: with the Diretta build, update by running this module
# again, NOT from Tune's in-app updater (it would install the build without
# Diretta). Downstream images that ship their own drop-in with this same file
# name replace this module; the key names below are the shared contract.
#

set -euo pipefail

readonly _TS_BASE="${TUNE_DOWNLOAD_BASE:-https://download.tune.audio}"
readonly _TS_API="${TUNE_RELEASES_API:-https://mozaiklabs.fr/api/tune/releases?per_page=30}"

log_step "Tune Server (free edition)"

if ! ask_yes_no "Install Tune Server (free edition; premium options are unlocked inside Tune)?" N TUNE_INSTALL; then
    log_info "Skipping Tune Server install."
    return 0 2>/dev/null || exit 0
fi

# --- Pre-conditions ----------------------------------------------------------

_ts_diretta=0
if ask_yes_no "Install the Diretta-enabled build (lets Tune play to a Diretta target; x86_64 only)?" Y TUNE_DIRETTA; then
    _ts_diretta=1
fi

if [[ "$_ts_diretta" -eq 1 ]]; then
    if [[ "$(uname -m)" != "x86_64" ]]; then
        log_error "The Diretta build of Tune Server is x86_64 only (this host: $(uname -m))."
        exit 1
    fi
    _ts_glibc=$(getconf GNU_LIBC_VERSION 2>/dev/null | awk '{print $2}')
    if [[ -n "$_ts_glibc" && "$(printf '%s\n2.38\n' "$_ts_glibc" | sort -V | head -1)" != "2.38" ]]; then
        log_error "The Diretta build needs glibc 2.38 or newer (this host: ${_ts_glibc})."
        exit 1
    fi
fi

# --- Answers -----------------------------------------------------------------

_ts_version=$(resolve_input TUNE_VERSION "Tune Server version (empty = latest published):" "")
if [[ -n "$_ts_version" ]]; then
    _ts_version="${_ts_version#v}"
    if [[ ! "$_ts_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ ]]; then
        log_error "Invalid version '${_ts_version}' (expected X.Y.Z or X.Y.Z-rcN)."
        exit 1
    fi
fi

_ts_port=$(resolve_input TUNE_PORT "Web port (empty = 8888):" "")
if [[ -n "$_ts_port" && ! "$_ts_port" =~ ^[0-9]{4,5}$ ]]; then
    log_error "Invalid port '${_ts_port}'."
    exit 1
fi

_ts_music=$(resolve_input TUNE_MUSIC_DIR "Music folder, absolute path (optional — can be set later in Tune → Settings):" "")
if [[ -n "$_ts_music" ]]; then
    if [[ "$_ts_music" != /* || "$_ts_music" == *".."* || "$_ts_music" =~ [[:space:]] ]]; then
        log_error "Music folder must be an absolute path without spaces or '..' (got '${_ts_music}')."
        exit 1
    fi
    if [[ ! -d "$_ts_music" && "${DRY_RUN:-0}" -ne 1 ]]; then
        log_error "Music folder not found: ${_ts_music}"
        exit 1
    fi
fi

# --- Latest version (same source as the official installer) -------------------

# Newest published release; when the Diretta build is wanted, the newest one
# that actually ships the Diretta archive (older releases, and possibly a future
# one, do not — the official installer would refuse them).
_ts_latest() {
    curl -fsSL --retry 3 --max-time 20 "$_TS_API" 2>/dev/null | python3 -I -c '
import json, re, sys
want_diretta = sys.argv[1] == "1"
try:
    for r in json.load(sys.stdin):
        t = r.get("tag_name", "")
        if r.get("draft") or r.get("prerelease") or not re.fullmatch(r"v?\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?", t):
            continue
        names = [a.get("name", "") for a in r.get("assets", []) if isinstance(a, dict)]
        if want_diretta and not any("diretta-linux-x64" in n and n.endswith(".tar.gz") for n in names):
            continue
        print(t.lstrip("v")); break
except Exception:
    pass' "$_ts_diretta"
}

if [[ -z "$_ts_version" ]]; then
    _ts_version=$(_ts_latest || true)
    if [[ -z "$_ts_version" ]]; then
        log_error "Cannot determine the latest Tune Server version (${_TS_API}). Check the network or set UA_TUNE_VERSION."
        exit 1
    fi
fi
_ts_flavour=""
if [[ "$_ts_diretta" -eq 1 ]]; then _ts_flavour=" (Diretta build)"; fi

# Tune keeps its database, tags and settings in /var/lib/tune. If /var is in RAM
# (RAM mode, volatile or overlay) and that directory is not bind-mounted from
# disk, everything Tune stores there is lost at the next reboot and the service
# then fails with 200/CHDIR (seen on a tester's machine). A warning only.
_ts_varfs="${TUNE_VAR_FSTYPE:-$(findmnt -no FSTYPE -T /var/lib 2>/dev/null || true)}"
if [[ "$_ts_varfs" == "tmpfs" || "$_ts_varfs" == "overlay" ]] && ! mountpoint -q /var/lib/tune 2>/dev/null; then
    log_warn "RAM mode is active: /var is in memory, so Tune's data in /var/lib/tune (database, tags, settings) would be LOST at the next reboot."
    log_warn "Set it up first: sudo ./setup.sh --only ram-mode, choose P (persistent paths) and accept the Tune Server pair — or disable RAM mode (D) and reboot before installing Tune."
fi

# The Diretta NIC and its MTU are shared with DRUP / slim2Diretta: reuse what
# module 09-diretta-network (or module 10/11) already set, else set it now.
if [[ "$_ts_diretta" -eq 1 && "${DRY_RUN:-0}" -eq 0 ]]; then
    diretta_network_ensure || log_warn "Diretta network not configured — run: sudo ./setup.sh --only diretta-network"
fi
log_info "Tune Server version: ${_ts_version}${_ts_flavour}"

# if-blocks, not `[[ ]] && cmd`: this file is sourced under `set -e`, and a
# false test as the LAST command would make the whole module "fail".
_ts_args=(--version "$_ts_version")
if [[ "$_ts_diretta" -eq 1 ]]; then _ts_args+=(--diretta); fi
if [[ -n "$_ts_port" ]]; then _ts_args+=(--port "$_ts_port"); fi
if [[ -n "$_ts_music" ]]; then _ts_args+=(--music-dir "$_ts_music"); fi

if [[ "${DRY_RUN:-0}" -eq 1 ]]; then
    log_info "DRY-RUN: would download ${_TS_BASE}/${_ts_version}/install-tune-server.sh and run: bash install-tune-server.sh ${_ts_args[*]}"
    log_info "DRY-RUN: would also offer to mount a network (SMB) music share read-only under ${TUNE_MNT_ROOT:-/mnt}/ (UA_TUNE_SMB=Y)."
    return 0 2>/dev/null || exit 0
fi

# --- Prerequisites: samba-client + signature check must be possible ---------------------------
#
# Without minisign the official installer only verifies the SHA-256 (protects
# against a corrupt file, not against a compromised server).

run_cmd dnf -y install curl tar python3

# Samba client + CIFS mount helper: Tune Server needs them to reach music on
# network (SMB/CIFS) shares. Each is installed only if missing.
for _ts_pkg in samba-client cifs-utils; do
    if ! has_package "$_ts_pkg"; then
        run_cmd dnf -y install "$_ts_pkg"
    fi
done
if ! has_package minisign; then
    run_cmd dnf -y install minisign \
        || log_warn "minisign could not be installed: the release signature will NOT be verified (checksum only)."
fi

# --- Fetch and run the official installer --------------------------------------

_ts_tmp=$(mktemp -d)
chmod 0700 "$_ts_tmp"
trap 'rm -rf "$_ts_tmp"' EXIT
_ts_script="${_ts_tmp}/install-tune-server.sh"

log_info "Downloading ${_TS_BASE}/${_ts_version}/install-tune-server.sh"
curl -fL --proto '=https' --tlsv1.2 --retry 3 -sS -o "$_ts_script" "${_TS_BASE}/${_ts_version}/install-tune-server.sh" \
    || { log_error "Download failed."; exit 1; }
head -1 "$_ts_script" | grep -q '^#!.*bash' || { log_error "Unexpected content for install-tune-server.sh — refusing to run it."; exit 1; }
log_info "installer sha256: $(sha256sum "$_ts_script" | awk '{print $1}')"

if ! bash "$_ts_script" "${_ts_args[@]}"; then
    log_error "Tune's installer failed (see its output above). Nothing else was changed by this module."
    exit 1
fi

# --- Remember what was installed (the web UI's Updates tab reads this) --------

_ts_state="${TUNE_STATE_FILE:-/var/lib/audiophile-setup/tune.env}"
# Best effort: a failure here must never turn a successful install into a failed run.
if install -d -m 0755 "$(dirname "$_ts_state")" 2>/dev/null \
    && printf 'TUNE_VERSION=%s\nTUNE_DIRETTA=%s\nTUNE_PORT=%s\nTUNE_MUSIC_DIR=%s\n' \
        "$_ts_version" "$_ts_diretta" "$_ts_port" "$_ts_music" > "$_ts_state" 2>/dev/null; then
    chmod 0644 "$_ts_state"
else
    log_warn "Could not record the installed Tune version in ${_ts_state} (the Updates page will not know it)."
fi

# --- Network music share (NAS), optional ----------------------------------------

_TS_FSTAB="${TUNE_FSTAB:-/etc/fstab}"
_TS_CRED="${TUNE_SMB_CRED:-/etc/tune-smb.cred}"
_TS_MNT_ROOT="${TUNE_MNT_ROOT:-/mnt}"
_TS_FSTAB_TAG="# audiophile-setup tune-smb"
_ts_smb_err=""

# Sets _ts_smb_shares to the disk shares of a server, one per line (admin shares
# NAME$ hidden). Not meant for $(...): _ts_smb_err must survive the call.
_ts_smb_shares=""
_ts_smb_list() {
    local host="$1" user="$2" pw="$3" out
    _ts_smb_shares=""
    if [[ -n "$user" ]]; then
        out=$(PASSWD="$pw" timeout 20 smbclient -L "//${host}" -U "$user" -g 2>&1) || { _ts_smb_err="$out"; return 1; }
    else
        out=$(timeout 20 smbclient -L "//${host}" -N -g 2>&1) || { _ts_smb_err="$out"; return 1; }
    fi
    _ts_smb_shares=$(awk -F'|' '$1=="Disk" && $2 !~ /\$$/ {print $2}' <<<"$out")
}

# Plain-language reason for a failed smbclient / mount.cifs message.
_ts_smb_hint() {
    local m
    case "$1" in
        *LOGON_FAILURE*|*"error(13)"*|*ACCESS_DENIED*|*"Permission denied"*) m="The NAS refused the user name or password." ;;
        *"error(112)"*|*"error(113)"*|*"error(110)"*|*"error(115)"*|*"error(2)"*|*"Connection refused"*|*"not resolve"*|*UNSUCCESSFUL*|*"Connection to"*) m="The NAS could not be reached: check its name or IP address and that it is switched on." ;;
        *"error(95)"*|*"error(22)"*|*NEGOTIATE*|*"protocol"*) m="The NAS and this PC do not agree on an SMB version." ;;
        *) m="$(printf '%s' "$1" | tail -1)" ;;
    esac
    _tx "$m"; echo "$_TX"
}

# Try the mount directly (read-only), negotiating then falling back to explicit
# SMB versions. Sets _ts_smb_vers to the working "vers=" option (maybe empty).
_ts_smb_vers=""
_ts_smb_try_mount() {
    local host="$1" share="$2" user="$3" mp="$4" v out base
    base="ro,uid=tune,gid=tune,file_mode=0444,dir_mode=0555"
    if [[ -n "$user" ]]; then base="credentials=${_TS_CRED},${base}"; else base="guest,${base}"; fi
    _ts_smb_err=""
    for v in "" "vers=3.0" "vers=2.1" "vers=2.0"; do
        if out=$(mount -t cifs "//${host}/${share}" "$mp" -o "${base}${v:+,${v}}" 2>&1); then
            umount "$mp" >/dev/null 2>&1 || true
            _ts_smb_vers="$v"
            return 0
        fi
        [[ -n "$_ts_smb_err" ]] || _ts_smb_err="$out"
    done
    return 1
}

_ts_smb_secret() {
    local pw="${UA_TUNE_SMB_PASSWORD:-}"
    if [[ -z "$pw" && "${UNATTENDED:-0}" -ne 1 ]]; then
        _tx "Password of that NAS account (not shown):"; read -r -s -p "$_TX " pw || true
        echo >&2
    fi
    printf '%s' "$pw"
}

_ts_configure_smb() {
    local attempts=3 host user pw share mp listing n pick i
    if [[ "${UNATTENDED:-0}" -eq 1 ]]; then attempts=1; fi
    has_package samba-client || run_cmd dnf -y install samba-client
    has_package cifs-utils || run_cmd dnf -y install cifs-utils

    while (( attempts-- > 0 )); do
        host=$(resolve_input TUNE_SMB_HOST "NAS name or IP address (e.g. nas or 192.168.1.20):" "")
        if [[ ! "$host" =~ ^[A-Za-z0-9._-]+$ ]]; then log_warn "Invalid NAS name '${host}'."; continue; fi
        user=$(resolve_input TUNE_SMB_USER "NAS user name (empty = guest access, no password):" "")
        if [[ -n "$user" && ! "$user" =~ ^[A-Za-z0-9._@\\-]+$ ]]; then log_warn "Invalid user name."; continue; fi
        pw=""
        if [[ -n "$user" ]]; then pw=$(_ts_smb_secret); fi

        log_info "Looking for shares on ${host}…"
        if ! _ts_smb_list "$host" "$user" "$pw"; then
            log_warn "$(_ts_smb_hint "$_ts_smb_err")"
            continue
        fi
        listing="$_ts_smb_shares"
        share=""
        if [[ -n "$listing" ]]; then
            n=0
            while IFS= read -r i; do n=$((n+1)); echo "  ${n}) ${i}" >&2; done <<<"$listing"
            pick=$(resolve_input TUNE_SMB_SHARE "Which share holds your music? (number or name):" "")
            if [[ "$pick" =~ ^[0-9]+$ ]]; then share=$(sed -n "${pick}p" <<<"$listing"); else share="$pick"; fi
        else
            share=$(resolve_input TUNE_SMB_SHARE "Share name:" "")
        fi
        if [[ ! "$share" =~ ^[A-Za-z0-9._\ -]+$ || "$share" == " "* ]]; then log_warn "Invalid share name '${share}'."; continue; fi

        mp=$(resolve_input TUNE_SMB_MOUNT "Local folder to mount it on [${_TS_MNT_ROOT}/music]:" "")
        mp="${mp:-${_TS_MNT_ROOT}/music}"
        if [[ ! "$mp" =~ ^${_TS_MNT_ROOT}/[A-Za-z0-9._-]+$ ]]; then log_warn "The mount folder must be directly under ${_TS_MNT_ROOT}/."; continue; fi

        # Stop a previous automount of this folder first (re-run / update).
        if command -v systemctl >/dev/null 2>&1; then
            systemctl stop "$(systemd-escape -p --suffix=automount "$mp" 2>/dev/null)" >/dev/null 2>&1 || true
        fi
        mountpoint -q "$mp" 2>/dev/null && umount "$mp" >/dev/null 2>&1 || true
        run_cmd install -d -m 0755 "$mp"
        if [[ -n "$user" ]]; then
            ( umask 077; printf 'username=%s\npassword=%s\n' "$user" "$pw" > "$_TS_CRED" )
            chmod 0600 "$_TS_CRED"
        fi
        if ! _ts_smb_try_mount "$host" "$share" "$user" "$mp"; then
            log_warn "Could not mount //${host}/${share}: $(_ts_smb_hint "$_ts_smb_err")"
            [[ -n "$user" ]] && rm -f "$_TS_CRED"
            continue
        fi

        # Permanent entry: read-only, mounted on first access, never blocks boot.
        local opts="ro,uid=tune,gid=tune,file_mode=0444,dir_mode=0555,nofail,_netdev,x-systemd.automount,x-systemd.idle-timeout=120,x-systemd.mount-timeout=30"
        if [[ -n "$user" ]]; then opts="credentials=${_TS_CRED},${opts}"; else opts="guest,${opts}"; fi
        opts="${opts}${_ts_smb_vers:+,${_ts_smb_vers}}"
        cp -n "$_TS_FSTAB" "${_TS_FSTAB}.audiophile-setup-tune.bak" 2>/dev/null || true
        sed -i "\|${_TS_FSTAB_TAG}\$|d" "$_TS_FSTAB"
        printf '%s %s cifs %s 0 0 %s\n' "//${host}/${share// /\\040}" "$mp" "$opts" "$_TS_FSTAB_TAG" >> "$_TS_FSTAB"
        if command -v systemctl >/dev/null 2>&1; then
            systemctl daemon-reload >/dev/null 2>&1 || true
            systemctl start "$(systemd-escape -p --suffix=automount "$mp" 2>/dev/null)" >/dev/null 2>&1 || true
        fi
        if command -v runuser >/dev/null 2>&1 && ! runuser -u tune -- ls "$mp" >/dev/null 2>&1; then
            log_warn "Mounted, but the 'tune' account cannot read ${mp} — check the share's permissions on the NAS."
        fi
        log_info "Network music mounted: //${host}/${share} -> ${mp} (read-only, mounted on first use)."
        log_info "In Tune → Settings, add ${mp} as a music folder."
        {
            echo "TUNE_SMB_HOST=${host}"
            echo "TUNE_SMB_SHARE=${share}"
            echo "TUNE_SMB_MOUNT=${mp}"
        } >> "$_ts_state" 2>/dev/null || true
        return 0
    done
    log_warn "The network music share was NOT set up. Re-run this module later (sudo ./setup.sh --only install-tune-server) to try again."
    [[ "${UNATTENDED:-0}" -ne 1 ]]
}

if ask_yes_no "Is your music on a NAS / network share (SMB)? Tune cannot mount it itself, so this wizard does it for you." N TUNE_SMB; then
    _ts_configure_smb || { log_error "Network share setup failed (unattended)."; exit 1; }
fi

# --- Let the service read a music folder under /home (Fedora closes it) -------

if [[ -n "$_ts_music" && "$_ts_music" == /home/* ]]; then
    if ask_yes_no "Let the Tune service read ${_ts_music}? (read-only access for the 'tune' account)" Y TUNE_MUSIC_ACL; then
        has_package acl || run_cmd dnf -y install acl
        _ts_homedir="/home/$(echo "$_ts_music" | cut -d/ -f3)"
        run_cmd setfacl -m u:tune:x "$_ts_homedir"
        run_cmd setfacl -R -m u:tune:rX "$_ts_music"
    fi
fi

_ts_ip=$(hostname -I 2>/dev/null | awk '{print $1}')
log_info "Tune Server: http://${_ts_ip:-<host-ip>}:${_ts_port:-8888}/"
if [[ "$_ts_diretta" -eq 1 ]]; then
    log_warn "Update the Diretta build by re-running this module (sudo ./setup.sh --only install-tune-server), not from Tune's in-app updater."
fi
