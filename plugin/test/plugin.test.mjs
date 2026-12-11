import test, { after } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { WebAI2API } from "../index.mjs";
import * as mod from "../index.mjs";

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

test("config 声明唯一的 webai2api 供应商，模型覆盖五个平台", async () => {
  const hooks = await WebAI2API(fakeInput(), fixed());
  const cfg = { provider: {} };
  await hooks.config(cfg);
  assert.deepEqual(Object.keys(cfg.provider), ["webai2api"]);
  const p = cfg.provider.webai2api;
  assert.equal(p.npm, "@ai-sdk/openai-compatible");
  assert.ok(p.models["deepseek-v4.1-flash"]);
  assert.ok(p.models["GLM-5.3"]);
  assert.ok(p.models["kimi-k3"]);
  assert.ok(p.models["qwen3.7-plus"]);
  assert.ok(p.models["ct-hy3"]);
});

test("入口只导出一个插件函数与 _internal 辅助对象", () => {
  const fns = Object.entries(mod).filter(
    ([k, v]) => typeof v === "function" && k !== "_internal"
  );
  assert.deepEqual(fns.map(([k]) => k), ["WebAI2API"]);
  assert.equal(typeof mod._internal.makeHooks, "function");
});

test("登录方式：四个网页登录 + CanTrustAI API Key", async () => {
  const hooks = await WebAI2API(fakeInput(), fixed());
  const methods = hooks.auth.methods;
  assert.equal(methods.length, 5);
  assert.deepEqual(
    methods.filter((m) => m.type === "oauth").map((m) => m.label),
    ["登录 DeepSeek 网页版", "登录 智谱清言", "登录 Kimi", "登录 通义千问"]
  );
  assert.equal(methods.at(-1).type, "api");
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
    body: JSON.stringify({ model: "deepseek-v4.1-flash" }),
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
    body: JSON.stringify({ model: "deepseek-v4.1-flash" }),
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
  const m = cfg.provider.webai2api.models["GLM-5.3"];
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
            data: [{ id: "GLM-5.4", variants: ["low", "medium", "high"], tag: "深度" }],
          }),
          { status: 200 }
        ),
    })
  );
  const models = await hooks.provider.models({ models: {} }, { auth: { access: "a" } });
  assert.deepEqual(Object.keys(models["GLM-5.4"].variants), ["low", "medium", "high"]);
  assert.equal(models["GLM-5.4"].reasoning, true);
  assert.equal(models["GLM-5.4"].tag, "深度");
});

test("Kimi 429 时自动降级到 k2.8", async () => {
  const calls = [];
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      fetchImpl: async (_url, init) => {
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

test("DeepSeek 429 不降级", async () => {
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({ fetchImpl: async () => new Response("{}", { status: 429 }) })
  );
  const loaded = await hooks.auth.loader(async () => ({ type: "oauth", access: "a" }));
  const res = await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST",
    body: JSON.stringify({ model: "deepseek-v4.1-flash", messages: [] }),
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
  assert.ok(models["ct-hy3"]);
});

test("provider.models 合并远端目录，只收内置平台的模型", async () => {
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      fetchImpl: async () =>
        new Response(
          JSON.stringify({ data: [{ id: "kimi-k3" }, { id: "gpt-4o" }, { id: "GLM-5.4" }] }),
          { status: 200 }
        ),
    })
  );
  const models = await hooks.provider.models({ models: {} }, { auth: { access: "acc-1" } });
  assert.ok(models["kimi-k3"]);
  assert.ok(models["GLM-5.4"]);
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
  const loaded = await hooks.auth.loader(async () => ({ type: "oauth", access: "a" }));
  const res = await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST",
    body: JSON.stringify({ model: "deepseek-v4.1-flash" }),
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
      body: JSON.stringify({ model: "deepseek-v4.1-flash" }),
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
        fetchImpl: async (_url, init) => {
          calls.push(JSON.parse(init.body));
          return calls.length === 1
            ? new Response("{}", { status: 429 })
            : new Response("{}", { status: 200 });
        },
      })
    );
    const loaded = await hooks.auth.loader(async () => ({ type: "oauth", access: "a" }));
    const res = await loaded.fetch("http://placeholder/v1/chat/completions", {
      method: "POST",
      body: JSON.stringify({ model, messages: [] }),
    });
    return { res, calls };
  };

  const glm = await run("GLM-5.3");
  assert.equal(glm.res.status, 429);
  assert.equal(glm.calls.length, 1);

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

