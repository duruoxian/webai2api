import test, { after } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { WebAI2API } from "../index.mjs";

const directories = [];
after(() => {
  for (const directory of directories) rmSync(directory, { recursive: true, force: true });
});

function fakeInput(extra = {}) {
  const directory = mkdtempSync(path.join(tmpdir(), "webai2api-auth-"));
  directories.push(directory);
  return {
    directory,
    $: async () => ({ exitCode: 0 }),
    client: { app: { log: () => {} } },
    magpie: { cardActions: true },
    ...extra,
  };
}

const fixed = (extra = {}) => ({ baseUrl: "http://127.0.0.1:8800", token: "t", ...extra });

test("usage 无真实额度时不伪造 used，也不放无效操作按钮", async () => {
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      fetchImpl: async () =>
        new Response(
          JSON.stringify({
            ok: true,
            usage: { windows: [{ name: "今日请求", display: "3 次", aside: true }] },
          }),
          { status: 200 }
        ),
    })
  );
  const u = await hooks.auth.usage(async () => ({
    type: "oauth",
    access: "acc-1",
    metadata: { platform: "deepseek", account: "acc-1" },
  }));
  assert.equal(u.windows[0].used, undefined);
  assert.equal(u.windows[0].display, "3 次");
  assert.equal(u.actions, undefined);
});

test("网页登录由 sidecar 自己开窗，不再让 Magpie 打开浏览器标签页", async () => {
  let calls = 0;
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      pollIntervalMs: 0,
      fetchImpl: async (url) => {
        calls += 1;
        if (String(url).endsWith("/internal/login/start")) {
          return new Response(JSON.stringify({ ok: true, session: "acc-9" }), { status: 200 });
        }
        return new Response(
          JSON.stringify({
            ok: true,
            state: { status: "success", message: "" },
            account: { id: "acc-9", name: "我的号" },
          }),
          { status: 200 }
        );
      },
    })
  );
  const m = await hooks.auth.methods[0].authorize({});
  assert.equal(m.url, "http://127.0.0.1:8800/internal/login/acc-9");
  assert.equal(m.opened, true);
  assert.equal(m.method, "auto");
  const r = await m.callback();
  assert.deepEqual(r, {
    type: "success",
    access: "acc-9",
    accountId: "DeepSeek 网页版 · 9",
    expires: 0,
    metadata: { platform: "deepseek", account: "acc-9", label: "DeepSeek 网页版 · 9" },
  });
  assert.ok(calls >= 2);
});

test("sidecar 报登录失败时不杀窗口（留给用户完成后续认领）", async () => {
  const seen = [];
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      pollIntervalMs: 0,
      loginTimeoutMs: 10000,
      fetchImpl: async (url) => {
        seen.push(String(url));
        if (String(url).endsWith("/internal/login/start")) {
          return new Response(JSON.stringify({ ok: true, session: "acc-9" }), { status: 200 });
        }
        if (String(url).includes("/internal/login/status/")) {
          return new Response(
            JSON.stringify({ ok: true, state: { status: "error", message: "登录被拒绝" } }),
            { status: 200 }
          );
        }
        return new Response("{}", { status: 200 });
      },
    })
  );
  const m = await hooks.auth.methods[1].authorize({});
  const r = await m.callback();
  assert.equal(r.type, "failed");
  assert.ok(seen.some((u) => u.includes("/internal/login/status/acc-9")));
  assert.equal(seen.some((u) => u.includes("/internal/login/cancel/")), false);
});

test("CanTrustAI 用 api key 建 sidecar 账号并固定请求到它", async () => {
  const seen = {};
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      fetchImpl: async (url, init) => {
        seen.url = String(url);
        seen.body = init?.body;
        seen.headers = new Headers(init?.headers);
        if (String(url).endsWith("/internal/accounts")) {
          return new Response(
            JSON.stringify({ ok: true, account: { id: "acc-2", name: "CT" } }),
            { status: 200 }
          );
        }
        return new Response("{}", { status: 200 });
      },
    })
  );
  assert.equal(hooks.auth.methods.at(-1).type, "api");
  const loaded = await hooks.auth.loader(async () => ({ type: "api", key: "sk-test" }));
  const payload = JSON.parse(seen.body);
  assert.equal(payload.key, "sk-test");
  assert.equal(payload.platform, "cantrust");
  await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST",
    body: JSON.stringify({ model: "ct-hy3" }),
  });
  assert.equal(seen.headers.get("x-account-id"), "acc-2");
});

