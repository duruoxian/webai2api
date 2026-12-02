#!/usr/bin/env bash
# 隔离 HOME 的 Magpie 插件冒烟：不碰用户真实配置。
set -euo pipefail
SB=$(mktemp -d)
MAGPIE="${MAGPIE:-$LOCALAPPDATA/Programs/magpie/magpie.exe}"
m() {
  HOME="$SB" XDG_CONFIG_HOME="$SB/.config" XDG_CACHE_HOME="$SB/.cache" \
    MAGPIE_ADDR=127.0.0.1:3499 "$MAGPIE" "$@"
}
cd "$(dirname "$0")/.."

echo "== plugin add =="
m plugin add ./ </dev/null

echo "== plugin list =="
m plugin

echo "== provider test =="
m provider test webai-deepseek deepseek-chat

echo "SMOKE OK"
