"""开机自启：HKCU\\...\\Run 注册表项（无需管理员权限）。

统一入口：面板设置页、托盘菜单都走这里。

- Windows 用 HKCU Run（不需要管理员），命令带 --background 静默参数：
  开机只驻托盘、不弹浏览器。
- 兼容旧版：旧实现在「启动」文件夹放 webai2api.lnk（不带静默参数）；
  enable 时清掉旧快捷方式，is_enabled 同时认两种，disable 两种都清。
- 非 Windows / 无 winreg 时全部静默返回不可用，不抛异常。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "webai2api"
BACKGROUND_FLAG = "--background"


def _supported() -> bool:
    return os.name == "nt"


def _exe_command() -> str:
    """自启命令：打包后为 exe 路径；源码运行用 pythonw + run.py。"""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return f'"{exe}" {BACKGROUND_FLAG}'
    pyw = Path(sys.executable).with_name("pythonw.exe")
    python = str(pyw if pyw.exists() else sys.executable)
    script = Path(__file__).resolve().parent.parent / "run.py"
    return f'"{python}" "{script}" {BACKGROUND_FLAG}'


def _legacy_lnk() -> Path:
    startup = os.environ.get("APPDATA", "")
    return Path(startup) / r"Microsoft\Windows\Start Menu\Programs\Startup" / "webai2api.lnk"


def _legacy_enabled() -> bool:
    try:
        return _legacy_lnk().exists()
    except Exception:  # noqa: BLE001
        return False


def _registry_enabled() -> bool:
    if not _supported():
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, VALUE_NAME)
            return bool(value)
    except OSError:
        return False
    except Exception:  # noqa: BLE001
        return False


def is_enabled() -> bool:
    return _registry_enabled() or _legacy_enabled()


def enable() -> dict:
    if not _supported():
        return {"ok": False, "error": "仅 Windows 支持开机自启"}
    try:
        import winreg

        cmd = _exe_command()
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, cmd)
        # 迁移：清掉旧版启动文件夹快捷方式（否则开机仍会弹浏览器）
        try:
            lnk = _legacy_lnk()
            if lnk.exists():
                lnk.unlink()
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True, "command": cmd}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def disable() -> dict:
    if not _supported():
        return {"ok": False, "error": "仅 Windows 支持开机自启"}
    errs: list[str] = []
    try:
        import winreg

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, VALUE_NAME)
    except FileNotFoundError:
        pass
    except Exception as exc:  # noqa: BLE001
        errs.append(str(exc))
    try:
        lnk = _legacy_lnk()
        if lnk.exists():
            lnk.unlink()
    except Exception as exc:  # noqa: BLE001
        errs.append(str(exc))
    if errs:
        return {"ok": False, "error": "; ".join(errs)}
    return {"ok": True}


def toggle() -> dict:
    if is_enabled():
        return disable()
    return enable()