test("Magpie 关闭等待窗口时不杀登录窗，提示再点一次即可认领", async () => {
  const seen = [];
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      pollIntervalMs: 0,
      fetchImpl: async (url) => {
        seen.push(String(url));
        if (String(url).endsWith("/internal/login/start")) {
          return new Response(JSON.stringify({ ok: true, session: "acc-9" }), { status: 200 });
        }
        return new Response(JSON.stringify({ ok: true, state: { status: "waiting" } }), {
          status: 200,
        });
      },
    })
  );
  const m = await hooks.auth.methods[0].authorize({});
  const ac = new AbortController();
  ac.abort();
  const r = await m.callback(undefined, { signal: ac.signal });
  assert.equal(r.type, "failed");
  assert.match(r.error, /再点一次登录/);
  assert.equal(seen.some((u) => u.includes("/internal/login/cancel/")), false);
});

test("账号池模式下 CanTrustAI API Key 仍然会落到 sidecar", async () => {
  let created = false;
  let pin;
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      poolMode: true,
      fetchImpl: async (url, init) => {
        if (String(url).endsWith("/internal/accounts")) {
          created = true;
          return new Response(JSON.stringify({ ok: true, account: { id: "acc-ct" } }), { status: 200 });
        }
        pin = new Headers(init.headers).get("x-account-id");
        return new Response("{}", { status: 200 });
      },
    })
  );
  const loaded = await hooks.auth.loader(async () => ({ type: "api", key: "sk-x" }));
  await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST",
    body: JSON.stringify({ model: "ct-hy3" }),
  });
  assert.equal(created, true);
  assert.equal(pin, null, "账号池模式保留建号但不固定 CanTrust 请求");
});

test("sidecar 重启后改走认领：登录完成不需要再点一次重试", async () => {
  const seen = [];
  let statusCalls = 0;
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      fetchImpl: async (url) => {
        const u = String(url);
        seen.push(u);
        if (u.endsWith("/internal/login/start")) {
          return new Response(JSON.stringify({ ok: true, session: "acc-9" }), { status: 200 });
        }
        if (u.includes("/internal/login/status/")) {
          statusCalls += 1;
          // 第一次是原 sidecar（started_at=100），之后是新 sidecar（200）
          const started_at = statusCalls === 1 ? 100 : 200;
          return new Response(
            JSON.stringify({
              ok: true,
              state: { status: "waiting", message: "" },
              account: { id: "acc-9" },
              started_at,
            }),
            { status: 200 }
          );
        }
        if (u.includes("/internal/login/pending/")) {
          return new Response(JSON.stringify({ ok: true, account_id: "acc-77" }), {
            status: 200,
          });
        }
        return new Response("{}", { status: 200 });
      },
    })
  );
  const m = await hooks.auth.methods[0].authorize({});
  const r = await m.callback();
  assert.equal(r.type, "success");
  assert.equal(r.metadata.account, "acc-77", "认领的是登录助手真正入库的账号");
  assert.ok(seen.some((u) => u.includes("/internal/login/pending/deepseek")));
});

test("重启后认领不到（助手还没跑完）时给出可读超时结论", async (t) => {
  let now = 1000;
  let statusCalls = 0;
  let claimCalls = 0;
  t.mock.method(Date, "now", () => now);
  const hooks = await WebAI2API(
    fakeInput(),
    fixed({
      pollIntervalMs: 0,
      loginTimeoutMs: 10000,
      fetchImpl: async (url) => {
        const u = String(url);
        if (u.endsWith("/internal/login/start")) {
          return new Response(JSON.stringify({ ok: true, session: "acc-9" }), { status: 200 });
        }
        if (u.includes("/internal/login/status/")) {
          return new Response(
            JSON.stringify({
              ok: true,
              state: { status: "waiting" },
              account: { id: "acc-9" },
              started_at: ++statusCalls === 1 ? 100 : 200,
            }),
            { status: 200 }
          );
        }
        if (u.includes("/internal/login/pending/")) {
          claimCalls += 1;
          now += 10001;
          return new Response(JSON.stringify({ ok: true, account_id: "" }), { status: 200 });
        }
        return new Response("{}", { status: 200 });
      },
    })
  );
  const m = await hooks.auth.methods[0].authorize({});
  const r = await m.callback();
  assert.equal(statusCalls, 2);
  assert.equal(claimCalls, 1, "确实进入了重启后的认领路径");
  assert.equal(r.type, "failed");
  assert.doesNotMatch(r.error, /ECONNREFUSED/);
});

