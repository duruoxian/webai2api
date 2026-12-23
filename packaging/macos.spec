# -*- mode: python ; coding: utf-8 -*-
"""macOS PyInstaller spec（设计书 §6.3 / §6.3.4 / P6-c，**占位，needs-runner**）。

状态：``needs-runner``。本文件只声明 BUNDLE + Info.plist 结构；**未在 macOS
runner 上实际构建/签名/公证**（三平台 runner 与签名凭据未验证）。

- 入口 ``run.py``；产物形态 ``.app``（``BUNDLE``），``.dmg`` 由 P7 附加分发物生成；
- ``Info.plist``：``LSUIElement=True``（cocoa 菜单栏、无 Dock 图标）、
  ``CFBundleIdentifier=com.webai2api.app``、版本号来自 ``webai2api.__version__``；
- frozen+darwin 数据根：``~/Library/Application Support/webai2api``（不在 .app 内写文件）；
- 签名（P7，进入条件 V11）：由内向外 dylib→so→主可执行文件（**主程序自带
  entitlements**）→ ``.app`` → ``.dmg``；entitlements 首轮取
  ``allow-jit`` / ``allow-unsigned-executable-memory`` / ``disable-library-validation``
  （首轮取值不是验证结果，以公证通过且 D-05 冒烟为准）；
- ``codesign_identity=None`` 表示未配置 Developer ID 凭据时产出 unsigned（登记为
  ``unsigned:true``，不进自动升级）。

使用（仅在 macOS runner，仓库根）::

    pyinstaller packaging/macos.spec --noconfirm --distpath dist --workpath build
"""
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - PyInstaller 注入

APP_NAME = "webai2api"
BUNDLE_ID = "com.webai2api.app"
NEEDS_RUNNER = True

datas = [
    (str(ROOT / "webai2api" / "web" / "index.html"), "webai2api/web"),
    (str(ROOT / "webai2api" / "web" / "app.css"), "webai2api/web"),
    (str(ROOT / "webai2api" / "web" / "hyalite.js"), "webai2api/web"),
]
wasm = ROOT / "sha3_wasm_bg.wasm"
if wasm.exists():
    datas.append((str(wasm), "."))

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

# macOS：pywebview cocoa 后端（WKWebView）；单账号/整库隔离（无 storage_path）
wv_datas, wv_bins, wv_hidden = collect_all("webview")
datas += wv_datas

hiddenimports = [
    "webai2api",
    "webai2api.transport",
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "webview",
    "webview.platforms.cocoa",
    "socks",
    "sockshandler",
] + wt_hidden + wv_hidden + _cc_hidden

a = Analysis(
    [str(ROOT / "run.py")],
    pathex=[str(ROOT)],
    binaries=wt_bins + wv_bins + _cc_bins,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "pandas", "playwright"],
    noarchive=False,
)
pyz = PYZ(a.pure)

EXE_NAME = APP_NAME
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=EXE_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,  # 未配置 Developer ID 时 unsigned（P7 签名阶段注入）
    entitlements_file=None,  # 主程序 entitlements（allow-jit 等）由 P7 签名阶段注入
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=APP_NAME,
)

# Info.plist 占位（§6.3.4）：LSUIElement=菜单栏应用；版本号在构建期由脚本注入
INFO_PLIST = {
    "CFBundleName": APP_NAME,
    "CFBundleDisplayName": APP_NAME,
    "CFBundleIdentifier": BUNDLE_ID,
    "CFBundleExecutable": EXE_NAME,
    "CFBundlePackageType": "APPL",
    "CFBundleShortVersionString": "0.0.0",  # 构建期替换为 webai2api.__version__
    "CFBundleVersion": "0.0.0",
    "LSUIElement": True,
    "NSHighResolutionCapable": True,
    "NSRequiresAquaSystemAppearance": False,
    "LSMinimumSystemVersion": "12.0",
}

app = BUNDLE(
    coll,
    name=f"{APP_NAME}.app",
    icon=None,  # .icns 从 plugin/assets/logo.png 256×256 生成（构建期）
    bundle_identifier=BUNDLE_ID,
    info_plist=INFO_PLIST,
)

# 资产命名（§6.3）：desktop webai2api-desktop-{version}-macos-{arm64|x64}.zip；
# sidecar webai2api-sidecar-{version}-macos-{arm64|x64}.zip（平铺）。
# dmg 是给人下载的附加分发物，不写进 latest.json。
MACOS_ASSET = {
    "platform_ids": ["macos-arm64", "macos-x64"],
    "desktop_archive": "webai2api-desktop-{version}-macos-{arch}.zip",
    "sidecar_archive": "webai2api-sidecar-{version}-macos-{arch}.zip",
    "archive_root": "webai2api",
    "bin_name": "webai2api",
}
