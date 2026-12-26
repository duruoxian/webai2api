import test, { after } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { createServer } from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { WebAI2API } from "../index.mjs";
import * as mod from "../index.mjs";
import childProcess from "node:child_process";
import { syncBuiltinESMExports } from "node:module";

const directories = [];
function tempDirectory(prefix) {
  const directory = mkdtempSync(path.join(tmpdir(), prefix));
  directories.push(directory);
  return directory;
}
after(() => {
  for (const directory of directories) rmSync(directory, { recursive: true, force: true });
});

function fakeInput(extra = {}) {
  return {
    directory: tempDirectory("webai2api-plugin-"),
    $: async () => ({ exitCode: 0 }),
    client: { app: { log: () => {} } },
    ...extra,
  };
}

const fixed = (extra = {}) => ({ baseUrl: "http://127.0.0.1:8800", token: "test-token", ...extra });
const signedIn = (platform) => ({
  type: "oauth",
  access: "acc-fixture",
  metadata: { account: "acc-fixture", platform },
});

test("config 声明唯一的 webai2api 供应商，模型覆盖五个平台", async () => {
  const hooks = await WebAI2API(fakeInput(), fixed());
  const cfg = { provider: {} };
  await hooks.config(cfg);
  assert.deepEqual(Object.keys(cfg.provider), ["webai2api"]);
  const p = cfg.provider.webai2api;
  assert.equal(p.npm, "@ai-sdk/openai-compatible");
  assert.ok(p.models["deepseek-v4.1-flash"]);
  assert.ok(p.models["GLM-5.4"]);
  assert.ok(p.models["kimi-k3"]);
  assert.ok(p.models["qwen3.7-plus"]);
  assert.ok(p.models["hunyuan-4-flash"]);
  assert.equal(p.models["hunyuan-4-flash"].name, "Hunyuan 4 Flash");
  assert.equal(p.models["hunyuan-4-flash"].api.id, "hy4-flash");
  assert.ok(p.models["hunyuan-4"]);
  assert.equal(p.models["hunyuan-4"].name, "Hunyuan 4");
  assert.equal(p.models["hunyuan-4"].api.id, "hy4");
  assert.ok(p.models["yuanbao-deepseek"]);
  assert.equal(p.models["yuanbao-deepseek"].name, "Yuanbao DeepSeek");
  assert.equal(p.models["yuanbao-deepseek"].api.id, "ds");
  assert.equal(p.models["yb-hunyuan"], undefined);
  assert.equal(p.models["yb-deepseek-v3"], undefined);
});

test("入口只导出一个插件函数与 _internal 辅助对象", () => {
  const fns = Object.entries(mod).filter(
    ([k, v]) => typeof v === "function" && k !== "_internal"
  );
  assert.deepEqual(fns.map(([k]) => k), ["WebAI2API"]);
  assert.equal(typeof mod._internal.makeHooks, "function");
});

test("登录方式：五个网页登录", async () => {
  const hooks = await WebAI2API(fakeInput(), fixed());
  const methods = hooks.auth.methods;
  assert.equal(methods.length, 5);
  assert.deepEqual(
    methods.map((m) => m.label),
    ["GLM", "Kimi", "Qwen", "Yuanbao", "DeepSeek"]
  );
  assert.ok(methods.every((m) => m.type === "oauth"));
});

test("平台与模型顺序：GLM 置顶、DeepSeek 置底", async () => {
  assert.equal(mod._internal.PLATFORM_ORDER[0], "chatglm");
  assert.equal(mod._internal.PLATFORM_ORDER.at(-1), "deepseek");
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      fetchImpl: async () =>
        new Response(
          JSON.stringify({
            data: [
              { id: "deepseek-v4.1-flash", owned_by: "deepseek-web" },
              { id: "ds", owned_by: "yuanbao-web" },
              { id: "qwen3.7-plus", owned_by: "qwen-web" },
              { id: "kimi-k3", owned_by: "kimi-web" },
              { id: "GLM-5.4", owned_by: "chatglm-web" },
            ],
          }),
          { status: 200 }
        ),
    })
  );
  const models = await hooks.provider.models();
  assert.deepEqual(Object.keys(models), [
    "GLM-5.4",
    "kimi-k3",
    "qwen3.7-plus",
    "yuanbao-deepseek",
    "deepseek-v4.1-flash",
  ]);
});

test("loader 仅在同平台账号时固定 x-account-id", async () => {
  const seen = [];
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      fetchImpl: async (_url, init) => {
        seen.push(new Headers(init.headers));
        return new Response("{}", { status: 200 });
      },
    })
  );
  const loaded = await hooks.auth.loader(async () => ({
    type: "oauth",
    access: "acc-ds",
    metadata: { platform: "deepseek", account: "acc-ds" },
  }));
  await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST",
    body: JSON.stringify({ model: "deepseek-chat" }),
  });
  await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST",
    body: JSON.stringify({ model: "kimi-k3" }),
  });
  assert.equal(seen[0].get("authorization"), "Bearer test-token");
  assert.equal(seen[0].get("x-account-id"), "acc-ds");
  // 跨平台模型不拿 deepseek 的号去跑
  assert.equal(seen[1].get("x-account-id"), null);
});

test("poolMode 不固定账号，交给 sidecar 账号池", async () => {
  let headers;
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      poolMode: true,
      fetchImpl: async (_url, init) => {
        headers = new Headers(init.headers);
        return new Response("{}", { status: 200 });
      },
    })
  );
  const loaded = await hooks.auth.loader(async () => ({ type: "oauth", access: "acc-1" }));
  await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST",
    body: JSON.stringify({ model: "deepseek-chat" }),
  });
  assert.equal(headers.get("x-account-id"), null);
});