test("正常登录成功后确认当前账号已认领，再返回成功", async () => {
  const seen = [];
  const hooks = await WebAI2API(fakeInput(), fixed({
    pollIntervalMs: 0,
    fetchImpl: async (url, init) => {
      const u = new URL(String(url));
      seen.push([u.pathname, init.method]);
      if (u.pathname === "/internal/login/start") {
        return new Response(JSON.stringify({ ok: true, session: "acc-9" }));
      }
      if (u.pathname === "/internal/login/status/acc-9") {
        return new Response(JSON.stringify({ ok: true, state: { status: "success" }, account: { id: "acc-9" } }));
      }
      if (u.pathname === "/internal/login/claim/acc-9") {
        return new Response(JSON.stringify({ ok: true, account_id: "acc-9" }));
      }
      throw new Error(`unexpected route ${u.pathname}`);
    },
  }));
  const method = await hooks.auth.methods[0].authorize({});
  const result = await method.callback();
  assert.equal(result.type, "success");
  assert.deepEqual(seen.at(-1), ["/internal/login/claim/acc-9", "POST"]);
});

for (const status of [404, 409]) {
  test(`登录确认 ${status} 时立即失败，不继续轮询`, async () => {
    let statusCalls = 0;
    let claims = 0;
    const controller = new AbortController();
    const hooks = await WebAI2API(fakeInput(), fixed({
      pollIntervalMs: 0,
      fetchImpl: async (url) => {
        const u = new URL(String(url));
        if (u.pathname === "/internal/login/start") return new Response(JSON.stringify({ ok: true, session: "acc-9" }));
        if (u.pathname === "/internal/login/status/acc-9") {
          if (++statusCalls > 1) controller.abort();
          return new Response(JSON.stringify({ ok: true, state: { status: "success" }, account: { id: "acc-9" } }));
        }
        if (++claims > 1) controller.abort();
        return new Response(JSON.stringify({ ok: false, error: "login not completed" }), { status });
      },
    }));
    const method = await hooks.auth.methods[0].authorize({});
    const result = await method.callback(undefined, { signal: controller.signal });
    assert.equal(result.type, "failed");
    assert.equal(result.error, "login not completed");
    assert.equal(statusCalls, 1);
    assert.equal(claims, 1);
  });
}

for (const cause of [undefined, { code: "UND_ERR_SOCKET" }]) {
  test(`登录启动遇到模糊断线不重复开窗（${cause?.code || "unknown"}）`, async () => {
    let calls = 0;
    const failure = new TypeError("fetch failed", { cause });
    const hooks = WebAI2API(fakeInput(), fixed({
      fetchImpl: async () => {
        if (++calls === 1) throw failure;
        return new Response(JSON.stringify({ ok: true, session: "acc-duplicate" }));
      },
    }));
    await assert.rejects(hooks.auth.methods[0].authorize({}), (err) => err === failure);
    assert.equal(calls, 1);
  });
}

test("登录启动取消后即使连接拒绝也不再重试", async () => {
  let calls = 0;
  const controller = new AbortController();
  const failure = new Error("ECONNREFUSED");
  const hooks = WebAI2API(fakeInput(), fixed({
    fetchImpl: async () => {
      if (++calls === 1) {
        controller.abort();
        throw failure;
      }
      return new Response(JSON.stringify({ ok: true, session: "acc-duplicate" }));
    },
  }));
  await assert.rejects(hooks.auth.methods[0].authorize({}, { signal: controller.signal }), (err) => err === failure);
  assert.equal(calls, 1);
});
