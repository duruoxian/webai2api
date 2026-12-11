#!/usr/bin/env bash
# Offline source-checkout smoke; no Magpie install, login, GUI, or live AI.
set -euo pipefail
PLUGIN_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
SB="$(mktemp -d)"
trap 'rm -rf -- "$SB"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
# Native Node on Windows needs a native temporary path, not Git Bash's /tmp.
if command -v cygpath >/dev/null 2>&1; then SB="$(cygpath -m "$SB")"; fi
export HOME="$SB" USERPROFILE="$SB" APPDATA="$SB" LOCALAPPDATA="$SB"
export XDG_CONFIG_HOME="$SB" XDG_CACHE_HOME="$SB" TMPDIR="$SB" TMP="$SB" TEMP="$SB"

printf '%s\n' '== Offline plugin unit tests (mocked services) =='
node --test "$PLUGIN_DIR"/test/*.test.mjs

printf '\n%s\n' '== Offline combined-provider host contract =='
node "$PLUGIN_DIR/scripts/check-plugin.mjs"

printf '\n%s\n' 'Offline plugin smoke passed (no Magpie or live AI exercised).'
