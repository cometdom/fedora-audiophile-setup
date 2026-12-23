#!/bin/bash
# lib/web-ui.sh — install/start the optional web UI (web-ui/audiophile-ui.py).
# Sourced by setup.sh (for --web and the start-up question) and by
# modules/15-web-ui.sh. Needs: SCRIPT_DIR, SUDO_USER, lib/common.sh helpers.

readonly WEBUI_PORT=8090
readonly WEBUI_LIB="/usr/local/lib/audiophile-ui"
readonly WEBUI_CONF="/etc/audiophile-ui"

# webui_valid_env <string> — only VAR=value pairs (the string is replayed in a shell).
webui_valid_env() {
    [[ -z "$1" || "$1" =~ ^([A-Z_][A-Z0-9_]*=[A-Za-z0-9_.+-]*)( [A-Z_][A-Z0-9_]*=[A-Za-z0-9_.+-]*)*$ ]]
}

# webui_install <drup_build_env> <s2d_build_env> [auth=token|none] — idempotent.
#   auth=none  : "setup mode" — no login (LAN-only and Host checks still apply),
#                and the port closes itself once the setup has finished.
#   auth=token : persistent UI (Updates screen) protected by a generated token.
webui_install() {
    local drup_env="${1-LLVM=1}" s2d_env="${2-LLVM=1}" auth="${3:-token}"
    [[ "$auth" == "none" || "$auth" == "token" ]] || { log_error "webui_install: auth must be none or token."; return 1; }
    local src="${SCRIPT_DIR}/web-ui" user home

    if [[ -z "${SUDO_USER:-}" || "${SUDO_USER}" == "root" ]]; then
        log_error "Launch the wizard via 'sudo' from a regular user account (clones are owned by that user)."
        return 1
    fi
    user="$SUDO_USER"
    home=$(getent passwd "$user" | cut -d: -f6)
    local v
    for v in "$drup_env" "$s2d_env"; do
        webui_valid_env "$v" || { log_error "Invalid build options '${v}' — only VAR=value pairs are accepted."; return 1; }
    done
    [[ -f "${src}/audiophile-ui.py" ]] || { log_error "web-ui files not found in ${src}."; return 1; }

    if [[ "${DRY_RUN:-0}" -eq 1 ]]; then
        log_info "DRY-RUN: would install ${WEBUI_LIB}, ${WEBUI_CONF}/{components.env,token}, units audiophile-ui.{socket,service}, enable the socket on :${WEBUI_PORT}."
        return 0
    fi

    has_package python3 || run_cmd dnf -y install python3
    run_cmd install -d -m 0755 "$WEBUI_LIB"
    run_cmd install -m 0755 "${src}/audiophile-ui.py" "${WEBUI_LIB}/audiophile-ui.py"
    run_cmd install -m 0644 "${SCRIPT_DIR}/extras/answers-example.env" "${WEBUI_LIB}/answers-example.env"
    run_cmd install -m 0644 "${src}/audiophile-ui.socket" /etc/systemd/system/audiophile-ui.socket
    run_cmd install -m 0644 "${src}/audiophile-ui.service" /etc/systemd/system/audiophile-ui.service
    run_cmd install -m 0644 "${src}/audiophile-ui-autooff.service" /etc/systemd/system/audiophile-ui-autooff.service
    run_cmd rm -f /var/lib/audiophile-ui/autooff
    run_cmd install -d -m 0700 "$WEBUI_CONF"

    local UI_LANG_LINE=""
    if [[ "${I18N_EXPLICIT:-0}" -eq 1 ]]; then UI_LANG_LINE="UI_LANG=${I18N_LANG}"$'\n'; fi
    cat > "${WEBUI_CONF}/components.env" <<CONF
USER_NAME=${user}
DRUP_DIR=${home}/DirettaRendererUPnP
S2D_DIR=${home}/slim2Diretta
SELF_DIR=${SCRIPT_DIR}
DRUP_BUILD_ENV="${drup_env}"
S2D_BUILD_ENV="${s2d_env}"
AUTH=${auth}
${UI_LANG_LINE}
CONF
    chmod 0600 "${WEBUI_CONF}/components.env"

    if [[ ! -s "${WEBUI_CONF}/token" ]]; then
        (umask 077; head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' > "${WEBUI_CONF}/token")
        log_info "Generated a new access token."
    fi
    chmod 0600 "${WEBUI_CONF}/token"

    if is_service_active firewalld; then
        run_cmd firewall-cmd --permanent --add-port="${WEBUI_PORT}/tcp" || true
        run_cmd firewall-cmd --reload || true
    fi
    run_cmd systemctl daemon-reload
    run_cmd systemctl enable audiophile-ui-autooff.service
    run_cmd systemctl enable --now audiophile-ui.socket
}

# webui_print_access [show_token=0] — where to point the browser.
webui_print_access() {
    local show="${1:-0}" ip
    ip=$(hostname -I 2>/dev/null | awk '{print $1}')
    log_info "Web UI:  http://${ip:-<host-ip>}:${WEBUI_PORT}/   (open it from another device on your network)"
    if grep -q '^AUTH=none' "${WEBUI_CONF}/components.env" 2>/dev/null; then
        log_info "No password needed (local network only). The page switches itself off once the setup is finished."
    elif [[ "$show" -eq 1 && -r "${WEBUI_CONF}/token" ]]; then
        log_info "Token:   $(cat "${WEBUI_CONF}/token")"
    else
        log_info "Token:   sudo cat ${WEBUI_CONF}/token"
    fi
}

# webui_start — install (defaults) and tell the user where to go. The wizard
# itself then runs from the browser; this process just exits.
webui_start() {
    webui_install LLVM=1 LLVM=1 none || return 1
    echo
    webui_print_access
    echo
    log_info "Leave this terminal as is: the setup runs from the browser and survives reboots."
    log_info "(To use the terminal wizard instead: sudo ./setup.sh --cli)"
}

# webui_ask_mode — interactive start-up question. Prints "web" or "cli".
webui_ask_mode() {
    {
        echo
        _tx "How do you want to run the setup?"; echo "$_TX"
        _tx "  1) In a web browser  (from another device on your network — recommended if you are new to this)"; echo "$_TX"
        _tx "  2) In this terminal"; echo "$_TX"
    } >&2
    local a
    while true; do
        _tx "Choose [1/2, default 1]: "
        read -r -p "$_TX" a
        case "${a:-1}" in
            1) echo web; return 0 ;;
            2) echo cli; return 0 ;;
            *) _tx "Please answer 1 or 2."; echo "$_TX" >&2 ;;
        esac
    done
}