test("package 元数据符合 Magpie 插件约定", () => {
  const dir = path.dirname(fileURLToPath(import.meta.url));
  const pkg = JSON.parse(readFileSync(path.join(dir, "..", "package.json"), "utf8"));
  assert.equal(pkg.type, "module");
  assert.equal(pkg.exports["./server"], pkg.main);
  assert.equal(pkg.magpie.name, "webai2api");
  assert.ok(pkg.magpie.icon.startsWith("data:image/png;base64,"));
  assert.ok(pkg.keywords.includes("magpie-plugin"));
});

test("GLM/Qwen 模型暴露推理档位", async () => {
  const hooks = await WebAI2API(fakeInput(), fixed());
  const cfg = { provider: {} };
  await hooks.config(cfg);
  const m = cfg.provider.webai2api.models["GLM-5.4"];
  assert.equal(m.reasoning, true);
  assert.deepEqual(Object.keys(m.variants), ["low", "medium", "high"]);
});

test("远端模型元数据映射成 Magpie 档位与标签", async () => {
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      fetchImpl: async () =>
        new Response(
          JSON.stringify({
            data: [{ id: "GLM-5.5", variants: ["low", "medium", "high"], tag: "深度" }],
          }),
          { status: 200 }
        ),
    })
  );
  const models = await hooks.provider.models({ models: {} }, { auth: { access: "a" } });
  assert.deepEqual(Object.keys(models["GLM-5.5"].variants), ["low", "medium", "high"]);
  assert.equal(models["GLM-5.5"].reasoning, true);
  assert.equal(models["GLM-5.5"].tag, "深度");
});

for (const [label, reasoning] of [
  ["supported:false", { supported: false }],
  ["boolean false", false],
]) {
  test(`远端 reasoning 禁用覆盖静态能力并忽略 variants（${label}）`, async () => {
    const hooks = await WebAI2API(fakeInput(), fixed({
      fetchImpl: async () => new Response(JSON.stringify({ data: [
        { id: "GLM-5.4", capabilities: { reasoning }, variants: ["low", "high"] },
        { id: "GLM-5.5", capabilities: { reasoning }, variants: ["low", "high"] },
      ] })),
    }));
    const models = await hooks.provider.models({ models: {} });
    for (const id of ["GLM-5.4", "GLM-5.5"]) {
      assert.equal(models[id].reasoning, false);
      assert.equal(models[id].variants, undefined, "明确禁用思考时不得继承或重新创建档位");
    }
  });
}

for (const [label, reasoning] of [
  ["supported:true", { supported: true }],
  ["boolean true", true],
]) {
  test(`远端 reasoning 启用兼容新旧形状并保留真实 variants（${label}）`, async () => {
    const hooks = await WebAI2API(fakeInput(), fixed({
      fetchImpl: async () => new Response(JSON.stringify({ data: [
        { id: "GLM-5.5", capabilities: { reasoning }, variants: ["low", "high"] },
      ] })),
    }));
    const models = await hooks.provider.models({ models: {} });
    assert.equal(models["GLM-5.5"].reasoning, true);
    assert.deepEqual(models["GLM-5.5"].variants, { low: {}, high: {} });
  });
}

test("远端缺省 reasoning 保留静态档位，未知能力对象不凭空启用思考", async () => {
  const hooks = await WebAI2API(fakeInput(), fixed({
    fetchImpl: async () => new Response(JSON.stringify({ data: [
      { id: "GLM-5.4" },
      { id: "GLM-5.5", capabilities: { reasoning: {} } },
    ] })),
  }));
  const models = await hooks.provider.models({ models: {} });
  assert.equal(models["GLM-5.4"].reasoning, true);
  assert.deepEqual(models["GLM-5.4"].variants, { low: {}, medium: {}, high: {} });
  assert.equal(models["GLM-5.5"].reasoning, undefined);
  assert.equal(models["GLM-5.5"].variants, undefined);
});

test("元宝目录刷新缺省能力时保留低高档及 hy4 固定专家档", async () => {
  const hooks = await WebAI2API(fakeInput(), fixed({
    fetchImpl: async () => new Response(JSON.stringify({ data: [
      { id: "hy4-flash" }, { id: "hy4" }, { id: "ds" },
    ] })),
  }));
  const models = await hooks.provider.models({ models: {} });
  assert.deepEqual(Object.keys(models), ["hunyuan-4-flash", "hunyuan-4", "yuanbao-deepseek"]);
  assert.equal(models["hunyuan-4-flash"].name, "Hunyuan 4 Flash");
  assert.equal(models["hunyuan-4-flash"].api.id, "hy4-flash");
  assert.equal(models["hunyuan-4"].name, "Hunyuan 4");
  assert.equal(models["hunyuan-4"].api.id, "hy4");
  assert.equal(models["yuanbao-deepseek"].name, "Yuanbao DeepSeek");
  assert.equal(models["yuanbao-deepseek"].api.id, "ds");
  assert.deepEqual(models["hunyuan-4-flash"].variants, { low: {}, high: {} });
  assert.deepEqual(models["yuanbao-deepseek"].variants, { low: {}, high: {} });
  assert.equal(models["hunyuan-4"].reasoning, true);
  assert.equal(models["hunyuan-4"].variants, undefined);
});

