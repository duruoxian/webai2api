# -*- mode: python ; coding: utf-8 -*-
"""Linux PyInstaller spec（设计书 §6.3 / P6-c，**占位，needs-runner**）。

状态：``needs-runner``。本文件只声明 onedir sidecar 与 deb 元数据结构；
**未在 Ubuntu 24.04 runner 上实际构建/安装**（三平台 runner 与签名凭据未验证）。

交付形态分工（§6.3）：
- Linux **桌面** = 源码安装 + deb 依赖（系统 ``python3`` 3.12，不冻结解释器；
  ``python3-gi`` 由 ``Depends`` 提供，PyGObject 不打包不编译）；
- Linux **sidecar** = PyInstaller onedir（headless 不 import GUI）：**排除全部
  ``webview``/``gi``**（``collect_all("webview")`` 会把 ``edgechromium.py`` 内部
  import 的 ``clr_loader``/``pythonnet`` 带进来，必须改白名单，不用 collect_all）；
- 浏览器登录：**WebKitGTK 唯一路线**（不做 Qt 分支；源码安装走系统 ``python3-gi``）；
- 归档：sidecar 一律平铺（``archive_root=""``）；
- 资产命名：``webai2api-sidecar-{version}-linux-x64.zip`` /
  ``webai2api-desktop-{version}-linux-x64.zip``。

使用（仅在 Ubuntu runner，仓库根）::

    pyinstaller packaging/linux.spec --noconfirm --distpath dist --workpath build
"""
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - PyInstaller 注入

APP_NAME = "webai2api"
NEEDS_RUNNER = True

datas = [
    (str(ROOT / "webai2api" / "web" / "index.html"), "webai2api/web"),
    (str(ROOT / "webai2api" / "web" / "app.css"), "webai2api/web"),
    (str(ROOT / "webai2api" / "web" / "hyalite.js"), "webai2api/web"),
]
wasm = ROOT / "sha3_wasm_bg.wasm"
if wasm.exists():
    datas.append((str(wasm), "."))

# 白名单收集（不用 collect_all("webview")，避免把 clr_loader/pythonnet 带进来）
for pkg in ("uvicorn", "fastapi", "starlette", "anyio", "click", "h11", "websockets"):
    try:
        datas += collect_data_files(pkg)
    except Exception:  # noqa: BLE001
        pass

try:
    wt_datas, wt_bins, wt_hidden = collect_all("wasmtime")
    datas += wt_datas
except Exception:  # noqa: BLE001
    wt_bins, wt_hidden = [], []
datas += collect_data_files("deepseek_pow")

try:
    _cc_datas, _cc_bins, _cc_hidden = collect_all("curl_cffi")
    datas += _cc_datas
except Exception:  # noqa: BLE001
    _cc_hidden = []
    _cc_bins = []

hiddenimports = [
    "webai2api",
    "webai2api.transport",
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "socks",
    "sockshandler",
] + wt_hidden + _cc_hidden

# sidecar 不 import GUI：排除 webview / gi / tkinter 及 Windows 专用绑定
GUI_EXCLUDES = [
    "webview",
    "webview.platforms.edgechromium",
    "webview.platforms.cocoa",
    "webview.platforms.gtk",
    "webview.platforms.qt",
    "clr_loader",
    "pythonnet",
    "gi",
    "gi.repository",
    "PyQt5",
    "PyQt6",
    "PySide2",
    "PySide6",
    "tkinter",
]

a = Analysis(
    [str(ROOT / "run.py")],
    pathex=[str(ROOT)],
    binaries=wt_bins + _cc_bins,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=GUI_EXCLUDES + ["matplotlib", "numpy", "pandas", "playwright"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=APP_NAME,
)

# deb 元数据占位（§6.3 / D-6，Ubuntu 24.04；不实际打包，needs-runner）。
# 桌面 deb 依赖系统 python3 + python3-gi + gir1.2-webkit2-4.1；sidecar 无 GUI 依赖。
DEB_METADATA = {
    "Package": "webai2api",
    "Version": "0.0.0",  # 构建期替换为 webai2api.__version__
    "Section": "net",
    "Priority": "optional",
    "Architecture": "amd64",
    "Maintainer": "webai2api <noreply@localhost>",
    "Depends": "python3 (>= 3.12), python3-gi, gir1.2-webkit2-4.1",
    "Description": "webai2api desktop + sidecar (Ubuntu 24.04 only)",
    "Status": "needs-runner",
}

DESKTOP_ENTRY = (
    "[Desktop Entry]\n"
    "Type=Application\n"
    "Name=webai2api\n"
    "Exec=webai2api --background\n"
    "Icon=webai2api\n"
    "Terminal=false\n"
    "Categories=Network;Utility;\n"
)

# 资产命名（§6.3）：desktop/sidecar 两族前缀互不为前缀；sidecar 平铺。
LINUX_ASSET = {
    "platform_id": "linux-x64",
    "desktop_archive": "webai2api-desktop-{version}-linux-x64.zip",
    "sidecar_archive": "webai2api-sidecar-{version}-linux-x64.zip",
    "archive_root": "",
    "bin_name": "webai2api",
}
