# webai2api × Magpie 插件化 实施计划（M0 + M1）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 交付一个可安装的 Magpie 供应商插件：五个网页版平台（DeepSeek / 智谱 / Kimi / 千问 / CanTrustAI）在 Magpie 中自动出现、可登录、可对话、有用量，且不需要独立启动 webai2api、不保留任何面板。

**Architecture:** 薄插件壳（零依赖 ESM，Magpie 的 OpenCode v1 hooks）+ Python 内核 sidecar（`--headless`，只监听 127.0.0.1，新增 `/internal/*` 内部接口）。插件负责供应商声明、登录编排、请求转发、用量上报与 sidecar 生命周期；所有 UI 都复用 Magpie 原生供应商页/账号卡片，插件不含任何前端资源。

**Tech Stack:** JavaScript ESM（运行时 Magpie 内置 Bun；开发期用本机 Node 24 的 `node --test`）；Python 3.12 + FastAPI + pytest（复用现有 `.venv`）；SQLite（现有 store）。

**Spec:** `docs/superpowers/specs/2026-12-02-magpie-plugin-design.md`

## Global Constraints

- **不新增任何自建 UI**：没有 `magpie.page`、没有 `magpie.panels`、没有前端资源；登录/账号/模型/用量全部用 Magpie 原生界面。
- 供应商 id 一律 `webai-` 前缀：`webai-deepseek`、`webai-glm`、`webai-kimi`、`webai-qwen`、`webai-cantrust`。
- 插件包名 `magpie-webai2api`，目录 `plugin/`；**运行时零 npm 依赖**（只用标准 ESM 与 `fetch`）。
- sidecar 只绑定 `127.0.0.1`；内部 token 随机生成，经环境变量 `WAPI_INTERNAL_TOKEN` 传给 Python，**不得出现在命令行参数、日志或用户可见输出里**。
- Python 现有 865 项测试基线不得回退；新增接口必须有单测。
- 只在分支 `feat/magpie-plugin` 开发；不提前打 tag/发版。
- Windows 优先：路径用 `path.join`，命令用参数数组，不硬编码 `/tmp`。
- 所有 Magpie 侧测试在隔离 HOME 里跑（`HOME=$(mktemp -d)` + `MAGPIE_ADDR=127.0.0.1:3499`），不得碰用户真实 Magpie 配置。

## Review Focus

1. **sidecar 已在跑但 token 文件丢失/不匹配**：插件不得反复重启，也不得把请求发到无鉴权实例；应重新协商 token 或在失败时降级为静态模型列表。
2. **Magpie 宿主重启时 sidecar 仍在跑**：不得启动第二个实例；端口被占时先探测是否为本项目实例。
3. **中文/空格/临时目录路径**：启动命令必须用参数数组传递，不能拼接 shell 字符串。
4. **网页登录窗口被用户关闭或超时**：`callback` 必须返回失败并清理占位账号，不能永久挂起或把占位账号暴露为可用。
5. **内部 token 泄漏**：不得出现在进程列表、日志、错误消息、`plugin-providers.json` 缓存里。

---

## 文件结构

```
plugin/
  package.json              # name/type/main/scripts，magpie 元数据
  index.mjs                 # 五个插件导出（每个平台一个）+ _internal 测试出口
  src/
    providers.mjs           # 平台定义、模型元数据、config 声明
    sidecar.mjs             # ensureSidecar：健康检查、token、spawn、端口
    http.mjs                # sidecarFetch：统一加 Authorization/x-account-id
    auth.mjs                # api/oauth method、loader、usage、actions
  test/
    plugin.test.mjs         # 钩子形状与转发
    sidecar.test.mjs        # 生命周期
    auth.test.mjs           # 登录编排与用量映射
  scripts/
    sandbox-smoke.sh        # 隔离 HOME 的 Magpie 端到端冒烟
  README.md                 # 安装/登录/排障（面向用户）
webai2api/
  internal_api.py           # 新增 /internal/* 路由
  app.py                    # 修改：headless 开关、内部 key、路由装配
  store.py                  # 修改：ensure_internal_key
  login.py                  # 修改：cancel(acc_id)
run.py                      # 修改：--headless / --port / WAPI_INTERNAL_TOKEN
tests/
  test_headless_mode.py     # 新增
  test_internal_api.py      # 新增
  test_internal_login.py    # 新增
```

