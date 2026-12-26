import test, { after } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { WebAI2API } from "../index.mjs";
import * as mod from "../index.mjs";
import { SIDECAR_RELEASE } from "../src/sidecar.mjs";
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

test("Kimi 429 时自动降级到 k2.8", async () => {
  const calls = [];
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      fetchImpl: async (url, init) => {
        // 旧 sidecar 没有 /internal/meta：404 时继续走兼容静态链。
        if (String(url).endsWith("/internal/meta")) {
          return new Response("not found", { status: 404 });
        }
        calls.push(JSON.parse(init.body));
        if (calls.length === 1) {
          return new Response(JSON.stringify({ error: { message: "rate limited" } }), {
            status: 429,
          });
        }
        return new Response(JSON.stringify({ model: "kimi-k2.8" }), { status: 200 });
      },
    })
  );
  const loaded = await hooks.auth.loader(async () => signedIn("kimi"));
  const res = await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST",
    body: JSON.stringify({ model: "kimi-k3", messages: [{ role: "user", content: "hi" }] }),
  });
  assert.equal(res.status, 200);
  assert.equal(calls[0].model, "kimi-k3");
  assert.equal(calls[1].model, "kimi-k2.8");
  assert.equal(res.headers.get("x-webai2api-fallback"), "kimi-k3->kimi-k2.8");
});

test("gateway fallback 能力位存在时插件不自建降级链", async () => {
  const calls = [];
  let metaCalls = 0;
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      fetchImpl: async (url, init = {}) => {
        const u = new URL(String(url));
        if (u.pathname === "/internal/meta") {
          metaCalls += 1;
          return new Response(
            JSON.stringify({ capabilities: { model_fallback: "gateway" } }),
            { status: 200 },
          );
        }
        calls.push(JSON.parse(init.body));
        return new Response("gateway fallback", {
          status: 429,
          headers: { "x-webai2api-fallback": "kimi-k3->kimi-k2.8" },
        });
      },
    }),
  );
  const loaded = await hooks.auth.loader(async () => signedIn("kimi"));
  const res = await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST",
    body: JSON.stringify({ model: "kimi-k3", messages: [] }),
  });
  assert.equal(res.status, 429);
  assert.equal(calls.length, 1);
  assert.equal(metaCalls, 1);
  assert.equal(res.headers.get("x-webai2api-fallback"), "kimi-k3->kimi-k2.8");
});

test("DeepSeek 429 不降级", async () => {
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({ fetchImpl: async () => new Response("{}", { status: 429 }) })
  );
  const loaded = await hooks.auth.loader(async () => signedIn("deepseek"));
  const res = await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST",
    body: JSON.stringify({ model: "deepseek-chat", messages: [] }),
  });
  assert.equal(res.status, 429);
  assert.equal(res.headers.get("x-webai2api-fallback"), null);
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

