#!/bin/bash
#
# fedora-audiophile-setup — Interactive wizard that turns a clean Fedora 43-45
# minimal install into a tuned audiophile playback host.
#
# See README.md and docs/en/ for details. Run with --help for usage.
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODULES_DIR="$SCRIPT_DIR/modules"
LIB_DIR="$SCRIPT_DIR/lib"

# shellcheck source=lib/i18n.sh
source "$LIB_DIR/i18n.sh"
# shellcheck source=lib/common.sh
source "$LIB_DIR/common.sh"
# shellcheck source=lib/web-ui.sh
source "$LIB_DIR/web-ui.sh"

# --- CLI parsing ------------------------------------------------------------

DRY_RUN=0
ONLY_MODULE=""
SHOW_HELP=0

UNATTENDED=0
ANSWERS_FILE=""
WEB_MODE=""   # "" = ask when interactive, "web" = --web, "cli" = --cli
LANG_CHOICE="" # "" = ask when interactive, "en" / "fr" = --lang or UA_LANG

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run)    DRY_RUN=1 ;;
        --only)       ONLY_MODULE="${2:-}"; shift ;;
        --unattended) UNATTENDED=1 ;;
        --answers)    ANSWERS_FILE="${2:-}"; shift ;;
        --web)        WEB_MODE=web ;;
        --cli)        WEB_MODE=cli ;;
        --lang)       LANG_CHOICE="${2:-}"; shift ;;
        -h|--help)    SHOW_HELP=1 ;;
        *)            log_error "Unknown argument: $1"; SHOW_HELP=1 ;;
    esac
    shift
done

export DRY_RUN
export UNATTENDED

# Language of the wizard's own messages (English is the source language).
if [[ -z "$LANG_CHOICE" ]]; then LANG_CHOICE="${UA_LANG:-}"; fi

# The answers file is a plain env file of UA_<KEY>=value overrides (see
# extras/answers-example.env). Sourced before any module runs so every
# prompt can resolve against it; only meaningful with --unattended, but
# harmless without.
if [[ -n "$ANSWERS_FILE" ]]; then
    if [[ ! -r "$ANSWERS_FILE" ]]; then
        log_error "Answers file not readable: $ANSWERS_FILE"
        exit 1
    fi
    # shellcheck source=/dev/null
    source "$ANSWERS_FILE"
fi

# An answers file may set UA_LANG too (sourced just above).
if [[ -z "$LANG_CHOICE" ]]; then LANG_CHOICE="${UA_LANG:-}"; fi
I18N_EXPLICIT=0
if [[ -n "$LANG_CHOICE" ]]; then I18N_EXPLICIT=1; fi
# Interactive and nothing said yet: ask once, defaulting to the system language.
if [[ -z "$LANG_CHOICE" && "$SHOW_HELP" -eq 0 && "$UNATTENDED" -eq 0 && "$DRY_RUN" -eq 0 \
      && -z "$ONLY_MODULE" && -z "$WEB_MODE" && -t 0 && -t 1 ]]; then
    _sys_default=1; [[ "${LANG:-}" == fr* ]] && _sys_default=2
    printf '\nLanguage / Langue :\n  1) English\n  2) Français\n' >&2
    while true; do
        read -r -p "Choose / Choisissez [1/2, default ${_sys_default}]: " _l
        case "${_l:-$_sys_default}" in 1) LANG_CHOICE=en; break ;; 2) LANG_CHOICE=fr; break ;; esac
    done
    I18N_EXPLICIT=1
fi
if [[ -z "$LANG_CHOICE" && "$UNATTENDED" -eq 0 && "${LANG:-}" == fr* ]]; then LANG_CHOICE=fr; fi
i18n_init "${LANG_CHOICE:-en}"

if [[ "$SHOW_HELP" -eq 1 ]]; then
    cat <<EOF
fedora-audiophile-setup — interactive audiophile tuning wizard for Fedora 43-45.

Usage:
  sudo ./setup.sh                       Show an interactive numbered menu
                                        (full install or any single module).
  sudo ./setup.sh --dry-run             Combine with the menu or --only to
                                        preview every action without applying.
  sudo ./setup.sh --only <module>       Run a single module directly, skipping
                                        the menu (power-user shortcut).
  sudo ./setup.sh --unattended          Run ALL modules without a TTY: every
                                        prompt takes its default, overridable
                                        via --answers (kickstart %post, CI).
  sudo ./setup.sh --answers <file>      Env file of UA_<KEY>=value overrides
                                        for --unattended prompts. See
                                        extras/answers-example.env.
  sudo ./setup.sh --web                 Run the setup from a web browser on your
                                        LAN (token-protected, survives reboots).
  sudo ./setup.sh --cli                 Stay in the terminal, skip the question
                                        about the web interface.
  sudo ./setup.sh --lang en|fr          Language of the wizard's messages (also
                                        UA_LANG=fr). Default: asked when interactive.
  sudo ./setup.sh --help                Show this help.

With no option in an interactive terminal, you are first asked whether to
use the web browser or this terminal.

Available modules (in execution order):
EOF
    list_modules | sed 's/^/  /'
    echo
    echo "Documentation: docs/en/README.md"
    exit 0
fi

# --- Preflight: must be root -----------------------------------------------

if [[ $EUID -ne 0 ]]; then
    log_error "This script must be run as root (use sudo)."
    exit 1
fi

# --- Main dispatch ----------------------------------------------------------

init_log

# Web interface: explicit with --web; otherwise offered once, but only when the
# intent is not already clear (no --only / --unattended / --dry-run / --cli)
# and a human is at a terminal.
if [[ -z "$WEB_MODE" && -z "$ONLY_MODULE" && "$UNATTENDED" -eq 0 && "$DRY_RUN" -eq 0 \
      && -t 0 && -t 1 ]]; then
    WEB_MODE=$(webui_ask_mode)
fi
if [[ "$WEB_MODE" == "web" ]]; then
    webui_start
    exit $?
fi

# Warn before anything runs: in RAM mode every change is discarded on reboot,
# so the user must know now rather than after a whole install evaporates.
warn_if_ram_mode

if [[ "$DRY_RUN" -eq 1 ]]; then
    log_warn "Running in --dry-run mode. No changes will be applied."
fi

if [[ -n "$ONLY_MODULE" ]]; then
    run_single_module "$ONLY_MODULE"
else
    show_menu_and_dispatch
fi

log_info "Done. See ${LOG_FILE} for the full log."
