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

log_step "Web UI (updates)"

if ! ask_yes_no "Install the optional web UI to check/apply updates from a browser?" N WEBUI_INSTALL; then
    log_info "Skipping web UI."
    return 0 2>/dev/null || exit 0
fi

# Build options replayed when the UI rebuilds a component. A rebuild WITHOUT
# the options used at install time would silently change the build flavour.
_aui_drup_env=$(resolve_input WEBUI_DRUP_BUILD_ENV "Build options for DRUP rebuilds (default LLVM=1 = Clang+LTO; empty = plain build):" "LLVM=1")
_aui_s2d_env=$(resolve_input WEBUI_S2D_BUILD_ENV "Build options for slim2Diretta rebuilds (default LLVM=1):" "LLVM=1")

webui_install "$_aui_drup_env" "$_aui_s2d_env" token || exit 1
[[ "${DRY_RUN:-0}" -eq 1 ]] || webui_print_access 0
