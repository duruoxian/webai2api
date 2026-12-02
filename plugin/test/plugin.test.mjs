import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  WebAI2APIDeepSeek,
  WebAI2APIGLM,
  WebAI2APIKimi,
  WebAI2APIQwen,
  WebAI2APICantrust,
} from "../index.mjs";
import * as mod from "../index.mjs";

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
  assert.ok(p.models["deepseek-v4.1-flash"]);
  assert.equal(p.models["deepseek-v4.1-flash"].tool_call, true);
});

test("五个插件导出都声明各自的供应商", async () => {
  const pairs = [
    [WebAI2APIDeepSeek, "webai-deepseek"],
    [WebAI2APIGLM, "webai-glm"],
    [WebAI2APIKimi, "webai-kimi"],
    [WebAI2APIQwen, "webai-qwen"],
    [WebAI2APICantrust, "webai-cantrust"],
  ];
  for (const [fn, id] of pairs) {
    const hooks = await fn(fakeInput(), {
      baseUrl: "http://127.0.0.1:8800",
      token: "t",
    });
    const cfg = { provider: {} };
    await hooks.config(cfg);
    assert.ok(cfg.provider[id], id);
  }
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
  const loaded = await hooks.auth.loader(async () => ({
    type: "oauth",
    access: "acc-1",
  }));
  await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST",
    body: "{}",
  });
  assert.equal(seen.url, "http://127.0.0.1:8800/v1/chat/completions");
  assert.equal(seen.headers.get("authorization"), "Bearer test-token");
  assert.equal(seen.headers.get("x-account-id"), "acc-1");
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

test("入口只导出五个插件函数与 _internal 辅助对象", () => {
  const fns = Object.entries(mod).filter(
    ([k, v]) => typeof v === "function" && k !== "_internal"
  );
  assert.equal(fns.length, 5, `unexpected plugin exports: ${fns.map(([k]) => k)}`);
  assert.equal(typeof mod._internal.makeHooks, "function");
});

test("GLM/Qwen 模型暴露推理档位", async () => {
  const hooks = await WebAI2APIGLM(fakeInput(), {
    baseUrl: "http://127.0.0.1:8800",
    token: "t",
  });
  const cfg = { provider: {} };
  await hooks.config(cfg);
  const m = cfg.provider["webai-glm"].models["GLM-5.3"];
  assert.equal(m.reasoning, true);
  assert.deepEqual(Object.keys(m.variants), ["low", "medium", "high"]);
});

test("poolMode 不固定账号，交给 sidecar 账号池", async () => {
  const seen = {};
  const hooks = await WebAI2APIDeepSeek(fakeInput(), {
    baseUrl: "http://127.0.0.1:8800",
    token: "t",
    poolMode: true,
    fetchImpl: async (_url, init) => {
      seen.headers = new Headers(init.headers);
      return new Response("{}", { status: 200 });
    },
  });
  const loaded = await hooks.auth.loader(async () => ({ type: "oauth", access: "acc-1" }));
  await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST",
    body: "{}",
  });
  assert.equal(seen.headers.get("x-account-id"), null);
});

test("远端模型元数据映射成 Magpie 档位与标签", async () => {
  const hooks = await WebAI2APIGLM(fakeInput(), {
    baseUrl: "http://127.0.0.1:8800",
    token: "t",
    fetchImpl: async () =>
      new Response(
        JSON.stringify({
          data: [
            {
              id: "GLM-5.4",
              variants: ["low", "medium", "high"],
              tag: "深度",
            },
          ],
        }),
        { status: 200 }
      ),
  });
  const models = await hooks.provider.models({ models: {} }, { auth: { access: "a" } });
  assert.deepEqual(Object.keys(models["GLM-5.4"].variants), [
    "low",
    "medium",
    "high",
  ]);
  assert.equal(models["GLM-5.4"].reasoning, true);
  assert.equal(models["GLM-5.4"].tag, "深度");
});

test("Kimi 429 时自动降级到 k2.8", async () => {
  const calls = [];
  const hooks = await WebAI2APIKimi(fakeInput(), {
    baseUrl: "http://127.0.0.1:8800",
    token: "t",
    fetchImpl: async (_url, init) => {
      calls.push(JSON.parse(init.body));
      if (calls.length === 1) {
        return new Response(JSON.stringify({ error: { message: "rate limited" } }), {
          status: 429,
        });
      }
      return new Response(JSON.stringify({ model: "kimi-k2.8" }), { status: 200 });
    },
  });
  const loaded = await hooks.auth.loader(async () => ({ type: "oauth", access: "a" }));
  const res = await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST",
    body: JSON.stringify({ model: "kimi-k3", messages: [{ role: "user", content: "hi" }] }),
  });
  assert.equal(res.status, 200);
  assert.equal(calls[0].model, "kimi-k3");
  assert.equal(calls[1].model, "kimi-k2.8");
  assert.equal(res.headers.get("x-webai2api-fallback"), "kimi-k3->kimi-k2.8");
});

test("GLM 429 不降级", async () => {
  const hooks = await WebAI2APIDeepSeek(fakeInput(), {
    baseUrl: "http://127.0.0.1:8800",
    token: "t",
    fetchImpl: async () => new Response("{}", { status: 429 }),
  });
  const loaded = await hooks.auth.loader(async () => ({ type: "oauth", access: "a" }));
  const res = await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST",
    body: JSON.stringify({ model: "deepseek-v4.1-flash", messages: [] }),
  });
  assert.equal(res.status, 429);
  assert.equal(res.headers.get("x-webai2api-fallback"), null);
});

test("provider.models 失败时回退静态列表", async () => {
  const hooks = await WebAI2APIDeepSeek(fakeInput(), {
    baseUrl: "http://127.0.0.1:8800",
    token: "test-token",
    fetchImpl: async () => {
      throw new Error("offline");
    },
  });
  const models = await hooks.provider.models({ models: {} });
  assert.ok(models["deepseek-v4.1-flash"]);
});

test("provider.models 合并远端目录并按平台前缀过滤", async () => {
  const hooks = await WebAI2APIKimi(fakeInput(), {
    baseUrl: "http://127.0.0.1:8800",
    token: "t",
    fetchImpl: async () =>
      new Response(
        JSON.stringify({ data: [{ id: "kimi-k3" }, { id: "deepseek-chat" }] }),
        { status: 200 }
      ),
  });
  const models = await hooks.provider.models({ models: {} }, { auth: { access: "acc-1" } });
  assert.ok(models["kimi-k3"]);
  assert.equal(models["deepseek-chat"], undefined);
});