---

### Task 1: 插件骨架 + 单供应商转发（M0 spike）

**Files:**
- Create: `plugin/package.json`
- Create: `plugin/src/providers.mjs`
- Create: `plugin/src/http.mjs`
- Create: `plugin/index.mjs`
- Create: `plugin/test/plugin.test.mjs`

**Interfaces:**
- Produces:
  - `PLATFORMS: Record<string, {id, name, platform, models}>`（`src/providers.mjs`）
  - `providerConfigEntries(): Record<string, ProviderConfig>`（同上）
  - `sidecarFetch({ baseUrl, token, path, method = "GET", body, headers = {}, account, fetchImpl = fetch, signal }): Promise<Response>`（`src/http.mjs`）
  - `WebAI2APIDeepSeek(input, options): Promise<{ config, auth, provider }>`（`index.mjs`）
  - `_internal` 对象，暴露 `makeHooks(platform, input, options)` 供测试

- [ ] **Step 1: 写失败测试**

`plugin/test/plugin.test.mjs`：

```js
import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { WebAI2APIDeepSeek } from "../index.mjs";

function fakeInput() {
  return {
    directory: mkdtempSync(path.join(tmpdir(), "webai2api-plugin-")),
    $: async () => ({ exitCode: 0 }),
    client: { app: { log: () => {} } },
  };
}

test("config 声明 webai-deepseek 供应商与静态模型", async () => {
  const hooks = await WebAI2APIDeepSeek(fakeInput(), {
    baseUrl: "http://127.0.0.1:8800",
    token: "test-token",
  });
  const cfg = { provider: {} };
  await hooks.config(cfg);
  const p = cfg.provider["webai-deepseek"];
  assert.equal(p.npm, "@ai-sdk/openai-compatible");
  assert.ok(p.models["deepseek-chat"]);
  assert.equal(p.models["deepseek-chat"].tool_call, true);
});

test("loader 带上内部 token 与账号固定头", async () => {
  const seen = {};
  const hooks = await WebAI2APIDeepSeek(fakeInput(), {
    baseUrl: "http://127.0.0.1:8800",
    token: "test-token",
    fetchImpl: async (url, init) => {
      seen.url = String(url);
      seen.headers = new Headers(init.headers);
      return new Response("{}", { status: 200 });
    },
  });
  const loaded = await hooks.auth.loader(async () => ({ type: "oauth", access: "acc-1" }));
  await loaded.fetch("http://placeholder/v1/chat/completions", { method: "POST", body: "{}" });
  assert.equal(seen.url, "http://127.0.0.1:8800/v1/chat/completions");
  assert.equal(seen.headers.get("authorization"), "Bearer test-token");
  assert.equal(seen.headers.get("x-account-id"), "acc-1");
});

test("provider.models 失败时回退静态列表", async () => {
  const hooks = await WebAI2APIDeepSeek(fakeInput(), {
    baseUrl: "http://127.0.0.1:8800",
    token: "test-token",
    fetchImpl: async () => { throw new Error("offline"); },
  });
  const models = await hooks.provider.models({ models: hooks.provider.models });
  assert.ok(models["deepseek-chat"]);
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd plugin && node --test test/plugin.test.mjs`
Expected: FAIL（`Cannot find module '../index.mjs'`）

- [ ] **Step 3: 实现最小插件**

`plugin/package.json`：

```json
{
  "name": "magpie-webai2api",
  "version": "0.1.0",
  "description": "Magpie provider plugin backed by webai2api",
  "type": "module",
  "main": "./index.mjs",
  "files": ["index.mjs", "src", "README.md"],
  "scripts": { "test": "node --test test/" },
  "keywords": ["opencode", "opencode-plugin", "magpie", "webai2api"],
  "license": "MIT"
}
```

`plugin/src/providers.mjs`：导出 `PLATFORMS` 与 `providerConfigEntries()`。本期只填 DeepSeek 的完整元数据（`deepseek-chat` context 1000000/output 384000/tool_call true；`deepseek-reasoner` reasoning true），其余平台先留 id/name/空 models，Task 6 补齐。

`plugin/src/http.mjs`：`sidecarFetch` 拼接 `baseUrl + path`，设置 `authorization: Bearer <token>`，`account` 存在时加 `x-account-id`，其余头原样透传，返回底层 `Response`。