test("对账：CanTrustAI 按 note/末四位保留仍有效的 Key，删掉已删除的", async () => {
  const deleted = await reconcileHarness({
    authFile: {
      "webai2api": { type: "oauth", access: "acc-keep", metadata: { account: "acc-keep" } },
      "webai2api#k1": { type: "api", key: "sk-live-1234" },
    },
    accounts: [
      { id: "acc-keep", provider: "chatglm", created_at: old },
      { id: "acc-ct-live", provider: "cantrust", note: "webai2api#k1", hint: "1234", created_at: old },
      { id: "acc-ct-old", provider: "cantrust", note: "webai2api#gone", hint: "9999", created_at: old },
      { id: "acc-ct-anon", provider: "cantrust", note: "", hint: "", created_at: old },
    ],
  });
  assert.deepEqual(deleted, ["acc-ct-old"]);
});

test("provider.models 只列 sidecar 返回的模型（没有账号的平台不占位）", async () => {
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      fetchImpl: async () =>
        new Response(
          JSON.stringify({
            data: [{ id: "GLM-5.3", limit: { context: 131072, output: 32768 } }],
          }),
          { status: 200 }
        ),
    })
  );
  const models = await hooks.provider.models({ models: {} }, { auth: { access: "acc-1" } });
  assert.deepEqual(Object.keys(models), ["GLM-5.3"]);
  assert.equal(models["GLM-5.3"].name, "GLM-5.3");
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
    fetchImpl: async () => {
      const index = ++calls;
      const raw = JSON.stringify({ error: { message: `rate limited ${index}` } });
      return new Response(new ReadableStream({
        start(controller) { controller.enqueue(new TextEncoder().encode(raw)); },
        cancel() { cancelled.push(index); },
      }), { status: 429 });
    },
  }));
  const loaded = await hooks.auth.loader(async () => ({ type: "oauth", access: "a" }));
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
      fetchImpl: async () => {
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
    const loaded = await hooks.auth.loader(async () => ({ type: "oauth", access: "a" }));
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
    const loaded = await hooks.auth.loader(async () => ({ type: "oauth", access: "a" }));
    await assert.rejects(loaded.fetch("http://placeholder/v1/chat/completions", {
      method: "POST", body: JSON.stringify({ model: "deepseek-v4.1-flash" }),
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
  const loaded = await hooks.auth.loader(async () => ({ type: "oauth", access: "a" }));
  const res = await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST", body: JSON.stringify({ model: "deepseek-v4.1-flash" }),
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
  const loaded = await hooks.auth.loader(async () => ({ type: "oauth", access: "a" }));
  await assert.rejects(loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST", signal: controller.signal,
    body: JSON.stringify({ model: "deepseek-v4.1-flash" }),
  }), (err) => err === failure);
  assert.equal(calls, 1);
});

test("模型目录刷新保留已有 api，并为新模型补齐接口", async () => {
  const nativeApi = { id: "glm-upstream", npm: "custom-sdk", url: "http://custom/v1" };
  const hooks = await WebAI2API(fakeInput(), fixed({
    fetchImpl: async () => new Response(JSON.stringify({ data: [
      { id: "GLM-5.3", limit: { context: 1048576, output: 131072 } },
      { id: "GLM-5.4" },
    ] }), { status: 200 }),
  }));
  const models = await hooks.provider.models({
    npm: "@ai-sdk/openai-compatible",
    models: { "GLM-5.3": { api: nativeApi } },
  }, { auth: { access: "a" } });
  assert.deepEqual(models["GLM-5.3"].api, nativeApi);
  assert.deepEqual(models["GLM-5.4"].api, {
    id: "GLM-5.4", npm: "@ai-sdk/openai-compatible", url: "http://127.0.0.1:8800/v1",
  });
  assert.equal(models["GLM-5.3"].limit.context, 1048576);
});

test("模型目录 HTTP 失败时释放响应体并保留原目录", async () => {
  let cancelled = 0;
  const original = { "GLM-5.3": { name: "GLM" } };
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
