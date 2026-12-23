# -*- mode: python ; coding: utf-8 -*-
"""Windows PyInstaller spec（设计书 §6.3 / P6-c）。

- 保留 onedir 入口 ``run.py``（与根 ``webai2api.spec`` 同构；根 spec 与三处调用
  ``build-release.yml``、``build-release.cmd``、``build-sidecar.sh`` 不动）；
- ``EXE(exclude_binaries=True)`` + ``COLLECT`` 决定 onedir 产物
  ``dist/webai2api/webai2api.exe``；
- 归档根契约：桌面 zip 一律包裹在 ``webai2api/`` 下（见 ``scripts/gen_bundle.py``）；
- 状态：``current``（现有 Windows 构建路径即此配置，由根 ``webai2api.spec`` 实际执行）。

使用（仓库根）::

    pyinstaller packaging/win.spec --noconfirm --distpath dist --workpath build
"""
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - PyInstaller 注入
APP_ICON = str(ROOT / "assets" / "webai2api.ico")

datas = [
    (str(ROOT / "webai2api" / "web" / "index.html"), "webai2api/web"),
    (str(ROOT / "webai2api" / "web" / "app.css"), "webai2api/web"),
    (str(ROOT / "webai2api" / "web" / "hyalite.js"), "webai2api/web"),
]
wasm = ROOT / "sha3_wasm_bg.wasm"
if wasm.exists():
    datas.append((str(wasm), "."))
if os.path.exists(APP_ICON):
    datas.append((APP_ICON, "assets"))

for pkg in ("uvicorn", "fastapi", "starlette", "anyio", "click", "h11", "websockets"):
    d, b, h = collect_all(pkg)
    datas += d

wt_datas, wt_bins, wt_hidden = collect_all("wasmtime")
datas += wt_datas
datas += collect_data_files("deepseek_pow")

try:
    _cc_datas, _cc_bins, _cc_hidden = collect_all("curl_cffi")
    datas += _cc_datas
except Exception:  # noqa: BLE001
    _cc_hidden = []
    _cc_bins = []

_tray_datas, _tray_bins, _tray_hidden = [], [], []
for pkg in ("pystray", "PIL"):
    try:
        d, b, h = collect_all(pkg)
        _tray_datas += d
        _tray_bins += b
        _tray_hidden += h
    except Exception:  # noqa: BLE001
        pass
datas += _tray_datas

# Windows 桌面/默认入口保留 WebView2（pywebview + pythonnet）
wv_datas, wv_bins, wv_hidden = collect_all("webview")
datas += wv_datas
wt_bins = wt_bins + wv_bins

hiddenimports = [
    "webai2api",
    "webai2api.transport",
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "webview",
    "webview.platforms.edgechromium",
    "clr_loader",
    "pythonnet",
    "socks",
    "sockshandler",
] + wt_hidden + wv_hidden + _tray_hidden + _cc_hidden

a = Analysis(
    [str(ROOT / "run.py")],
    pathex=[str(ROOT)],
    binaries=wt_bins + _tray_bins + _cc_bins,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "pandas", "playwright"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="webai2api",
    icon=APP_ICON if os.path.exists(APP_ICON) else None,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="webai2api",
)

# 资产命名约定（§6.3）：桌面 webai2api-desktop-{version}-win64.zip，
# sidecar webai2api-sidecar-{version}-win64.zip；archive_root="webai2api"（桌面包裹）。
WINDOWS_ASSET = {
    "platform_id": "win64",
    "desktop_archive": "webai2api-desktop-{version}-win64.zip",
    "sidecar_archive": "webai2api-sidecar-{version}-win64.zip",
    "archive_root": "webai2api",
    "bin_name": "webai2api.exe",
}
