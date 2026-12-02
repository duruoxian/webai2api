#!/usr/bin/env bash
# 构建 webai2api sidecar 并放入 plugin/bin/。
# 只在本地开发/发版前运行；二进制不入库。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

PY="$ROOT/.venv/Scripts/python.exe"
if [[ ! -x "$PY" ]]; then
  PY="$(command -v python || true)"
fi
if [[ -z "$PY" ]]; then
  echo "找不到 Python 解释器" >&2
  exit 1
fi

echo "== 构建 sidecar =="
"$PY" -m PyInstaller webai2api.spec --noconfirm --distpath dist --workpath build

echo "== 写入 plugin/bin =="
rm -rf plugin/bin
mkdir -p plugin/bin
cp -R dist/webai2api/. plugin/bin/

echo "完成：$(du -sh plugin/bin | cut -f1) → plugin/bin/webai2api.exe"
