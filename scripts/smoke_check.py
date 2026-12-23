#!/usr/bin/env python3
"""webai2api 端到端可用性冒烟（进程内起真 app；chat 链路不产生任何网络请求）。

用法（本仓库固定解释器）：
    ./.venv-p0/Scripts/python.exe scripts/smoke_check.py

退出码 0 = 6/6 检查全部通过（每条打印 PASS 行）；非 0 = 有检查失败（FAIL 行）。
``tests/test_e2e_smoke.py`` 用同一套 ``run_smoke()`` 封装成 pytest 用例。

构建路径是产品真实入口（与 ``python -m webai2api`` 同款链路，非测试简化版）：
    环境指向临时目录 → ``internal_token.resolve()`` → ``bootstrap.ensure_ready()``
    → ``ProviderRegistry(store, logger)`` → ``build_app(...)``。
（``create_default_app`` 只是这条链再加上后台健康检查线程；``build_app`` 是
产品自己的 app 工厂，能被冒烟拿到 registry 句柄，因此这里走 build_app。）

环境（全部临时/测试值，绝不碰本机正式数据目录）：
    WAPI_DATA_DIR       临时目录（结束时删除）
    WAPI_SECRET_BACKEND file（凭据加密的可移植后端）
    WAPI_INTERNAL_TOKEN  测试值

检查项：
    1) GET /health 200，version 非空、status 字段存在
    2) GET /admin 200 且含 <title>webai2api</title>；静态资源 app.css 200
    3) Store 建账号 + Key；GET /admin/api/state 的 key 是掩码；
       POST /admin/api/keys/{id}/reveal 回完整明文
    4) GET /v1/models 200 且模型清单至少一个
    5) registry/pool 里选中账号的客户端换成进程内假客户端后，
       POST /v1/chat/completions 非流式 200 有 choices；
       stream=true 收到 data: 帧且以 data: [DONE] 结束
    6) 临时目录清理干净

「不发网络」是可断言的：chat 用假客户端（方法纯本地造响应），账号凭证是
测试值，且本脚本走 build_app——产品自带的周期健康检查线程只在
``create_default_app`` 里启动，这里根本不启动。
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import sys
import tempfile
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

TOTAL_CHECKS = 6

# 模型清单端点：gateway.create_gateway_router 注册的路径（gateway.py:676）。
MODELS_PATH = "/v1/models"
SMOKE_MODEL = "deepseek-v4.1-flash"
SMOKE_PROVIDER = "deepseek"
SMOKE_ACCOUNT_NAME = "冒烟测试账号"
SMOKE_KEY_NAME = "冒烟Key"
TEST_AUTH_TOKEN = "smoke-test-auth-token"
INTERNAL_TOKEN = "smoke-internal-token"
FAKE_REPLY = "冒烟通过"


@dataclass
class CheckResult:
    index: int
    name: str
    ok: bool
    detail: str = ""


@dataclass
class SmokeReport:
    """冒烟报告：每条检查的 PASS/FAIL 与说明；pytest 侧只看 ``passed``。"""

    workdir: Path
    checks: list[CheckResult] = field(default_factory=list)
    fatal: str = ""

    @property
    def passed(self) -> bool:
        return (
            not self.fatal
            and len(self.checks) == TOTAL_CHECKS
            and all(c.ok for c in self.checks)
        )

    def record(self, index: int, name: str, ok: bool, detail: str = "") -> CheckResult:
        res = CheckResult(index=index, name=name, ok=ok, detail=detail)
        self.checks.append(res)
        return res

    def lines(self) -> list[str]:
        by_index = {c.index: c for c in self.checks}
        out: list[str] = []
        if self.fatal:
            out.append(f"FAIL 构建 —— {self.fatal}")
        for i in range(1, TOTAL_CHECKS + 1):
            c = by_index.get(i)
            if c is None:
                out.append(f"FAIL {i}/{TOTAL_CHECKS} （未执行）")
            else:
                tail = f" —— {c.detail}" if c.detail else ""
                out.append(f"{'PASS' if c.ok else 'FAIL'} {i}/{TOTAL_CHECKS} {c.name}{tail}")
        ok_count = sum(1 for c in self.checks if c.ok)
        out.append(f"SMOKE {'PASS' if self.passed else 'FAIL'} {ok_count}/{TOTAL_CHECKS}")
        return out

    def render(self) -> str:
        return "\n".join(self.lines())


class _QueueStub:
    """DeepSeek 池选号会读 ``client.request_queue.pending()``（pool.py:308），
    假客户端按真客户端形状给个「队列空」的桩。"""

    def pending(self) -> int:
        return 0


class FakeUpstream:
    """进程内假上游客户端：只回本地造的响应，一个网络请求都不发。"""

    def __init__(self, text: str = FAKE_REPLY) -> None:
        self.text = text
        self.calls = 0
        self.stream_calls = 0
        self.seen_models: list[str] = []
        self.request_queue = _QueueStub()

    def chat_completion(self, payload: dict) -> dict:
        self.calls += 1
        self.seen_models.append(str(payload.get("model") or ""))
        return {
            "id": "chatcmpl-smoke",
            "object": "chat.completion",
            "model": str(payload.get("model") or SMOKE_MODEL),
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": self.text},
                }
            ],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        }

    def stream_chat_completion(self, payload: dict):
        self.stream_calls += 1
        self.seen_models.append(str(payload.get("model") or ""))
        for piece in self.text:
            yield "data: " + json.dumps(
                {
                    "id": "chatcmpl-smoke",
                    "object": "chat.completion.chunk",
                    "model": str(payload.get("model") or SMOKE_MODEL),
                    "choices": [
                        {"index": 0, "delta": {"content": piece}, "finish_reason": None}
                    ],
                },
                ensure_ascii=False,
            ) + "\n\n"
        yield "data: " + json.dumps(
            {
                "id": "chatcmpl-smoke",
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            },
            ensure_ascii=False,
        ) + "\n\n"
        yield "data: [DONE]\n\n"

    def close(self) -> None:
        """与真客户端同形状，便于复用 dispose_client。"""
        return None


def _is_masked(value: str) -> bool:
    """面板掩码口径（admin_api._mask_key）：长值 ``首8…末4``，短值 ``(len=N)``。"""
    v = str(value or "")
    return "…" in v or v.startswith("(len=")


def _configure_env(workdir: Path) -> dict[str, str | None]:
    keys = ("WAPI_DATA_DIR", "WAPI_SECRET_BACKEND", "WAPI_INTERNAL_TOKEN",
            "WEBAI2API_EDITION")
    saved = {k: os.environ.get(k) for k in keys}
    os.environ["WAPI_DATA_DIR"] = str(workdir)
    os.environ["WAPI_SECRET_BACKEND"] = "file"
    os.environ["WAPI_INTERNAL_TOKEN"] = INTERNAL_TOKEN
    os.environ.setdefault("WEBAI2API_EDITION", "pro")
    return saved


def _restore_env(saved: dict[str, str | None]) -> None:
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _build_app():
    """真实构建链路：token → bootstrap → registry → build_app。"""
    from fastapi.testclient import TestClient

    from webai2api import bootstrap
    from webai2api.app import build_app
    from webai2api.internal_token import resolve as resolve_internal_token
    from webai2api.paths import default_wasm_path
    from webai2api.platform import secrets as secrets_mod
    from webai2api.providers import ProviderRegistry
    from webai2api.store import Store

    # pytest 同进程内可能残留上一个数据目录的单例/密钥缓存，先清干净
    bootstrap.reset_for_tests()
    secrets_mod.reset_cache()

    token = resolve_internal_token()
    store = bootstrap.ensure_ready()
    # create_default_app 的同款一步：首次运行把默认 wasm 路径写进设置
    if not store.get_setting("deepseek_wasm_path", ""):
        store.set_setting("deepseek_wasm_path", default_wasm_path())
    logger = logging.getLogger("webai2api.smoke")
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s | %(message)s"
    )
    registry = ProviderRegistry(store, logger)
    app = build_app(store, registry, logger, internal_token=token)
    assert isinstance(store, Store)
    client = TestClient(
        app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000)
    )
    return store, registry, client, token


def _install_fake_upstream(
    registry, model: str, fake: FakeUpstream
) -> tuple[int, list[str]]:
    """把 registry/pool 里**选中账号**的客户端换成假客户端（进程内替换）。"""
    from webai2api.adapters.base import dispose_client

    pool = registry.pool_for_model(model)
    clients = getattr(pool, "_clients", None)
    if not isinstance(clients, dict) or not clients:
        raise AssertionError(
            f"账号池 {type(pool).__name__} 里没有可替换的客户端（账号没进池？）"
        )
    lock = getattr(pool, "_lock", None)
    names: list[str] = []
    with (lock if lock is not None else contextlib.nullcontext()):
        for ac in clients.values():
            old = ac.client
            ac.client = fake
            with contextlib.suppress(Exception):
                dispose_client(old)
            names.append(str(ac.account.get("name") or ac.account.get("id") or "?"))
    return len(names), names


def _rmtree(path: Path, attempts: int = 8) -> bool:
    for _ in range(attempts):
        if not path.exists():
            return True
        try:
            shutil.rmtree(path)
        except OSError:
            time.sleep(0.25)
    return not path.exists()


def _check_health(client) -> tuple[bool, str]:
    r = client.get("/health")
    if r.status_code != 200:
        return False, f"/health 状态码 {r.status_code}: {r.text[:200]}"
    body = r.json()
    version = str(body.get("version") or "")
    if not version:
        return False, "version 为空"
    if "status" not in body:
        return False, f"缺 status 字段：{sorted(body)}"
    return True, f"version={version} status={body['status']}"


def _check_admin_panel(client) -> tuple[bool, str]:
    r = client.get("/admin")
    if r.status_code != 200:
        return False, f"/admin 状态码 {r.status_code}"
    if "<title>webai2api</title>" not in r.text:
        return False, "面板 HTML 里没有 <title>webai2api</title>"
    r2 = client.get("/admin/static/app.css")
    if r2.status_code != 200:
        return False, f"/admin/static/app.css 状态码 {r2.status_code}"
    if not r2.content:
        return False, "/admin/static/app.css 响应体为空"
    return True, f"/admin 200 且含标题；app.css 200（{len(r2.content)} 字节）"


def _check_state_mask_and_reveal(store, client, key_row: dict) -> tuple[bool, str]:
    r = client.get("/admin/api/state")
    if r.status_code != 200:
        return False, f"/admin/api/state 状态码 {r.status_code}: {r.text[:200]}"
    keys = r.json().get("keys") or []
    if not keys:
        return False, "state.keys 为空（Key 没进面板清单）"
    first = keys[0]
    if not _is_masked(str(first.get("key") or "")):
        return False, f"keys[0].key 不是掩码：{str(first.get('key'))[:24]!r}"
    entry = next((k for k in keys if k.get("id") == key_row["id"]), None)
    if entry is None:
        return False, "新建的 Key 不在 state.keys 里"
    plain = str(key_row["key"])
    if entry.get("key") == plain:
        return False, "state 里回的是明文 Key"
    if not _is_masked(str(entry.get("key") or "")):
        return False, f"新建 Key 的掩码形态不对：{entry.get('key')!r}"
    if entry.get("key_masked") is not True:
        return False, "新建 Key 缺 key_masked=True 标记"
    rv = client.post(f"/admin/api/keys/{key_row['id']}/reveal")
    if rv.status_code != 200:
        return False, f"reveal 状态码 {rv.status_code}: {rv.text[:200]}"
    got = rv.json()
    if got.get("ok") is not True or got.get("key") != plain:
        return False, (
            f"reveal 没回完整 key：ok={got.get('ok')} "
            f"key_prefix={str(got.get('key'))[:12]!r}"
        )
    return True, f"keys[0] 掩码={first['key']!r}；reveal 明文长度={len(plain)} 与建库值一致"


def _check_models(client, api_key: str) -> tuple[bool, str]:
    r = client.get(MODELS_PATH, headers={"Authorization": f"Bearer {api_key}"})
    if r.status_code != 200:
        return False, f"{MODELS_PATH} 状态码 {r.status_code}: {r.text[:200]}"
    body = r.json()
    data = body.get("data") or []
    if not data:
        return False, f"模型清单为空：{body}"
    ids = [str(m.get("id") or "") for m in data]
    return True, f"models={len(ids)}（首个 {ids[0]!r}，object={body.get('object')!r}）"


def _check_chat(registry, client, api_key: str) -> tuple[bool, str]:
    # 账号已进库：刷新池后把池里选中账号的客户端换成假客户端（不发网络）
    registry.refresh()
    fake = FakeUpstream()
    replaced, names = _install_fake_upstream(registry, SMOKE_MODEL, fake)

    r = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": SMOKE_MODEL,
            "stream": False,
            "messages": [{"role": "user", "content": "冒烟：回一句话"}],
        },
    )
    if r.status_code != 200:
        return False, f"非流式状态码 {r.status_code}: {r.text[:200]}"
    body = r.json()
    choices = body.get("choices") or []
    if not choices:
        return False, f"非流式响应没有 choices：{body}"
    content = str((choices[0].get("message") or {}).get("content") or "")
    if content != FAKE_REPLY:
        return False, f"非流式内容不是假客户端的回复：{content!r}"
    if fake.calls != 1:
        return False, f"假客户端非流式调用次数 {fake.calls}（应为 1）"

    r2 = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": SMOKE_MODEL,
            "stream": True,
            "messages": [{"role": "user", "content": "冒烟：流式回一句话"}],
        },
    )
    if r2.status_code != 200:
        return False, f"流式状态码 {r2.status_code}: {r2.text[:200]}"
    text = r2.text
    frames = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("data:")]
    if not frames:
        return False, f"流式响应没有 data: 帧：{text[:200]!r}"
    if frames[-1] != "data: [DONE]":
        return False, f"流式响应未以 data: [DONE] 结束：末帧={frames[-1]!r}"
    pieces: list[str] = []
    for frame in frames:
        payload = frame[len("data:"):].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            obj = json.loads(payload)
        except Exception:
            return False, f"data: 帧不是合法 JSON：{frame[:120]!r}"
        for ch in obj.get("choices") or []:
            piece = (ch.get("delta") or {}).get("content")
            if piece:
                pieces.append(str(piece))
    if "".join(pieces) != FAKE_REPLY:
        return False, f"流式正文={''.join(pieces)!r}（应为 {FAKE_REPLY!r}）"
    if fake.stream_calls != 1:
        return False, f"假客户端流式调用次数 {fake.stream_calls}（应为 1）"
    return True, (
        f"池内替换 {replaced} 个账号 {names}；非流式 choices[0].content 命中；"
        f"流式 {len(frames)} 帧、末帧 [DONE]、正文命中"
    )


def run_smoke(*, workdir: Path | None = None, echo: bool = True) -> SmokeReport:
    """跑完整冒烟并返回报告（pytest 侧断言 ``report.passed``）。"""
    tmp = (
        Path(workdir)
        if workdir is not None
        else Path(tempfile.mkdtemp(prefix="webai2api-smoke-"))
    )
    report = SmokeReport(workdir=tmp)
    saved_env = _configure_env(tmp)
    store = None
    client = None
    registry = None

    def emit(line: str) -> None:
        if echo and line:
            print(line, flush=True)

    emit(f"SMOKE 数据目录: {tmp}")
    try:
        try:
            store, registry, client, token = _build_app()
        except Exception as exc:  # noqa: BLE001
            report.fatal = f"应用构建失败 {type(exc).__name__}: {exc}"
            emit(report.lines()[0])
            if os.environ.get("SMOKE_TRACEBACK"):
                traceback.print_exc()
            return report

        _guard_call(report, emit, 1, "GET /health 200（version 非空 + status 存在）",
                    lambda: _check_health(client))
        _guard_call(report, emit, 2, "GET /admin 200 含 <title>webai2api</title> + app.css 200",
                    lambda: _check_admin_panel(client))

        # 「用 Store 建一个 Key 和一个测试账号」——真实 Store（bootstrap 返回）
        try:
            account = store.add_account(
                SMOKE_PROVIDER, SMOKE_ACCOUNT_NAME, {"auth_token": TEST_AUTH_TOKEN}
            )
            key_row = store.add_key(SMOKE_KEY_NAME)
            setup_ok = True
            setup_detail = f"账号 {account['id']}、Key {key_row['id']} 已建"
        except Exception as exc:  # noqa: BLE001
            setup_ok = False
            setup_detail = f"建账号/Key 失败 {type(exc).__name__}: {exc}"
            key_row = {}

        if setup_ok:
            _guard_call(
                report, emit, 3, "state Key 掩码 + reveal 明文",
                lambda: _check_state_mask_and_reveal(store, client, key_row),
            )
            _guard_call(
                report, emit, 4, f"GET {MODELS_PATH} 模型清单",
                lambda: _check_models(client, key_row["key"]),
            )
            _guard_call(
                report, emit, 5, "chat 非流式 200 + 流式 data:/[DONE]（假客户端）",
                lambda: _check_chat(registry, client, key_row["key"]),
            )
        else:
            for idx, name in (
                (3, "state Key 掩码 + reveal 明文"),
                (4, f"GET {MODELS_PATH} 模型清单"),
                (5, "chat 非流式 200 + 流式 data:/[DONE]（假客户端）"),
            ):
                res = report.record(idx, name, False, setup_detail)
                emit(f"FAIL {res.index}/{TOTAL_CHECKS} {res.name} —— {res.detail}")
        return report
    finally:
        cleanup_detail = []
        try:
            if store is not None:
                store.close()
        except Exception as exc:  # noqa: BLE001
            cleanup_detail.append(f"关闭 Store 失败 {type(exc).__name__}: {exc}")
        try:
            from webai2api import bootstrap

            bootstrap.reset_for_tests()
        except Exception as exc:  # noqa: BLE001
            cleanup_detail.append(f"reset_for_tests 失败 {type(exc).__name__}: {exc}")
        try:
            from webai2api.platform import secrets as secrets_mod

            secrets_mod.reset_cache()
        except Exception:  # noqa: BLE001
            pass
        removed = _rmtree(tmp)
        if not removed:
            cleanup_detail.append("临时目录仍有残留（有句柄未释放）")
        res = report.record(
            6, "临时目录清理",
            removed and not cleanup_detail,
            "；".join(cleanup_detail) or f"已删除 {tmp}",
        )
        emit(f"{'PASS' if res.ok else 'FAIL'} {res.index}/{TOTAL_CHECKS} {res.name} —— {res.detail}")
        emit(report.lines()[-1])
        _restore_env(saved_env)


def _guard_call(report: SmokeReport, emit, index: int, name: str, fn) -> CheckResult:
    """跑一条检查并记录（异常也记成 FAIL，不打断后续检查与清理）。"""
    try:
        ok, detail = fn()
    except Exception as exc:  # noqa: BLE001
        ok, detail = False, f"异常 {type(exc).__name__}: {exc}"
        if os.environ.get("SMOKE_TRACEBACK"):
            traceback.print_exc()
    res = report.record(index, name, ok, detail)
    emit(f"{'PASS' if res.ok else 'FAIL'} {res.index}/{TOTAL_CHECKS} {res.name} —— {res.detail}")
    return res


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.reconfigure(encoding="utf-8", errors="replace")
    report = run_smoke()
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
