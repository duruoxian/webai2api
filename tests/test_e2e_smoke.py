"""端到端可用性冒烟（pytest 封装）。

把 ``scripts/smoke_check.py`` 的 ``run_smoke()`` 封装成 pytest 用例：
真 app（bootstrap → ProviderRegistry → build_app）、临时 WAPI_DATA_DIR、
file 密钥后端、测试 internal-token；chat 链路用进程内假客户端，不打上游。

模块级 fixture 只跑一遍冒烟，6 条检查各自一条用例（哪条挂了 pytest 直接点名），
外加一条「脚本入口子进程退出码 0」的用例。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import smoke_check  # noqa: E402


@pytest.fixture(scope="module")
def smoke_report() -> smoke_check.SmokeReport:
    """跑一遍完整冒烟（echo=False，结果走断言消息而不是 stdout 刷屏）。"""
    return smoke_check.run_smoke(echo=False)


def _assert_check(report: smoke_check.SmokeReport, index: int) -> None:
    if report.fatal:
        pytest.fail(f"冒烟构建失败：{report.fatal}\n{report.render()}")
    hits = [c for c in report.checks if c.index == index]
    if not hits:
        pytest.fail(f"检查 {index} 没跑（前面的步骤失败）：\n{report.render()}")
    check = hits[0]
    if not check.ok:
        pytest.fail(f"{check.name} 失败：{check.detail}\n{report.render()}")


# ── 6 条检查逐条断言（对应验收清单 1..6）──────────────────


def test_health_ok(smoke_report):
    """1) GET /health 200，version 非空、status 字段存在。"""
    _assert_check(smoke_report, 1)


def test_admin_panel_and_static(smoke_report):
    """2) GET /admin 200 含 <title>webai2api</title>；静态资源 200。"""
    _assert_check(smoke_report, 2)


def test_state_masks_key_and_reveal_returns_plain(smoke_report):
    """3) /admin/api/state 的 key 是掩码；reveal 回完整明文。"""
    _assert_check(smoke_report, 3)


def test_models_endpoint_lists_models(smoke_report):
    """4) GET /v1/models 200 且模型清单至少一个。"""
    _assert_check(smoke_report, 4)


def test_chat_nonstream_and_stream_with_fake_upstream(smoke_report):
    """5) 假客户端下 chat 非流式 200 有 choices、流式 data: 帧以 [DONE] 结束。"""
    _assert_check(smoke_report, 5)


def test_temp_dir_cleanup(smoke_report):
    """6) 临时数据目录被清理干净。"""
    _assert_check(smoke_report, 6)


def test_all_checks_green(smoke_report):
    """总闸门：6/6 全 PASS（任何一条挂都会在这里再暴露一次整体输出）。"""
    assert smoke_report.passed, "冒烟未全绿：\n" + smoke_report.render()


def test_script_entrypoint_exit_zero():
    """发版按脚本入口跑（子进程）也必须退出码 0 且打印 SMOKE PASS。"""
    script = SCRIPTS / "smoke_check.py"
    assert script.exists(), f"缺冒烟脚本：{script}"
    proc = subprocess.run(
        [sys.executable, str(script)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
    assert proc.returncode == 0, (
        f"脚本退出码 {proc.returncode}\n"
        f"--- stdout ---\n{proc.stdout[-4000:]}\n"
        f"--- stderr ---\n{proc.stderr[-2000:]}"
    )
    assert "SMOKE PASS 6/6" in proc.stdout, proc.stdout[-2000:]