for (const path of ["/v1/chat/completions", "/v1/messages"]) {
  for (const status of [307, 308, 400, 403, 408, 409, 422, 429, 500, 502, 503, 504]) {
    test(`${path} HTTP ${status} 原样返回首个错误、不探测能力、不换模型`, async () => {
      const model = path.endsWith("messages") ? "qwen3.8-max" : "kimi-k3";
      const body = JSON.stringify({ model, messages: [{ role: "user", content: "离线" }] });
      const calls = [];
      const raw = JSON.stringify({ error: { message: "fixture-" + status } });
      const hooks = await WebAI2API(fakeInput(), fixed({
        fetchImpl: async (url, init) => {
          calls.push([new URL(url).pathname, init.method, init.body, init.redirect]);
          if (url.endsWith("/internal/meta")) throw new Error("metadata unavailable");
          return new Response(raw, {
            status, statusText: "fixture",
            headers: {
              "x-webai-reason": "fixture-reason", "x-request-id": "req-offline",
              "x-should-retry": "true", "retry-after": "31",
              "content-type": "application/json",
              ...(status < 400 ? { location: "/redirected" } : {}),
            },
          });
        },
      }));
      const loader = await hooks.auth.loader(async () => signedIn(model.startsWith("qwen") ? "qwen" : "kimi"));
      const res = await loader.fetch("http://placeholder" + path + "?v=1", { method: "POST", body });
      assert.deepEqual(calls, [[path, "POST", body, "manual"]]);
      assert.equal(res.status, status);
      assert.equal(res.statusText, "fixture");
      assert.equal(res.headers.get("x-should-retry"), "false");
      assert.equal(res.headers.get("x-webai-reason"), "fixture-reason");
      assert.equal(res.headers.get("x-request-id"), "req-offline");
      assert.equal(res.headers.get("retry-after"), "31");
      assert.equal(res.headers.get("x-webai2api-fallback"), null);
      assert.equal(await res.text(), raw);
    });
  }
}

test("本机回环：真实 fetch 不跟随生成重定向，保留只读响应头和错误体", async () => {
  const paths = [];
  const server = createServer((req, res) => {
    paths.push(req.url);
    req.resume();
    const status = Number(new URL(req.url, "http://localhost").searchParams.get("status")) || 500;
    res.writeHead(status, {
      "content-type": "application/json", "x-webai-reason": "fixture", "connection": "close",
      ...(status < 400 ? { location: "/must-not-be-called" } : {}),
    });
    res.end(JSON.stringify({ status }));
  });
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  try {
    const baseUrl = "http://127.0.0.1:" + server.address().port;
    const hooks = await WebAI2API(fakeInput(), fixed({ baseUrl }));
    const loader = await hooks.auth.loader(async () => signedIn("kimi"));
    const expected = [];
    for (const status of [307, 308, 429, 503]) {
      const path = "/v1/chat/completions?status=" + status;
      expected.push(path);
      const res = await loader.fetch(baseUrl + path, {
        method: "POST", body: JSON.stringify({ model: "kimi-k3", messages: [] }),
      });
      assert.equal(res.status, status);
      assert.equal(res.headers.get("x-should-retry"), "false");
      assert.equal(res.headers.get("x-webai-reason"), "fixture");
      assert.deepEqual(await res.json(), { status });
      assert.deepEqual(paths, expected);
    }
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});

test("旧网关原有的模型头与错误正文都保留，不查询能力位", async () => {
  const paths = [];
  const hooks = await WebAI2API(fakeInput(), fixed({
    fetchImpl: async (url) => {
      paths.push(new URL(url).pathname);
      return new Response("old gateway", {
        status: 429, headers: { "x-webai2api-fallback": "kimi-k3->kimi-k2.8" },
      });
    },
  }));
  const loaded = await hooks.auth.loader(async () => signedIn("kimi"));
  const res = await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST", body: JSON.stringify({ model: "kimi-k3", messages: [] }),
  });
  assert.deepEqual(paths, ["/v1/chat/completions"]);
  assert.equal(res.status, 429);
  assert.equal(res.headers.get("x-webai2api-fallback"), "kimi-k3->kimi-k2.8");
  assert.equal(await res.text(), "old gateway");
});

test("非生成请求保留原有响应和重试提示", async () => {
  const response = new Response("models unavailable", { status: 503, headers: { "x-should-retry": "true" } });
  const hooks = await WebAI2API(fakeInput(), fixed({
    fetchImpl: async (_url, init) => {
      assert.equal(init.redirect, undefined);
      return response;
    },
  }));
  const loaded = await hooks.auth.loader(async () => signedIn("kimi"));
  const res = await loaded.fetch("http://placeholder/v1/models");
  assert.equal(res, response);
  assert.equal(res.headers.get("x-should-retry"), "true");
});

test("provider.models 失败时回退静态列表", async () => {
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      fetchImpl: async () => {
        throw new Error("offline");
      },
    })
  );
  const models = await hooks.provider.models({ models: {} });
  assert.ok(models["deepseek-v4.1-flash"]);
  assert.ok(models["qwen3.7-plus"]);
});

test("provider.models 合并远端目录，只收内置平台的模型", async () => {
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      fetchImpl: async () =>
        new Response(
          JSON.stringify({ data: [{ id: "kimi-k3" }, { id: "gpt-4o" }, { id: "GLM-5.5" }] }),
          { status: 200 }
        ),
    })
  );
  const models = await hooks.provider.models({ models: {} }, { auth: { access: "acc-1" } });
  assert.ok(models["kimi-k3"]);
  assert.ok(models["GLM-5.5"]);
  assert.equal(models["gpt-4o"], undefined);
});