test("GLM 429 不降级；Qwen 429 降级到 3.7-plus", async () => {
  const run = async (model) => {
    const calls = [];
    const hooks = await WebAI2API(
      fakeInput(),
      fixed({
        fetchImpl: async (url, init) => {
          if (String(url).endsWith("/internal/meta")) {
            return new Response("not found", { status: 404 });
          }
          calls.push(JSON.parse(init.body));
          return calls.length === 1
            ? new Response("{}", { status: 429 })
            : new Response("{}", { status: 200 });
        },
      })
    );
    const loaded = await hooks.auth.loader(async () => signedIn(model.startsWith("GLM") ? "chatglm" : "qwen"));
    const res = await loaded.fetch("http://placeholder/v1/chat/completions", {
      method: "POST",
      body: JSON.stringify({ model, messages: [] }),
    });
    return { res, calls };
  };

  for (const model of ["GLM-5.4", "GLM-5.3-Flash"]) {
    const glm = await run(model);
    assert.equal(glm.res.status, 429);
    assert.equal(glm.calls.length, 1);
    assert.equal(glm.calls[0].model, model);
    assert.equal(glm.res.headers.get("x-webai2api-fallback"), null);
  }

  const qwen = await run("qwen3.8-max");
  assert.equal(qwen.res.status, 200);
  assert.equal(qwen.calls[1].model, "qwen3.7-plus");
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

test("降级耗尽时保留最终错误正文，只取消被替代的响应", async () => {
  const cancelled = [];
  let calls = 0;
  const hooks = await WebAI2API(fakeInput(), fixed({
    fetchImpl: async (url) => {
      if (String(url).endsWith("/internal/meta")) {
        return new Response("not found", { status: 404 });
      }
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
  assert.equal(calls, 3);
  assert.deepEqual(cancelled, [1, 2]);
  const reader = res.body.getReader();
  const { value } = await reader.read();
  assert.deepEqual(JSON.parse(new TextDecoder().decode(value)), { error: { message: "rate limited 3" } });
  await reader.cancel();
});

for (const ending of ["complete", "cancel", "error"]) {
  test(`成功降级后的流式正文与终止行为保持不变（${ending}）`, async () => {
    const chunks = [
      'data: {"choices":[{"delta":{"content":"你好"}}]}\n\n',
      'data: {"choices":[{"delta":{"tool_calls":[{"id":"call-1","function":{"name":"demo","arguments":"{}"}}]}}]}\n\n',
      'data: [DONE]\n\n',
    ];
    let alternate;
    let calls = 0;
    let cancellations = 0;
    const hooks = await WebAI2API(fakeInput(), fixed({
      fetchImpl: async (url) => {
        if (String(url).endsWith("/internal/meta")) {
          return new Response("not found", { status: 404 });
        }
        if (++calls === 1) return new Response("rate limited", { status: 429 });
        return new Response(new ReadableStream({
          start(controller) {
            alternate = controller;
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
    assert.equal(res.headers.get("x-webai2api-fallback"), "kimi-k3->kimi-k2.8");
    assert.equal(res.headers.get("content-type"), "text/event-stream");
    if (ending === "complete") {
      for (const chunk of chunks.slice(1)) alternate.enqueue(new TextEncoder().encode(chunk));
      alternate.close();
      assert.equal(await res.text(), chunks.join(""));
    } else {
      const reader = res.body.getReader();
      assert.equal(new TextDecoder().decode((await reader.read()).value), chunks[0]);
      if (ending === "cancel") {
        await reader.cancel();
        assert.equal(cancellations, 1);
      } else {
        const failure = new Error("upstream stream interrupted");
        alternate.error(failure);
        await assert.rejects(reader.read(), (err) => err === failure);
      }
    }
    assert.equal(calls, 2, "已开始输出的流不能被重放");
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

test("登录启动时 sidecar 下载被网络中断，显示下载失败原因而非「正在启动」", async (t) => {
  t.after(() => {
    t.mock.restoreAll();
    syncBuiltinESMExports();
  });
  t.mock.method(globalThis, "fetch", async () => {
    throw new Error("ECONNRESET: The socket connection was closed unexpectedly");
  });
  const hooks = await WebAI2API(fakeInput(), {});
  const method = hooks.auth.methods.find((m) => m.type === "oauth");
  const res = await method.authorize([], {});
  assert.equal(res.type, "failed");
  assert.match(res.error, /无法下载 sidecar/);
  assert.match(res.error, /网络/);
  assert.doesNotMatch(res.error, /正在启动/);
  assert.doesNotMatch(res.error, /ECONNRESET/);
});

test("登录启动时 sidecar 进程提前退出，显示真实原因而非「正在启动」", async (t) => {
  t.after(() => {
    t.mock.restoreAll();
    syncBuiltinESMExports();
  });
  t.mock.method(childProcess, "spawn", () => ({
    pid: 700123,
    exitCode: 2,
    signalCode: null,
    on() {
      this.exitCode = 2;
    },
    unref() {},
    kill() {},
  }));
  syncBuiltinESMExports();
  t.mock.method(globalThis, "fetch", async () => new Response("", { status: 503 }));
  const hooks = await WebAI2API(fakeInput(), { command: ["fixture-sidecar"], token: "t" });
  const method = hooks.auth.methods.find((m) => m.type === "oauth");
  const res = await method.authorize([], {});
  assert.equal(res.type, "failed");
  assert.match(res.error, /sidecar 进程提前退出/);
  assert.match(res.error, /退出码 2/);
  assert.doesNotMatch(res.error, /正在启动/);
});

test("sidecar 准备超过 authorize 预算时说明在准备什么，callback 就绪后自动完成登录", async (t) => {
  t.after(() => {
    t.mock.restoreAll();
    syncBuiltinESMExports();
  });
  let releaseHealth;
  const gate = new Promise((resolve) => {
    releaseHealth = resolve;
  });
  t.mock.method(globalThis, "fetch", async (url) => {
    const u = new URL(String(url));
    assert.equal(u.hostname, "127.0.0.1", "ensureSidecar 只探测本地 health/accounts");
    if (u.pathname === "/health") {
      await gate;
      return new Response(JSON.stringify({ version: "fixture-sidecar", protocol_version: 1 }), { status: 200 });
    }
    if (u.pathname === "/internal/accounts") {
      return new Response(JSON.stringify({ ok: true, accounts: [] }), { status: 200 });
    }
    throw new Error(`unexpected ${u.pathname}`);
  });
  const apiCalls = [];
  const hooks = await WebAI2API(fakeInput(), {
    authorizeWaitMs: 30,
    pollIntervalMs: 0,
    fetchImpl: async (url) => {
      const u = new URL(String(url));
      apiCalls.push(u.pathname);
      if (u.pathname === "/internal/login/start") return new Response(JSON.stringify({ ok: true, session: "acc-7" }));
      if (u.pathname === "/internal/login/status/acc-7") {
        return new Response(JSON.stringify({ ok: true, state: { status: "success" }, account: { id: "acc-7" } }));
      }
      if (u.pathname === "/internal/login/claim/acc-7") {
        return new Response(JSON.stringify({ ok: true, account_id: "acc-7" }));
      }
      throw new Error(`unexpected api ${u.pathname}`);
    },
  });
  const method = hooks.auth.methods[0];
  const began = Date.now();
  const res = await method.authorize([], {});
  assert.ok(Date.now() - began < 2000, "authorize 不能等满 Magpie 的 1 分钟");
  assert.equal(res.url, "");
  assert.equal(res.method, "auto");
  assert.equal(res.opened, true);
  assert.match(res.instructions, /正在准备.*登录窗口/);
  assert.match(res.instructions, /下载约 43 MB/);
  assert.match(res.instructions, /核对 sha256/);
  assert.match(res.instructions, /会自动弹出/);
  assert.equal(apiCalls.length, 0, "sidecar 未就绪时 authorize 不调用开窗");
  releaseHealth();
  const done = await res.callback(undefined, {});
  assert.equal(done.type, "success");
  assert.equal(done.metadata.account, "acc-7");
  assert.ok(apiCalls.includes("/internal/login/start"));
});

test("sidecar 缓存在位只是启动慢时，准备文案说校验启动而非首次下载", async (t) => {
  t.after(() => {
    t.mock.restoreAll();
    syncBuiltinESMExports();
  });
  const input = fakeInput();
  mkdirSync(path.join(input.directory, "webai2api", "sidecar", SIDECAR_RELEASE), { recursive: true });
  const release = new Promise(() => {});
  t.mock.method(globalThis, "fetch", () => release);
  const hooks = await WebAI2API(input, { authorizeWaitMs: 20, pollIntervalMs: 0 });
  const res = await hooks.auth.methods[0].authorize([], {});
  assert.match(res.instructions, /已就位/);
  assert.match(res.instructions, /完整性校验并启动/);
  assert.doesNotMatch(res.instructions, /下载约 43 MB/);
});

test("sidecar 准备失败时 callback 返回可读原因而非「正在启动」", async (t) => {
  t.after(() => {
    t.mock.restoreAll();
    syncBuiltinESMExports();
  });
  let release;
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  let fail = false;
  t.mock.method(globalThis, "fetch", async () => {
    await gate;
    if (fail) throw new Error("ECONNRESET: The socket connection was closed unexpectedly");
    return new Response(JSON.stringify({ version: "fixture", protocol_version: 1 }), { status: 200 });
  });
  const hooks = await WebAI2API(fakeInput(), {
    authorizeWaitMs: 20,
    pollIntervalMs: 0,
    fetchImpl: async () => {
      throw new Error("sidecar api must not be called");
    },
  });
  const method = hooks.auth.methods[0];
  const res = await method.authorize([], {});
  assert.equal(res.type, undefined, "authorize 返回等待态而非 failed");
  assert.match(res.instructions, /正在准备/);
  fail = true;
  release();
  const done = await res.callback(undefined, {});
  assert.equal(done.type, "failed");
  assert.match(done.error, /无法下载 sidecar/);
  assert.doesNotMatch(done.error, /正在启动/);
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
      await assert.rejects(request(), /本地服务启动失败.*提前退出/);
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
