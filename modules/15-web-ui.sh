#!/bin/bash
#
# 15-web-ui — optional web UI: check for and apply updates of DRUP,
# slim2Diretta and this repository from a browser on the LAN.
#
# Socket-activated and self-exiting when idle, so nothing is resident while
# music plays. LAN-only AND authenticated with a generated token. Fedora's
# own `dnf update` is deliberately not offered (can pull a non-RT kernel).
# Lives only in this repository — never in the DRUP / slim2Diretta repos.
#
# Numbered 15 so it does not collide with downstream drop-in modules that
# use slot 14.
#

set -euo pipefail

readonly _AUI_PORT=8090
readonly _AUI_LIB="/usr/local/lib/audiophile-ui"
readonly _AUI_CONF="/etc/audiophile-ui"
readonly _AUI_SRC="${SCRIPT_DIR}/web-ui"

log_step "Web UI (updates)"

if ! ask_yes_no "Install the optional web UI to check/apply updates from a browser?" N WEBUI_INSTALL; then
    log_info "Skipping web UI."
    return 0 2>/dev/null || exit 0
fi

if [[ -z "${SUDO_USER:-}" || "${SUDO_USER}" == "root" ]]; then
    log_error "Launch the wizard via 'sudo' from a regular user account (clones are owned by that user)."
    exit 1
fi
_aui_user="$SUDO_USER"
_aui_home=$(getent passwd "$_aui_user" | cut -d: -f6)

# Build options replayed when the UI rebuilds a component. A rebuild WITHOUT
# the options used at install time would silently change the build flavour.
_aui_valid_env() { [[ -z "$1" || "$1" =~ ^([A-Z_][A-Z0-9_]*=[A-Za-z0-9_.+-]*)( [A-Z_][A-Z0-9_]*=[A-Za-z0-9_.+-]*)*$ ]]; }
_aui_drup_env=$(resolve_input WEBUI_DRUP_BUILD_ENV "Build options for DRUP rebuilds (default LLVM=1 = Clang+LTO; empty = plain build):" "LLVM=1")
_aui_s2d_env=$(resolve_input WEBUI_S2D_BUILD_ENV "Build options for slim2Diretta rebuilds (default LLVM=1):" "LLVM=1")
for _v in "$_aui_drup_env" "$_aui_s2d_env"; do
    if ! _aui_valid_env "$_v"; then
        log_error "Invalid build options '${_v}' — only VAR=value pairs are accepted."
        exit 1
    fi
done

if [[ ! -f "${_AUI_SRC}/audiophile-ui.py" ]]; then
    log_error "web-ui files not found in ${_AUI_SRC}."
    exit 1
fi

if [[ "${DRY_RUN:-0}" -eq 1 ]]; then
    log_info "DRY-RUN: would install ${_AUI_LIB}, ${_AUI_CONF}/{components.env,token}, units audiophile-ui.{socket,service}, enable the socket on :${_AUI_PORT}."
    return 0 2>/dev/null || exit 0
fi

run_cmd install -d -m 0755 "$_AUI_LIB"
run_cmd install -m 0755 "${_AUI_SRC}/audiophile-ui.py" "${_AUI_LIB}/audiophile-ui.py"
run_cmd install -m 0644 "${_AUI_SRC}/audiophile-ui.socket" /etc/systemd/system/audiophile-ui.socket
run_cmd install -m 0644 "${_AUI_SRC}/audiophile-ui.service" /etc/systemd/system/audiophile-ui.service
run_cmd install -d -m 0700 "$_AUI_CONF"

# Per-host configuration (root-owned, never writable by the web process's peers).
cat > "${_AUI_CONF}/components.env" <<CONF
USER_NAME=${_aui_user}
DRUP_DIR=${_aui_home}/DirettaRendererUPnP
S2D_DIR=${_aui_home}/slim2Diretta
SELF_DIR=${SCRIPT_DIR}
DRUP_BUILD_ENV="${_aui_drup_env}"
S2D_BUILD_ENV="${_aui_s2d_env}"
CONF
chmod 0600 "${_AUI_CONF}/components.env"

if [[ ! -s "${_AUI_CONF}/token" ]]; then
    (umask 077; head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' > "${_AUI_CONF}/token")
    log_info "Generated a new access token."
fi
chmod 0600 "${_AUI_CONF}/token"

if is_service_active firewalld; then
    run_cmd firewall-cmd --permanent --add-port="${_AUI_PORT}/tcp" || true
    run_cmd firewall-cmd --reload || true
fi

run_cmd systemctl daemon-reload
run_cmd systemctl enable --now audiophile-ui.socket

_aui_ip=$(hostname -I 2>/dev/null | awk '{print $1}')
log_info "Web UI ready:  http://${_aui_ip:-<host-ip>}:${_AUI_PORT}/   (LAN only)"
log_info "Access token:  sudo cat ${_AUI_CONF}/token"