test("sidecar 掉线时重启并重试一次", async () => {
  let calls = 0;
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      fetchImpl: async () => {
        calls += 1;
        if (calls === 1) throw new Error("ECONNREFUSED 127.0.0.1:18321");
        return new Response("{}", { status: 200 });
      },
    })
  );
  const loaded = await hooks.auth.loader(async () => signedIn("deepseek"));
  const res = await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST",
    body: JSON.stringify({ model: "deepseek-chat" }),
  });
  assert.equal(res.status, 200);
  assert.equal(calls, 2);
});

test("没登录也没开账号池时直接报错，不偷偷用旧账号", async () => {
  const hooks = await WebAI2API(fakeInput(), fixed());
  const loaded = await hooks.auth.loader(async () => undefined);
  await assert.rejects(
    loaded.fetch("http://placeholder/v1/chat/completions", {
      method: "POST",
      body: JSON.stringify({ model: "deepseek-chat" }),
    }),
    /还没有登录账号/
  );
});

test("各平台 429 均不自动降级", async () => {
  for (const [platform, model] of [
    ["chatglm", "GLM-5.4"], ["chatglm", "GLM-5.3-Flash"], ["kimi", "kimi-k3"],
    ["qwen", "qwen3.8-max"], ["qwen", "qwen3.8-omni-flash"],
    ["yuanbao", "hy4"], ["deepseek", "deepseek-chat"],
  ]) {
    const calls = [];
    const hooks = await WebAI2API(fakeInput(), fixed({
      fetchImpl: async (url, init) => {
        calls.push([new URL(url).pathname, init.body]);
        return new Response("limited", { status: 429 });
      },
    }));
    const loaded = await hooks.auth.loader(async () => signedIn(platform));
    const body = JSON.stringify({ model, messages: [] });
    const res = await loaded.fetch("http://placeholder/v1/chat/completions", { method: "POST", body });
    assert.deepEqual(calls, [["/v1/chat/completions", body]]);
    assert.equal(res.status, 429);
    assert.equal(res.headers.get("x-should-retry"), "false");
    assert.equal(res.headers.get("x-webai2api-fallback"), null);
    assert.equal(await res.text(), "limited");
  }
});

// ── 账号对账：Magpie 删掉的账号，sidecar 副本也要清掉 ──────────────────

async function reconcileHarness({ authFile, accounts, onDelete }) {
  const dir = tempDirectory("webai2api-reconcile-");
  if (authFile) {
    writeFileSync(path.join(dir, "plugin-auth.json"), JSON.stringify(authFile));
  }
  const deleted = [];
  const hooks = await WebAI2API(
    fakeInput({ directory: dir }),
    fixed({
      fetchImpl: async (url, init = {}) => {
        const u = new URL(String(url));
        if (u.pathname === "/internal/accounts" && (init.method || "GET") === "GET") {
          return new Response(JSON.stringify({ ok: true, accounts }), { status: 200 });
        }
        if (u.pathname.startsWith("/internal/accounts/") && init.method === "DELETE") {
          deleted.push(decodeURIComponent(u.pathname.split("/").pop()));
          onDelete?.(deleted.at(-1));
          return new Response(JSON.stringify({ ok: true, deleted: true }), { status: 200 });
        }
        return new Response(JSON.stringify({ ok: true, usage: { windows: [] } }), { status: 200 });
      },
    })
  );
  // usage 钩子够触发对账，且不依赖模型路由。
  await hooks.auth.usage(async () => ({ type: "oauth", access: "a", metadata: { platform: "chatglm", account: "acc-keep" } }));
  return deleted;
}

const old = (Date.now() - 3600_000) / 1000;

test("对账：Magpie 里已删除的 oauth 账号在 sidecar 一并删除", async () => {
  const deleted = await reconcileHarness({
    authFile: { webai2api: { type: "oauth", access: "acc-keep", metadata: { account: "acc-keep" } } },
    accounts: [
      { id: "acc-keep", provider: "chatglm", created_at: old },
      { id: "acc-ghost", provider: "deepseek", created_at: old },
    ],
  });
  assert.deepEqual(deleted, ["acc-ghost"]);
});

test("对账：旧平台 key 的 metadata.account 保留 sidecar 账号", async () => {
  const deleted = await reconcileHarness({
    authFile: { "webai-glm": { type: "oauth", metadata: { account: "acc-keep" } } },
    accounts: [
      { id: "acc-keep", provider: "chatglm", created_at: old },
      { id: "acc-ghost", provider: "deepseek", created_at: old },
    ],
  });
  assert.deepEqual(deleted, ["acc-ghost"]);
});

test("对账：旧 OAuth 仅有 access 时保留 sidecar 账号", async () => {
  const deleted = await reconcileHarness({
    authFile: { "webai-kimi": { type: "oauth", access: "acc-keep" } },
    accounts: [
      { id: "acc-keep", provider: "kimi", created_at: old },
      { id: "acc-ghost", provider: "deepseek", created_at: old },
    ],
  });
  assert.deepEqual(deleted, ["acc-ghost"]);
});

test("对账：已识别但无法解析的旧记录阻止本轮 DELETE", async () => {
  const deleted = await reconcileHarness({
    authFile: { "webai-deepseek": { type: "oauth", access: "opaque-token" } },
    accounts: [{ id: "acc-ghost", provider: "deepseek", created_at: old }],
  });
  assert.deepEqual(deleted, []);
});

test("对账：合并 provider 仅有 access 时保留 sidecar 账号", async () => {
  const deleted = await reconcileHarness({
    authFile: { webai2api: { type: "oauth", access: "acc-keep" } },
    accounts: [
      { id: "acc-keep", provider: "deepseek", created_at: old },
      { id: "acc-ghost", provider: "deepseek", created_at: old },
    ],
  });
  assert.deepEqual(deleted, ["acc-ghost"]);
});