`plugin/index.mjs`：导出 `WebAI2APIDeepSeek = (input, options) => makeHooks("deepseek", input, options)`；`makeHooks` 返回 `{ config, auth, provider }`。`auth` 用 `api` method 占位（Task 7 换正式实现），`loader` 调 `sidecarFetch`。`provider.models(provider, {auth})` 调 `/v1/models` 并按 id 过滤，异常时返回静态 `PLATFORMS[platform].models`。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd plugin && node --test test/plugin.test.mjs`
Expected: PASS（3 tests）

- [ ] **Step 5: 提交**

```bash
git add plugin/
git commit -m "feat(plugin): Magpie 插件骨架与 DeepSeek 供应商转发（M0）"
```

---

### Task 2: sidecar 生命周期（启动/复用/端口/token）

**Files:**
- Create: `plugin/src/sidecar.mjs`
- Create: `plugin/test/sidecar.test.mjs`
- Modify: `plugin/index.mjs`

**Interfaces:**
- Produces: `ensureSidecar({ $, directory, options = {}, fetchImpl = fetch, spawnImpl = null, log = () => {} }): Promise<{ baseUrl, token }>`
  - `options`: `{ port?: number, token?: string, command?: string[] }`
  - 默认端口 `18321`；token 缺失时生成并写入 `<directory>/webai2api/internal-token`
  - `spawnImpl(cmd: string[], env: Record<string,string>)` 仅测试注入；默认用 `$` 启动

- [ ] **Step 1: 写失败测试**

`plugin/test/sidecar.test.mjs`：

```js
import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { ensureSidecar } from "../src/sidecar.mjs";

const dir = () => mkdtempSync(path.join(tmpdir(), "webai2api-side-"));

test("健康检查通过时复用，不 spawn", async () => {
  let spawned = 0;
  const r = await ensureSidecar({
    directory: dir(),
    options: { port: 18321, token: "t" },
    fetchImpl: async () => new Response('{"status":"ok"}', { status: 200 }),
    spawnImpl: () => { spawned += 1; return { pid: 1 }; },
  });
  assert.equal(r.baseUrl, "http://127.0.0.1:18321");
  assert.equal(r.token, "t");
  assert.equal(spawned, 0);
});

test("不健康时启动 sidecar，并等待健康", async () => {
  let spawned = 0;
  let healthy = false;
  const r = await ensureSidecar({
    directory: dir(),
    options: { port: 18322, token: "t" },
    fetchImpl: async () => healthy
      ? new Response('{"status":"ok"}', { status: 200 })
      : new Response("", { status: 503 }),
    spawnImpl: (cmd, env) => {
      spawned += 1;
      assert.ok(cmd.includes("--headless"));
      assert.equal(env.WAPI_INTERNAL_TOKEN, "t");
      healthy = true;
      return { pid: 2 };
    },
  });
  assert.equal(spawned, 1);
  assert.equal(r.baseUrl, "http://127.0.0.1:18322");
});

