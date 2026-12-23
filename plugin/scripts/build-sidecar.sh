#!/usr/bin/env bash
# Build in a fresh, private artifact directory; never overwrite an existing dist.
# A prepared manifest pins local bytes only. This script does not publish them.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
PY="${WEBAI2API_BUILD_PYTHON:-$ROOT/.venv-p0/Scripts/python.exe}"
if [[ ! -x "$PY" ]]; then PY="$ROOT/.venv/Scripts/python.exe"; fi
if [[ ! -x "$PY" ]]; then PY="$(command -v python || true)"; fi
if [[ -z "$PY" ]]; then printf '%s\n' "找不到 Python 解释器" >&2; exit 1; fi

"$PY" -B scripts/check_versions.py --strict
if [[ $# -gt 0 ]]; then
  OUT="$1"
  if [[ -e "$OUT" ]]; then printf '%s\n' "产物目录必须是新的独立目录: $OUT" >&2; exit 1; fi
  mkdir -p "$OUT"
else
  mkdir -p "$ROOT/artifacts"
  OUT="$(mktemp -d "$ROOT/artifacts/sidecar-XXXXXXXX")"
fi
OUT="$(cd "$OUT" && pwd)"
printf '%s\n' "== 构建 sidecar → $OUT =="
"$PY" -m PyInstaller webai2api.spec --noconfirm --distpath "$OUT/dist" --workpath "$OUT/build"
"$PY" -B -c 'import sys,shutil;from pathlib import Path;sys.path.insert(0,str(Path(sys.argv[1])/"scripts"));import gen_bundle,check_versions;r=Path(sys.argv[1]);o=Path(sys.argv[2]);v=check_versions.collect(r)["values"]["pyproject"];app=o/"dist/webai2api";gen_bundle.main(["--dir",str(app),"--archive-root",""]);shutil.make_archive(str(o/("webai2api-sidecar-"+v+"-win64")),"zip",app)' "$ROOT" "$OUT"
"$PY" -B scripts/stage_release.py --dist "$OUT" --plugin-manifest "$OUT/release-manifest.json"
node plugin/scripts/check-plugin.mjs --require-assets --manifest "$OUT/release-manifest.json" --sidecar-archive "$OUT/webai2api-sidecar-$("$PY" -B -c 'import sys;from pathlib import Path;sys.path.insert(0,str(Path(sys.argv[1])/"scripts"));import check_versions;print(check_versions.collect(Path(sys.argv[1]))["values"]["pyproject"])' "$ROOT")-win64.zip"
printf '%s\n' "本地产物已核验（未签名/未发布）: $OUT" "发布插件前，把该目录的 release-manifest.json 装入待打包插件，再运行 --require-assets。"