test("对账：已知 provider 的 #suffix key 仍被识别", async () => {
  for (const providerKey of ["webai2api#combined-1", "webai-deepseek#legacy-1"]) {
    const deleted = await reconcileHarness({
      authFile: {
        [providerKey]: { type: "oauth", metadata: { account: "acc-keep" } },
        openai: { type: "api", key: "sk-unrelated" },
      },
      accounts: [
        { id: "acc-keep", provider: "deepseek", created_at: old },
        { id: "acc-ghost", provider: "deepseek", created_at: old },
      ],
    });
    assert.deepEqual(deleted, ["acc-ghost"], providerKey);
  }
});

test("对账：非对象的合并 provider 记录阻止本轮 DELETE", async () => {
  for (const entry of [null, "malformed", []]) {
    const deleted = await reconcileHarness({
      authFile: { webai2api: entry },
      accounts: [{ id: "acc-ghost", provider: "deepseek", created_at: old }],
    });
    assert.deepEqual(deleted, [], `entry=${JSON.stringify(entry)}`);
  }
});

test("对账：无效 metadata/account 值阻止本轮 DELETE", async () => {
  const cases = [
    { webai2api: { access: "acc-keep", metadata: "malformed" } },
    { webai2api: { access: "acc-keep", metadata: { account: 42 } } },
    { webai2api: { access: "acc-keep", metadata: { account: "" } } },
    { webai2api: { access: "acc-!" } },
    { "webai-deepseek#legacy-1": { metadata: { account: [] }, access: "acc-keep" } },
  ];
  for (const authFile of cases) {
    const deleted = await reconcileHarness({
      authFile,
      accounts: [{ id: "acc-ghost", provider: "deepseek", created_at: old }],
    });
    assert.deepEqual(deleted, [], JSON.stringify(authFile));
  }
});

test("对账：metadata.account 与 access 指向不同账号时跳过清理", async () => {
  for (const providerKey of ["webai2api", "webai-deepseek#legacy-2"]) {
    const deleted = await reconcileHarness({
      authFile: {
        [providerKey]: {
          type: "oauth",
          access: "acc-other",
          metadata: { account: "acc-keep" },
        },
      },
      accounts: [
        { id: "acc-keep", provider: "deepseek", created_at: old },
        { id: "acc-other", provider: "deepseek", created_at: old },
        { id: "acc-ghost", provider: "deepseek", created_at: old },
      ],
    });
    assert.deepEqual(deleted, [], providerKey);
  }
});

test("对账：未知 webai-* key 阻止本轮 DELETE", async () => {
  const deleted = await reconcileHarness({
    authFile: { "webai-future#legacy-1": { type: "oauth", access: "acc-keep" } },
    accounts: [{ id: "acc-ghost", provider: "deepseek", created_at: old }],
  });
  assert.deepEqual(deleted, []);
});

test("对账：刚创建的账号不会被误删（登录落盘窗口期）", async () => {
  const deleted = await reconcileHarness({
    authFile: { webai2api: { type: "oauth", access: "acc-keep", metadata: { account: "acc-keep" } } },
    accounts: [
      { id: "acc-keep", provider: "chatglm", created_at: old },
      { id: "acc-new", provider: "kimi", created_at: Date.now() / 1000 },
    ],
  });
  assert.deepEqual(deleted, []);
});

test("对账：读不到 plugin-auth.json 时整轮跳过，绝不误删", async () => {
  const deleted = await reconcileHarness({
    authFile: null,
    accounts: [{ id: "acc-a", provider: "deepseek", created_at: old }],
  });
  assert.deepEqual(deleted, []);
});

test("provider.models 只列 sidecar 返回的模型（没有账号的平台不占位）", async () => {
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      fetchImpl: async () =>
        new Response(
          JSON.stringify({
            data: [{ id: "GLM-5.4", limit: { context: 131072, output: 32768 } }],
          }),
          { status: 200 }
        ),
    })
  );
  const models = await hooks.provider.models({ models: {} }, { auth: { access: "acc-1" } });
  assert.deepEqual(Object.keys(models), ["GLM-5.4"]);
  assert.equal(models["GLM-5.4"].name, "GLM-5.4");
  assert.equal(models["qwen3.7-plus"], undefined, "未登录平台不出现");
});

test("usage 连不上 sidecar 时给可读提示，不透 ECONNREFUSED", async () => {
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      fetchImpl: async () => {
        throw new Error("fetch failed: ECONNREFUSED 127.0.0.1:18321");
      },
    })
  );
  const usage = await hooks.auth.usage(async () => ({ type: "api", key: "sk-x" }));
  assert.match(usage.error, /本地服务正在启动/);
  assert.doesNotMatch(usage.error, /ECONNREFUSED/);
});

test("对账：超过十分钟的有效待登录账号仍受保护", async () => {
  const deleted = await reconcileHarness({
    authFile: { webai2api: { type: "oauth", metadata: { account: "acc-keep" } } },
    accounts: [
      { id: "acc-keep", provider: "chatglm", created_at: old },
      { id: "acc-waiting", provider: "deepseek", created_at: (Date.now() - 11 * 60000) / 1000, login_pending: true },
      { id: "acc-unclaimed", provider: "kimi", created_at: old, login_pending: true },
      { id: "acc-ghost", provider: "qwen", created_at: old, login_pending: false },
    ],
  });
  assert.deepEqual(deleted, ["acc-ghost"]);
});

