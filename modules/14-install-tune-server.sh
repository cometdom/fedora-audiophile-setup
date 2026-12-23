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
log_info "Tune Server version: ${_ts_version}${_ts_flavour}"

# if-blocks, not `[[ ]] && cmd`: this file is sourced under `set -e`, and a
# false test as the LAST command would make the whole module "fail".
_ts_args=(--version "$_ts_version")
if [[ "$_ts_diretta" -eq 1 ]]; then _ts_args+=(--diretta); fi
if [[ -n "$_ts_port" ]]; then _ts_args+=(--port "$_ts_port"); fi
if [[ -n "$_ts_music" ]]; then _ts_args+=(--music-dir "$_ts_music"); fi

if [[ "${DRY_RUN:-0}" -eq 1 ]]; then
    log_info "DRY-RUN: would download ${_TS_BASE}/${_ts_version}/install-tune-server.sh and run: bash install-tune-server.sh ${_ts_args[*]}"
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
