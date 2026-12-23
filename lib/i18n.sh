#!/bin/bash
#
# lib/i18n.sh — message translation for the wizard (English is the source language).
#
# The catalog lib/i18n/fr.txt holds one `English ||| Français` pair per line.
# An English text with {1} {2}… placeholders matches the variable parts of a
# message (the numbers follow their order in the English text; the French may
# reorder them). Lines starting with # are comments. Anything without an entry
# is shown in English — a missing translation never breaks the wizard.
#
# Language: --lang, else UA_LANG, else (interactive only) the answer to the
# start-up question / $LANG, else English. Unattended runs stay in English
# unless UA_LANG is set, so log parsers and CI keep seeing the same text.

I18N_LANG="${I18N_LANG:-en}"
_TX=""
declare -gA _I18N_EXACT=()
_I18N_RE=()
_I18N_TPL=()

_i18n_trim() {
    local s="$1"
    s="${s#"${s%%[![:space:]]*}"}"
    s="${s%"${s##*[![:space:]]}"}"
    _TRIMMED="$s"
}

i18n_load() {
    local file="$1" line en fr re ch n
    [[ -r "$file" ]] || return 0
    while IFS= read -r line || [[ -n "$line" ]]; do
        [[ "$line" == *"|||"* && "${line:0:1}" != "#" ]] || continue
        en="${line%%|||*}"; fr="${line#*|||}"
        _i18n_trim "$en"; en="$_TRIMMED"
        _i18n_trim "$fr"; fr="$_TRIMMED"
        [[ -n "$en" && -n "$fr" ]] || continue
        if [[ "$en" =~ \{[0-9]\} ]]; then
            re="$en"
            for n in 1 2 3 4 5 6 7 8 9; do re="${re//\{$n\}/@@${n}@@}"; done
            for ch in '\' '.' '[' ']' '(' ')' '*' '+' '?' '^' '$' '|' '{' '}'; do re="${re//"$ch"/\\$ch}"; done
            for n in 1 2 3 4 5 6 7 8 9; do re="${re//@@${n}@@/(.*)}"; done
            _I18N_RE+=("^${re}\$")
            _I18N_TPL+=("$fr")
        else
            _I18N_EXACT["$en"]="$fr"
        fi
    done < "$file"
}

# i18n_init [lang] — settle the language and load the catalog.
i18n_init() {
    [[ -n "${1:-}" ]] && I18N_LANG="$1"
    case "$I18N_LANG" in fr|FR|fr_*|fr-*) I18N_LANG=fr ;; *) I18N_LANG=en ;; esac
    if [[ "$I18N_LANG" == fr ]]; then
        i18n_load "${SCRIPT_DIR:-.}/lib/i18n/fr.txt"
    fi
    export I18N_LANG
}

# _tx "message" — sets _TX to the translation (or the message itself). No
# subshell: it is called for every log line.
_tx() {
    _TX="$1"
    [[ "$I18N_LANG" == fr ]] || return 0
    local s="$1" lead body trail i k out
    lead="${s%%[![:space:]]*}"
    body="${s#"$lead"}"
    [[ -n "$body" ]] || return 0
    trail="${body##*[![:space:]]}"
    body="${body%"$trail"}"
    if [[ -n "${_I18N_EXACT[$body]+x}" ]]; then
        _TX="${lead}${_I18N_EXACT[$body]}${trail}"
        return 0
    fi
    for i in "${!_I18N_RE[@]}"; do
        if [[ "$body" =~ ${_I18N_RE[$i]} ]]; then
            out="${_I18N_TPL[$i]}"
            for ((k = ${#BASH_REMATCH[@]} - 1; k >= 1; k--)); do
                out="${out//\{$k\}/${BASH_REMATCH[$k]}}"
            done
            _TX="${lead}${out}${trail}"
            return 0
        fi
    done
}

# Yes/No hint and accepted answers follow the language (Y/n stays accepted).
_yn_hint() {
    local default="$1"
    if [[ "$I18N_LANG" == fr ]]; then
        [[ "$default" == "Y" ]] && echo "[O/n]" || echo "[o/N]"
    else
        [[ "$default" == "Y" ]] && echo "[Y/n]" || echo "[y/N]"
    fi
}