test("流式错误正文由调用方读取和取消，不在插件中预读或重发", async () => {
  const cancelled = [];
  let calls = 0;
  const hooks = await WebAI2API(fakeInput(), fixed({
    fetchImpl: async () => {
      const index = ++calls;
      const raw = JSON.stringify({ error: { message: `rate limited ${index}` } });
      return new Response(new ReadableStream({
        start(controller) { controller.enqueue(new TextEncoder().encode(raw)); },
        cancel() { cancelled.push(index); },
      }), { status: 429 });
    },
  }));
  const loaded = await hooks.auth.loader(async () => signedIn("kimi"));
  const res = await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST", body: JSON.stringify({ model: "kimi-k3" }),
  });
  assert.equal(calls, 1);
  assert.deepEqual(cancelled, []);
  assert.equal(res.headers.get("x-should-retry"), "false");
  const reader = res.body.getReader();
  const { value } = await reader.read();
  assert.deepEqual(JSON.parse(new TextDecoder().decode(value)), { error: { message: "rate limited 1" } });
  await reader.cancel();
  assert.deepEqual(cancelled, [1]);
});

for (const ending of ["complete", "cancel", "error"]) {
  test(`单次成功响应的流式正文与终止行为保持不变（${ending}）`, async () => {
    const chunks = [
      'data: {"choices":[{"delta":{"content":"你好"}}]}\n\n',
      'data: {"choices":[{"delta":{"tool_calls":[{"id":"call-1","function":{"name":"demo","arguments":"{}"}}]}}]}\n\n',
      'data: [DONE]\n\n',
    ];
    let source;
    let calls = 0;
    let cancellations = 0;
    const hooks = await WebAI2API(fakeInput(), fixed({
      fetchImpl: async () => {
        calls++;
        return new Response(new ReadableStream({
          start(controller) {
            source = controller;
            controller.enqueue(new TextEncoder().encode(chunks[0]));
          },
          cancel() { cancellations += 1; },
        }), { headers: { "content-type": "text/event-stream" } });
      },
    }));
    const loaded = await hooks.auth.loader(async () => signedIn("kimi"));
    const res = await loaded.fetch("http://placeholder/v1/chat/completions", {
      method: "POST", body: JSON.stringify({ model: "kimi-k3", stream: true }),
    });
    assert.equal(res.headers.get("x-webai2api-fallback"), null);
    assert.equal(res.headers.get("x-should-retry"), null);
    assert.equal(res.headers.get("content-type"), "text/event-stream");
    if (ending === "complete") {
      for (const chunk of chunks.slice(1)) source.enqueue(new TextEncoder().encode(chunk));
      source.close();
      assert.equal(await res.text(), chunks.join(""));
    } else {
      const reader = res.body.getReader();
      assert.equal(new TextDecoder().decode((await reader.read()).value), chunks[0]);
      if (ending === "cancel") {
        await reader.cancel();
        assert.equal(cancellations, 1);
      } else {
        const failure = new Error("upstream stream interrupted");
        source.error(failure);
        await assert.rejects(reader.read(), (err) => err === failure);
      }
    }
    assert.equal(calls, 1, "已开始输出的流不能被重放");
  });
}

for (const cause of [undefined, Object.assign(new Error("peer closed"), { code: "UND_ERR_SOCKET" })]) {
  test(`生成请求的模糊断线不自动重放（${cause?.code || "未知原因"}）`, async () => {
    let starts = 0;
    const failure = new TypeError("fetch failed", { cause });
    const hooks = await WebAI2API(fakeInput(), fixed({
      fetchImpl: async () => {
        starts += 1;
        if (starts === 1) throw failure;
        return new Response("{}", { status: 200 });
      },
    }));
    const loaded = await hooks.auth.loader(async () => signedIn("deepseek"));
    await assert.rejects(loaded.fetch("http://placeholder/v1/chat/completions", {
      method: "POST", body: JSON.stringify({ model: "deepseek-chat" }),
    }), (err) => err === failure);
    assert.equal(starts, 1);
  });
}

test("错误描述提及连接拒绝不能覆盖实际断流错误码", async () => {
  const failure = Object.assign(new Error("ECONNREFUSED on another connection"), { code: "ECONNRESET" });
  let calls = 0;
  const hooks = await WebAI2API(fakeInput(), fixed({
    fetchImpl: async () => { calls++; throw failure; },
  }));
  const loaded = await hooks.auth.loader(async () => signedIn("kimi"));
  await assert.rejects(loaded.fetch("http://placeholder/v1/messages", {
    method: "POST", body: JSON.stringify({ model: "kimi-k3" }),
  }), (err) => err === failure);
  assert.equal(calls, 1);
});

test("明确的连接拒绝可从 fetch cause 中识别并恢复一次", async () => {
  let calls = 0;
  const hooks = await WebAI2API(fakeInput(), fixed({
    fetchImpl: async () => {
      if (++calls === 1) throw new TypeError("fetch failed", { cause: { code: "ECONNREFUSED" } });
      return new Response("{}", { status: 200 });
    },
  }));
  const loaded = await hooks.auth.loader(async () => signedIn("deepseek"));
  const res = await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST", body: JSON.stringify({ model: "deepseek-chat" }),
  });
  assert.equal(res.status, 200);
  assert.equal(calls, 2);
});

