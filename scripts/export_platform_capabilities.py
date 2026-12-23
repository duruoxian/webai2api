#!/usr/bin/env python3
"""导出/校验平台能力矩阵（设计书 §6.1 / §6.2）。

``PLATFORM_CAPABILITIES`` 是设计书 §6.1 目标矩阵的唯一源（``webai2api/platform/capabilities.py``）；
本脚本把它导出成**稳定 JSON**（键排序、固定缩进、末尾换行），供 CI 比对与文档引用。

用法（仓库根）::

    .venv-p0/Scripts/python.exe scripts/export_platform_capabilities.py --check
    .venv-p0/Scripts/python.exe scripts/export_platform_capabilities.py --check --baseline docs/refactor/platform-capabilities.json
    .venv-p0/Scripts/python.exe scripts/export_platform_capabilities.py --write docs/refactor/platform-capabilities.json

``--check``：
- 不抛异常、退出 0 输出稳定 JSON（stdout）；
- 若给 ``--baseline``：与基线文件逐字节比对，不一致退出 1；
- 无论是否给基线，都做内部一致性校验（三平台 × 全部能力键齐全、每格
  ``status ∈ {target, current}``、level ∈ {supported, degraded, unsupported}、
  §6.1.2 固定不变量），不通过退出 1。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Windows 管道默认 cp1252：输出中文会 UnicodeEncodeError。入口统一重配
# stdout/stderr 为 utf-8（errors=replace），保证 --check 在 cp1252 环境 exit 0。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass

from webai2api.platform import capabilities as caps  # noqa: E402

VALID_STATUS = ("target", "current")
VALID_LEVEL = ("supported", "degraded", "unsupported")


def validate(data: dict) -> list[str]:
    """内部一致性校验；返回问题列表（空=通过）。"""
    problems: list[str] = []
    if data.get("schema_version") != caps.SCHEMA_VERSION:
        problems.append(f"schema_version 应为 {caps.SCHEMA_VERSION}")
    platforms = data.get("platforms")
    if platforms != list(caps.PLATFORMS):
        problems.append(f"platforms 应为 {list(caps.PLATFORMS)}")
    keys = data.get("capabilities")
    if keys != list(caps.CAPABILITY_KEYS):
        problems.append("capabilities 键列表与 CAPABILITY_KEYS 不一致")
    for status in VALID_STATUS:
        table = data.get(status)
        if not isinstance(table, dict):
            problems.append(f"缺 {status} 表")
            continue
        for plat in caps.PLATFORMS:
            row = table.get(plat)
            if not isinstance(row, dict):
                problems.append(f"{status}.{plat} 缺失")
                continue
            for key in caps.CAPABILITY_KEYS:
                cell = row.get(key)
                if not isinstance(cell, dict):
                    problems.append(f"{status}.{plat}.{key} 缺失")
                    continue
                if cell.get("status") != status:
                    problems.append(f"{status}.{plat}.{key}.status={cell.get('status')!r}")
                if cell.get("level") not in VALID_LEVEL:
                    problems.append(f"{status}.{plat}.{key}.level={cell.get('level')!r}")
            extra = set(row) - set(caps.CAPABILITY_KEYS)
            if extra:
                problems.append(f"{status}.{plat} 多余能力键: {sorted(extra)}")
    # §6.1.2 固定不变量（Linux 三处一致：本节表、常量、§6.4）
    tgt = data.get("target", {})
    try:
        if tgt["linux"]["browser_egress"].get("modes") != ["system"]:
            problems.append("target.linux.browser_egress.modes 必须仅为 ['system']")
        if tgt["macos"]["browser_egress"].get("modes") != ["system"]:
            problems.append("target.macos.browser_egress.modes 必须仅为 ['system']")
        if sorted(tgt["windows"]["browser_egress"].get("modes") or []) != [
            "custom", "direct", "system"
        ]:
            problems.append("target.windows.browser_egress.modes 必须为 direct/system/custom")
        if tgt["macos"]["qwen_relay"].get("reason") != "no_persistent_profile":
            problems.append("target.macos.qwen_relay.reason 必须为 no_persistent_profile")
        if tgt["macos"]["profile_isolation"].get("level") != "degraded":
            problems.append("target.macos.profile_isolation 必须标 degraded（单账号/整库隔离）")
        if tgt["linux"]["browser_login"].get("level") != "supported":
            problems.append("target.linux.browser_login 应为 supported（WebKitGTK 唯一路线）")
        if tgt["linux"]["qwen_relay"].get("level") == "supported":
            problems.append("target.linux.qwen_relay 在 G-L1 通过前不得标 supported")
    except Exception as exc:  # noqa: BLE001
        problems.append(f"不变量检查异常: {exc}")
    return problems


def export_json() -> str:
    return caps.export_json()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="导出/校验平台能力矩阵（稳定 JSON）")
    ap.add_argument("--check", action="store_true",
                    help="校验一致性并输出稳定 JSON（默认行为）")
    ap.add_argument("--baseline", default="",
                    help="与基线文件逐字节比对（仅 --check）")
    ap.add_argument("--write", default="",
                    help="把稳定 JSON 写入指定路径")
    args = ap.parse_args(argv)

    text = export_json()
    if args.write:
        target = Path(args.write)
        if not target.is_absolute():
            target = ROOT / target
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote={target}", file=sys.stderr)
        return 0

    data = json.loads(text)
    problems = validate(data)
    if args.baseline:
        base = Path(args.baseline)
        if not base.is_absolute():
            base = ROOT / base
        try:
            expected = base.read_text(encoding="utf-8")
            if expected != text:
                problems.append(f"与基线 {args.baseline} 不一致")
        except OSError as exc:
            problems.append(f"基线不可读: {exc}")
    # 稳定输出：stdout 仅 JSON（便于 CI diff / 管道解析）
    sys.stdout.write(text)
    if problems:
        for p in problems:
            print(f"FAIL {p}", file=sys.stderr)
        print(f"platform_capabilities check=failed problems={len(problems)}",
              file=sys.stderr)
        return 1
    print("platform_capabilities check=ok", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