test("token 落盘且跨调用复用", async () => {
  const d = dir();
  const first = await ensureSidecar({
    directory: d,
    options: { port: 18323 },
    fetchImpl: async () => new Response('{"status":"ok"}', { status: 200 }),
    spawnImpl: () => ({ pid: 3 }),
  });
  const saved = readFileSync(path.join(d, "webai2api", "internal-token"), "utf8").trim();
  assert.equal(saved, first.token);
  const second = await ensureSidecar({
    directory: d,
    options: { port: 18323 },
    fetchImpl: async () => new Response('{"status":"ok"}', { status: 200 }),
    spawnImpl: () => ({ pid: 4 }),
  });
  assert.equal(second.token, first.token);
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd plugin && node --test test/sidecar.test.mjs`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现 `ensureSidecar`**

要点：
1. `baseUrl = http://127.0.0.1:${port}`；token 优先级 `options.token` → 文件 → `crypto.randomUUID()`。
2. `GET {baseUrl}/health`，`fetchImpl` 2xx 即视为已运行；否则启动。
3. 启动命令默认 `["webai2api", "--headless", "--port", String(port)]`；环境变量 `WAPI_INTERNAL_TOKEN=token`；默认用 `$` 的 tagged template 调用，**参数数组逐项传入**。
4. 启动后每 250ms 探测 `/health`，最多 15s；超时抛 `Error("sidecar 启动超时")`。
5. 写 token 文件前 `mkdir -p <directory>/webai2api`。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd plugin && node --test test/sidecar.test.mjs`
Expected: PASS（3 tests）

- [ ] **Step 5: 接入 `index.mjs`**

`makeHooks` 改为惰性：首次需要 sidecar 时调 `ensureSidecar`，失败则记日志并在 `provider.models` 返回静态列表；`options.baseUrl` 存在时跳过 `ensureSidecar`（测试与高级用户逃生门）。

- [ ] **Step 6: 运行全部插件测试并提交**

Run: `cd plugin && node --test test/`
Expected: 6 tests PASS

```bash
git add plugin/
git commit -m "feat(plugin): sidecar 生命周期与内部 token 管理"
```

---

### Task 3: Python `--headless` + 内部 key

**Files:**
- Modify: `webai2api/app.py`
- Modify: `webai2api/store.py`
- Modify: `run.py`
- Test: `tests/test_headless_mode.py`

**Interfaces:**
- `Store.ensure_internal_key(value: str, name: str = "magpie-plugin") -> dict`
- `build_app(store, registry, logger, *, headless: bool = False, internal_token: str = "") -> FastAPI`
- `create_default_app(*, headless: bool = False, internal_token: str = "") -> FastAPI`
- `run.py` 识别 `--headless`、`--port N`；读取环境变量 `WAPI_INTERNAL_TOKEN`

- [ ] **Step 1: 写失败测试**

`tests/test_headless_mode.py`：

```python
from __future__ import annotations

import logging
from pathlib import Path

from fastapi.testclient import TestClient

from webai2api.app import build_app
from webai2api.providers import ProviderRegistry
from webai2api.store import Store

TOKEN = "test-internal-token"


def _client(tmp_path: Path, headless: bool = True) -> tuple[Store, TestClient]:
    store = Store(tmp_path / "data" / "webai2api.db")
    logger = logging.getLogger("webai2api.test.headless")
    registry = ProviderRegistry(store, logger)
    app = build_app(store, registry, logger, headless=headless, internal_token=TOKEN)
    return store, TestClient(
        app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000)
    )


def test_headless_hides_admin_panel(tmp_path):
    _, client = _client(tmp_path)
    assert client.get("/admin").status_code == 404
    assert client.get("/admin/static/index.html").status_code == 404


def test_headless_keeps_gateway_and_health(tmp_path):
    _, client = _client(tmp_path)
    assert client.get("/health").status_code == 200
    r = client.get("/v1/models", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200


def test_internal_key_rejects_wrong_token(tmp_path):
    _, client = _client(tmp_path)
    r = client.get("/v1/models", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401


def test_ensure_internal_key_is_idempotent(tmp_path):
    store = Store(tmp_path / "data" / "webai2api.db")
    a = store.ensure_internal_key(TOKEN)
    b = store.ensure_internal_key(TOKEN)
    assert a["id"] == b["id"]
    assert store.find_key(TOKEN)["name"] == "magpie-plugin"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/Scripts/python.exe -m pytest tests/test_headless_mode.py -q`
Expected: FAIL（`build_app` 不接受 `headless`）

- [ ] **Step 3: 实现**

1. `Store.ensure_internal_key`：`find_key(value)` 命中就返回；否则 `add_key(name, key=value)`。
2. `build_app` 新增关键字参数；`internal_token` 非空时 `store.ensure_internal_key(internal_token)` 并 `include_router(create_internal_router(...))`（Task 4 实现；本任务可先只建 key + 不挂路由，测试只要求 `/v1/models` 通过）。`headless=True` 时跳过 `create_admin_router`、`/admin` 路由与 `app.mount("/admin/static")`。
3. `create_default_app(headless=False, internal_token="")` 透传。
4. `run.py`：在 `main()` 解析 `--headless`、`--port`（`sys.argv` 扫描，与现有 `--background` 风格一致）；`--headless` 时不启动托盘、不 `webbrowser.open`，uvicorn 跑主线程；`internal_token = os.environ.get("WAPI_INTERNAL_TOKEN", "")`。

- [ ] **Step 4: 运行测试确认通过**

Run: `.venv/Scripts/python.exe -m pytest tests/test_headless_mode.py -q`
Expected: PASS（4 tests）

- [ ] **Step 5: 回归**

Run: `.venv/Scripts/python.exe -m pytest -q`
Expected: 865+ passed（允许已知 flaky：`test_gwfix_1102` 两个 relay 用例单独跑）

- [ ] **Step 6: 提交**

```bash
git add webai2api/app.py webai2api/store.py run.py tests/test_headless_mode.py
git commit -m "feat(sidecar): headless 模式与内部 key"
```

---

### Task 4: `/internal/*` 账号与用量接口

**Files:**
- Create: `webai2api/internal_api.py`
- Modify: `webai2api/app.py`（挂路由）
- Create: `tests/test_internal_api.py`

**Interfaces:**
- `create_internal_router(store, registry, login_mgr, logger, token: str) -> APIRouter`
- `GET /internal/accounts?platform=<id>` → `{ok, accounts: [{id, provider, name, enabled, health, today_requests}]}`
- `GET /internal/usage?account=<id>` → `{ok, usage: {plan?, balance?, windows: [...]}}`
- 所有 `/internal/*` 必须校验 `Authorization: Bearer <token>`（常量时间比较）；缺失/错误 → 401

- [ ] **Step 1: 写失败测试**

`tests/test_internal_api.py`：用 `build_app(..., headless=True, internal_token=TOKEN)` 构造，先 `store.add_account("deepseek", "测试号", {}, "")`，再断言：

```python
def test_accounts_require_token(tmp_path):
    _, client = _client(tmp_path)
    assert client.get("/internal/accounts").status_code == 401

def test_accounts_list_has_no_secrets(tmp_path):
    store, client = _client(tmp_path)
    store.add_account("deepseek", "测试号", {"auth_token": "secret"}, "")
    data = client.get("/internal/accounts", headers=_auth()).json()
    acc = data["accounts"][0]
    assert acc["provider"] == "deepseek"
    assert "auth_token" not in acc and "cookie" not in acc

def test_usage_has_display_window_and_no_fake_used(tmp_path):
    store, client = _client(tmp_path)
    acc = store.add_account("deepseek", "测试号", {}, "")
    store.bump_stat(acc["id"], time.strftime("%Y-%m-%d"), "requests", 3)
    data = client.get("/internal/usage", params={"account": acc["id"]}, headers=_auth()).json()
    w = data["usage"]["windows"][0]
    assert "used" not in w, "没有真实额度时不得伪造 used"
    assert "3" in w["display"]
```

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/Scripts/python.exe -m pytest tests/test_internal_api.py -q`
Expected: FAIL（404）

- [ ] **Step 3: 实现**

`internal_api.py`：`APIRouter(prefix="/internal")`；依赖函数校验 token；账号列表从 `store.list_accounts()` 过滤 provider，`today_requests` 读 `store.get_stat(id, today, "requests")`；不返回任何凭证字段。用量按账号返回一个 `windows` 元素：`{name: "今日请求", display: f"{n} 次", aside: True}`；若后续接入真实额度再加 `used/limit`。

- [ ] **Step 4: 运行测试确认通过**

Run: `.venv/Scripts/python.exe -m pytest tests/test_internal_api.py -q`
Expected: PASS（3 tests）

- [ ] **Step 5: 提交**

```bash
git add webai2api/internal_api.py webai2api/app.py tests/test_internal_api.py
git commit -m "feat(sidecar): /internal 账号与用量接口"
```

---

### Task 5: 登录/签到/续期接口

**Files:**
- Modify: `webai2api/internal_api.py`
- Modify: `webai2api/login.py`（`cancel`）
- Create: `tests/test_internal_login.py`

**Interfaces:**
- `POST /internal/login/start` body `{platform: str, name?: str}` → `{ok, session, account_id}`
- `GET /internal/login/status/{session}` → `{ok, state: {status, message}, account: {id, name}}`
- `POST /internal/login/cancel/{session}` → `{ok}`
- `POST /internal/checkin` body `{account: str}` → `{ok, outcome: "inactive"}`（M1 占位；平台有签到再实现）
- `POST /internal/refresh` body `{account: str}` → `{ok, state}`
- `LoginManager.cancel(acc_id: str) -> dict`

- [ ] **Step 1: 写失败测试**

`tests/test_internal_login.py`：monkeypatch `LoginManager.start` 返回 `{"ok": True}`、`LoginManager.state` 返回 `{"status": "waiting", "message": "扫码中"}`、`LoginManager.cancel` 返回 `{"ok": True}`；断言：

```python
def test_login_start_creates_placeholder_account(...):
    r = client.post("/internal/login/start", json={"platform": "deepseek"}, headers=_auth())
    assert r.status_code == 200
    sid = r.json()["session"]
    acc = store.get_account(sid)
    assert acc["provider"] == "deepseek"

def test_login_status_reports_state(...):
    ...
    assert data["state"]["status"] == "waiting"

def test_login_cancel(...):
    ...
    assert r.json()["ok"] is True

def test_checkin_inactive(...):
    ...
    assert r.json()["outcome"] == "inactive"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/Scripts/python.exe -m pytest tests/test_internal_login.py -q`
Expected: FAIL（404）

- [ ] **Step 3: 实现**

`login/start`：校验 platform 在 `PUBLIC_PROVIDERS`；`store.add_account(platform, name or "登录中", {}, "")` 建占位账号；`login_mgr.start(acc_id)`；返回 session=acc_id。`login/status`：`login_mgr.state(acc_id)` + `store.get_account`。`cancel`：调 `LoginManager.cancel`（新增方法：kill 进程、写 state=error「已取消」、删除无凭证的占位账号）。`checkin` 先返回 `inactive`；`refresh` 返回 `login_mgr.state`。

- [ ] **Step 4: 运行测试确认通过**

Run: `.venv/Scripts/python.exe -m pytest tests/test_internal_login.py -q`
Expected: PASS（4 tests）

- [ ] **Step 5: 提交**

```bash
git add webai2api/internal_api.py webai2api/login.py tests/test_internal_login.py
git commit -m "feat(sidecar): 登录编排与账号生命周期接口"
```

---

### Task 6: 五个供应商 + 每账号模型

**Files:**
- Modify: `plugin/src/providers.mjs`
- Modify: `plugin/index.mjs`
- Modify: `plugin/test/plugin.test.mjs`

**Interfaces:**
- 导出 `WebAI2APIDeepSeek` / `WebAI2APIGLM` / `WebAI2APIKimi` / `WebAI2APIQwen` / `WebAI2APICantrust`
- `provider.models(provider, { auth })` → 合并静态模型与 sidecar `/v1/models?platform=` 的结果；失败返回静态
- 模型元数据来自 `webai2api/providers.py` 的 `PROVIDER_MODELS` / `DEFAULT_LIMITS`（DeepSeek 1000000/384000；GLM 1000000/128000；Kimi 262144/32768；Qwen 262144/65536；CanTrust 1000000/128000）

- [ ] **Step 1: 写失败测试**

```js
test("五个插件导出都声明各自的供应商", async () => {
  for (const [fn, id] of [
    [WebAI2APIDeepSeek, "webai-deepseek"],
    [WebAI2APIGLM, "webai-glm"],
    [WebAI2APIKimi, "webai-kimi"],
    [WebAI2APIQwen, "webai-qwen"],
    [WebAI2APICantrust, "webai-cantrust"],
  ]) {
    const hooks = await fn(fakeInput(), { baseUrl: "http://127.0.0.1:8800", token: "t" });
    const cfg = { provider: {} };
    await hooks.config(cfg);
    assert.ok(cfg.provider[id], id);
  }
});

test("provider.models 合并远端目录", async () => {
  const hooks = await WebAI2APIKimi(fakeInput(), {
    baseUrl: "http://127.0.0.1:8800",
    token: "t",
    fetchImpl: async () => new Response(JSON.stringify({ data: [{ id: "kimi-k3" }] }), { status: 200 }),
  });
  const models = await hooks.provider.models({ models: {} }, { auth: { access: "acc-1" } });
  assert.ok(models["kimi-k3"]);
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd plugin && node --test test/plugin.test.mjs`
Expected: FAIL（导出不存在）

- [ ] **Step 3: 实现**

补齐 `PLATFORMS` 五条（id/name/platform/models），`index.mjs` 用工厂批量导出；`provider.models` 调 `sidecarFetch(..., "/v1/models?platform=<id>")`，按 `data[].id` 合并静态元数据（远端有、静态没有的模型用默认 limit/tool_call 推断）。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd plugin && node --test test/`
Expected: 全部 PASS

- [ ] **Step 5: 提交**

```bash
git add plugin/
git commit -m "feat(plugin): 五个平台供应商与模型发现"
```

---

### Task 7: 用量映射 + 卡片操作

**Files:**
- Modify: `plugin/src/auth.mjs`
- Modify: `plugin/index.mjs`
- Create/Modify: `plugin/test/auth.test.mjs`

**Interfaces:**
- `buildAuth(platform, { sidecar, fetchImpl })` → `auth` 对象，含 `usage` 与 `action`
- `usage(getAuth)` → `{ windows: [{name, display, aside: true, used?, amount?, limit?, unit?, resetsAt?}], balance? }`
- `actions` 最多 2 个：`relogin`（label「重新登录」）、`checkin`（label「签到」，仅 cantrust）
- `action(getAuth, provider, {id})` → `{message}`；`relogin` 返回 `{message: "请在供应商行重新登录"}`（M1 不自动开窗口），`checkin` 调 `/internal/checkin`

- [ ] **Step 1: 写失败测试**

```js
test("usage 无真实额度时不伪造 used", async () => {
  const auth = buildAuth("deepseek", { sidecar: { baseUrl: "http://x", token: "t" },
    fetchImpl: async () => new Response(JSON.stringify({
      ok: true, usage: { windows: [{ name: "今日请求", display: "3 次", aside: true }] },
    }), { status: 200 }) });
  const u = await auth.usage(async () => ({ type: "oauth", access: "acc-1" }));
  assert.equal(u.windows[0].used, undefined);
  assert.equal(u.windows[0].display, "3 次");
});

test("checkin action 调内部接口", async () => {
  let called = "";
  const auth = buildAuth("cantrust", { sidecar: { baseUrl: "http://x", token: "t" },
    fetchImpl: async (url) => { called = String(url); return new Response('{"ok":true,"outcome":"inactive"}', { status: 200 }); } });
  const r = await auth.action(async () => ({ type: "api", key: "k", metadata: { account: "acc-2" } }),
    {}, { id: "checkin" });
  assert.ok(called.endsWith("/internal/checkin"));
  assert.equal(r.message.length > 0, true);
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd plugin && node --test test/auth.test.mjs`
Expected: FAIL

- [ ] **Step 3: 实现**

`usage` 透传 sidecar 返回的 `windows`，并补 `actions`；`action` 按 id 分派。**不要**把 HTTP 错误吞成 `used: 0`；失败返回 `{error: "..."}` 由 Magpie 显示。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd plugin && node --test test/`
Expected: 全部 PASS

- [ ] **Step 5: 提交**

```bash
git add plugin/
git commit -m "feat(plugin): 用量上报与账号卡片操作"
```

---

### Task 8: 网页版 OAuth 登录编排

**Files:**
- Modify: `plugin/src/auth.mjs`
- Modify: `plugin/index.mjs`
- Modify: `plugin/test/auth.test.mjs`

**Interfaces:**
- `method: {type: "oauth", label, authorize(inputs, {signal})}`：
  - `authorize` 调 `POST /internal/login/start {platform}`，返回
    `{url: sidecarBase + "/internal/login/" + session, instructions: "请在弹出的窗口完成登录", method: "auto", callback}`
  - `callback()` 每 `pollIntervalMs`（默认 1500）轮询 `GET /internal/login/status/{session}`；
    `status === "ok"` → `{type:"success", access: session, accountId: account.name, expires: 0}`；
    `error` → `{type:"failed", error: message}`；超过 `loginTimeoutMs`（默认 180000）→ 调 cancel 并返回失败
- `method: {type: "api", label: "API Key", placeholder}`（cantrust / 自定义站点）

- [ ] **Step 1: 写失败测试**

```js
test("oauth authorize 返回可打开的 url 与 callback", async () => {
  const auth = buildAuth("deepseek", { sidecar: { baseUrl: "http://x", token: "t" },
    fetchImpl: async () => new Response(JSON.stringify({ ok: true, session: "acc-9" }), { status: 200 }) });
  const m = await auth.methods[0].authorize({});
  assert.equal(m.url, "http://x/internal/login/acc-9");
  assert.equal(m.method, "auto");
});

test("callback 轮询到 ok 返回成功", async () => {
  let n = 0;
  const auth = buildAuth("deepseek", { sidecar: { baseUrl: "http://x", token: "t" },
    fetchImpl: async () => {
      n += 1;
      if (n === 1) return new Response(JSON.stringify({ ok: true, session: "acc-9" }), { status: 200 });
      return new Response(JSON.stringify({ ok: true, state: { status: "ok", message: "" },
        account: { id: "acc-9", name: "我的号" } }), { status: 200 });
    }, pollIntervalMs: 0 });
  const m = await auth.methods[0].authorize({});
  const r = await m.callback();
  assert.deepEqual(r, { type: "success", access: "acc-9", accountId: "我的号", expires: 0 });
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd plugin && node --test test/auth.test.mjs`
Expected: FAIL

- [ ] **Step 3: 实现**

按上面的接口实现轮询与超时；`callback` 收到 `{signal}` 时在 abort 时返回失败。不要在插件侧保存 cookie/token，只保存 sidecar 账号 id。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd plugin && node --test test/`
Expected: 全部 PASS

- [ ] **Step 5: 提交**

```bash
git add plugin/
git commit -m "feat(plugin): 网页版登录编排（oauth + sidecar 轮询）"
```

---

### Task 9: 沙箱端到端 + 文档

**Files:**
- Create: `plugin/scripts/sandbox-smoke.sh`
- Create: `plugin/README.md`
- Modify: `.gitignore`（`plugin/data/`、`plugin/node_modules/`、`plugin/*.log`）

**Interfaces:**
- 脚本退出码 0 = 全链路通过；任一步失败打印命令与输出并以非 0 退出

- [ ] **Step 1: 写冒烟脚本**

```bash
#!/usr/bin/env bash
set -euo pipefail
SB=$(mktemp -d)
MAGPIE="${MAGPIE:-$LOCALAPPDATA/Programs/magpie/magpie.exe}"
m() { HOME="$SB" XDG_CONFIG_HOME="$SB/.config" XDG_CACHE_HOME="$SB/.cache" \
      MAGPIE_ADDR=127.0.0.1:3499 "$MAGPIE" "$@"; }
cd "$(dirname "$0")/.."
m plugin add ./ </dev/null
m plugin
m provider test webai-deepseek deepseek-chat
```

- [ ] **Step 2: 运行脚本**

Run: `bash plugin/scripts/sandbox-smoke.sh`
Expected: `plugin` 列出 `webai-deepseek`；`provider test` 成功（若本机无可用 sidecar/账号，记录失败原因并保留输出，供 Task 10 修复）

- [ ] **Step 3: 写 README**

内容：安装（本地目录/npm）、登录、模型名示例（`webai-deepseek/deepseek-chat`）、sidecar 数据目录与日志位置、常见问题（端口占用、登录超时、重置 token）、卸载。**不要**写内部 token 明文。

- [ ] **Step 4: 提交**

```bash
git add plugin/ .gitignore
git commit -m "test(plugin): 沙箱冒烟脚本与使用文档"
```

---

## 不在本计划范围（M2，另立计划）

- 自定义 OpenAI 兼容站点登录向导（`/admin/api/providers/custom`）。
- HAR 录制站点接入（`/admin/api/recorded/inspect|create`）。
- 内核下载/校验与 npm 发布。
- 真实额度接入（各平台 `auth.usage` 的 `used/limit`）。

R6（在 Magpie 里添加各种网页版站点）由 M2 交付；本计划只覆盖 R1–R5。

---

## Self-Review 记录

- **Spec 覆盖**：R1 → Task 6；R2 → Task 7；R3 → Task 2 + Task 3；R4 → Task 4–8；R5 → Task 1–3；R6 → M2（已注明）。
- **类型一致性**：`ensureSidecar` 返回 `{baseUrl, token}`；`sidecarFetch` 参数 `{baseUrl, token, path, ...}`；`buildAuth` 接收 `{sidecar, fetchImpl}`；`login/start` 的 `session` 即 sidecar 账号 id，插件 `access` 直接存它。
- **Review Focus 落点**：1 → sidecar.test「token 落盘且跨调用复用」；2 → 同文件「健康检查通过时复用，不 spawn」；3 → 实现约束「参数数组」+ 沙箱脚本；4 → auth.test「callback 轮询到 ok」+ Task 5 cancel；5 → README/日志约束，不打印 token。
- **比例**：计划只写签名、测试断言与关键决策，不抄实现体。