test("取消后的连接错误不再重发", async () => {
  let calls = 0;
  const controller = new AbortController();
  const failure = new Error("ECONNREFUSED");
  const hooks = await WebAI2API(fakeInput(), fixed({
    fetchImpl: async () => {
      calls += 1;
      controller.abort();
      throw failure;
    },
  }));
  const loaded = await hooks.auth.loader(async () => signedIn("deepseek"));
  await assert.rejects(loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST", signal: controller.signal,
    body: JSON.stringify({ model: "deepseek-chat" }),
  }), (err) => err === failure);
  assert.equal(calls, 1);
});

test("模型目录刷新保留 id/npm/扩展但以当前 sidecar URL 为准，并为新模型补齐接口", async () => {
  const nativeApi = { id: "glm-upstream", npm: "custom-sdk", url: "http://custom/v1" };
  const hooks = await WebAI2API(fakeInput(), fixed({
    fetchImpl: async () => new Response(JSON.stringify({ data: [
      { id: "GLM-5.4", limit: { context: 1048576, output: 131072 } },
      { id: "GLM-5.5" },
    ] }), { status: 200 }),
  }));
  const models = await hooks.provider.models({
    npm: "@ai-sdk/openai-compatible",
    models: { "GLM-5.4": { api: nativeApi } },
  }, { auth: { access: "a" } });
  assert.deepEqual(models["GLM-5.4"].api, { ...nativeApi, url: "http://127.0.0.1:8800/v1" });
  assert.deepEqual(models["GLM-5.5"].api, {
    id: "GLM-5.5", npm: "@ai-sdk/openai-compatible", url: "http://127.0.0.1:8800/v1",
  });
  assert.equal(models["GLM-5.4"].limit.context, 1048576);
});

test("模型目录 HTTP 失败时释放响应体并保留原目录", async () => {
  let cancelled = 0;
  const original = { "GLM-5.4": { name: "GLM" } };
  const hooks = await WebAI2API(fakeInput(), fixed({
    fetchImpl: async () => new Response(new ReadableStream({
      cancel() { cancelled += 1; },
    }), { status: 503 }),
  }));
  assert.equal(await hooks.provider.models({ models: original }), original);
  assert.equal(cancelled, 1);
});

test("登录启动连不上 sidecar 时返回可读失败，不抛原始错误", async () => {
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      fetchImpl: async () => {
        throw new Error("ECONNREFUSED 127.0.0.1:18321");
      },
    })
  );
  const method = hooks.auth.methods.find((m) => m.type === "oauth");
  const res = await method.authorize([], {});
  assert.equal(res.type, "failed");
  assert.doesNotMatch(res.error, /ECONNREFUSED/);
});

for (const failedStarts of [1, 2]) {
  test(`首次 ensure 失败后同一 loader 可恢复并发送固定账号请求（失败 ${failedStarts} 次）`, async (t) => {
    let starts = 0;
    const requests = [];
    t.after(() => {
      t.mock.restoreAll();
      syncBuiltinESMExports();
    });
    t.mock.method(childProcess, "spawn", () => {
      const failed = ++starts <= failedStarts;
      return {
        pid: 700000 + starts,
        exitCode: failed ? 1 : null,
        signalCode: null,
        on() {},
        unref() {},
        kill() {},
      };
    });
    syncBuiltinESMExports();
    t.mock.method(globalThis, "fetch", async (url) => {
      const pathname = new URL(String(url)).pathname;
      const ready = starts > failedStarts;
      if (pathname === "/health") {
        return new Response(JSON.stringify({ version: "loader-fixture", protocol_version: 1 }), { status: ready ? 200 : 503 });
      }
      assert.equal(pathname, "/internal/accounts", "启动探测不得请求外部地址");
      return new Response(JSON.stringify({ ok: ready, accounts: [] }), { status: ready ? 200 : 503 });
    });
    const hooks = await WebAI2API(fakeInput(), {
      command: ["fixture-sidecar"],
      token: "loader-fixture-token",
      fetchImpl: async (url, init) => {
        requests.push({ url, headers: new Headers(init.headers), body: JSON.parse(init.body) });
        return new Response(JSON.stringify({ model: "GLM-5.4", choices: [] }));
      },
    });
    const loaded = await hooks.auth.loader(async () => ({
      type: "oauth",
      access: "acc-recovered",
      metadata: { account: "acc-recovered", platform: "chatglm" },
    }));
    assert.equal(starts, 1, "loader 确实经历首次启动失败");
    const cancelled = new AbortController();
    cancelled.abort();
    await assert.rejects(loaded.fetch("http://placeholder/v1/chat/completions", {
      method: "POST", signal: cancelled.signal,
      body: JSON.stringify({ model: "GLM-5.4" }),
    }), { name: "AbortError" });
    assert.equal(starts, 1, "已取消的请求不应触发恢复启动");
    const request = () => loaded.fetch("http://placeholder/v1/chat/completions", {
      method: "POST",
      body: JSON.stringify({ model: "GLM-5.4", messages: [{ role: "user", content: "hello" }] }),
    });
    if (failedStarts > 1) {
      await assert.rejects(request(), /本地服务正在启动/);
      assert.equal(requests.length, 0, "再次启动失败时不得发送生成请求");
    }
    const response = await request();
    assert.equal(response.status, 200);
    assert.equal((await response.json()).model, "GLM-5.4");
    assert.equal(starts, failedStarts + 1);
    assert.equal(requests.length, 1, "恢复后只发送一次生成请求");
    assert.equal(requests[0].url, "http://127.0.0.1:18321/v1/chat/completions");
    assert.equal(requests[0].headers.get("authorization"), "Bearer loader-fixture-token");
    assert.equal(requests[0].headers.get("x-account-id"), "acc-recovered");
    assert.deepEqual(requests[0].body.messages, [{ role: "user", content: "hello" }]);
  });
}

test("legacy 元宝账号按 internal 平台固定 ds/hy4，不混用 DeepSeek 账号", async () => {
  const pins = [];
  const hooks = await WebAI2API(fakeInput(), fixed({
    fetchImpl: async (url, init) => {
      if (new URL(String(url)).pathname === "/internal/accounts") {
        return new Response(JSON.stringify({ ok: true, accounts: [
          { id: "acc-deepseek", provider: "deepseek" },
          { id: "acc-yuanbao", provider: "yuanbao" },
        ] }));
      }
      pins.push(new Headers(init.headers).get("x-account-id"));
      return new Response("{}");
    },
  }));
  const loaded = await hooks.auth.loader(async () => ({ type: "oauth", access: "acc-yuanbao" }));
  for (const model of ["ds", "hy4", "hy4-flash"]) {
    assert.equal((await loaded.fetch("http://placeholder/v1/chat/completions", {
      method: "POST", body: JSON.stringify({ model }),
    })).status, 200);
  }
  assert.deepEqual(pins, ["acc-yuanbao", "acc-yuanbao", "acc-yuanbao"]);
});

for (const auth of [
  { type: "oauth", access: "acc-legacy-glm" },
  { type: "oauth", access: "acc-legacy-glm", metadata: { account: "acc-legacy-glm" } },
]) {
  test(`legacy 缺 platform 时从 internal 元数据补齐并固定原账号（${auth.metadata ? "metadata.account" : "access-only"}）`, async () => {
    let lookups = 0;
    const requests = [];
    const hooks = await WebAI2API(fakeInput(), fixed({
      fetchImpl: async (url, init) => {
        const pathname = new URL(String(url)).pathname;
        if (pathname === "/internal/accounts") {
          lookups += 1;
          assert.equal(new Headers(init.headers).get("authorization"), "Bearer test-token");
          return new Response(JSON.stringify({ ok: true, accounts: [
            { id: "acc-other-glm", provider: "chatglm" },
            { id: "acc-legacy-glm-extra", provider: "qwen" },
            { id: "acc-legacy-glm", provider: "chatglm" },
          ] }));
        }
        assert.equal(pathname, "/v1/chat/completions");
        requests.push(new Headers(init.headers));
        return new Response("{}");
      },
    }));
    const loaded = await hooks.auth.loader(async () => auth);
    for (const model of ["GLM-5.4", "GLM-5.3-Flash"]) {
      assert.equal((await loaded.fetch("http://placeholder/v1/chat/completions", {
        method: "POST", body: JSON.stringify({ model }),
      })).status, 200);
    }
    assert.deepEqual(requests.map((h) => h.get("x-account-id")), ["acc-legacy-glm", "acc-legacy-glm"]);
    assert.equal(lookups, 1, "已确认的平台在该 loader 中复用");
  });
}

for (const [label, payload, status] of [
  ["账号不存在", { ok: true, accounts: [{ id: "acc-other", provider: "chatglm" }] }, 200],
  ["响应失败", { ok: false, accounts: [{ id: "acc-legacy-glm", provider: "chatglm" }] }, 200],
  ["HTTP 失败", { ok: true, accounts: [{ id: "acc-legacy-glm", provider: "chatglm" }] }, 503],
  ["缺少列表", { ok: true }, 200],
  ["平台未知", { ok: true, accounts: [{ id: "acc-legacy-glm", provider: "unknown" }] }, 200],
  ["账号冲突", { ok: true, accounts: [
    { id: "acc-legacy-glm", provider: "chatglm" },
    { id: "acc-legacy-glm", provider: "qwen" },
  ] }, 200],
]) {
  test(`legacy 无法确认平台时阻断生成，不退回随机池（${label}）`, async () => {
    let generations = 0;
    const hooks = await WebAI2API(fakeInput(), fixed({
      fetchImpl: async (url) => {
        if (new URL(String(url)).pathname === "/internal/accounts") {
          return new Response(JSON.stringify(payload), { status });
        }
        generations += 1;
        return new Response("{}");
      },
    }));
    const loaded = await hooks.auth.loader(async () => ({ type: "oauth", access: "acc-legacy-glm" }));
    await assert.rejects(loaded.fetch("http://placeholder/v1/chat/completions", {
      method: "POST", body: JSON.stringify({ model: "GLM-5.4" }),
    }), /无法确认.*平台/);
    assert.equal(generations, 0);
  });
}

test("legacy 平台查询暂时失败后，同一 loader 重试可恢复固定绑定", async () => {
  let lookups = 0;
  const pins = [];
  const hooks = await WebAI2API(fakeInput(), fixed({
    fetchImpl: async (url, init) => {
      if (new URL(String(url)).pathname === "/internal/accounts") {
        if (++lookups === 1) return new Response("unavailable", { status: 503 });
        return new Response(JSON.stringify({ ok: true, accounts: [
          { id: "acc-legacy-glm", provider: "chatglm" },
        ] }));
      }
      pins.push(new Headers(init.headers).get("x-account-id"));
      return new Response("{}");
    },
  }));
  const loaded = await hooks.auth.loader(async () => ({ type: "oauth", access: "acc-legacy-glm" }));
  const request = () => loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST", body: JSON.stringify({ model: "GLM-5.4" }),
  });
  await assert.rejects(request(), /无法确认.*平台/);
  assert.deepEqual(pins, []);
  assert.equal((await request()).status, 200);
  assert.equal(lookups, 2);
  assert.deepEqual(pins, ["acc-legacy-glm"]);
});
