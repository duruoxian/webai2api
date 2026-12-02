import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { WebAI2APIDeepSeek, WebAI2APICantrust } from "../index.mjs";

function fakeInput(extra = {}) {
  return {
    directory: mkdtempSync(path.join(tmpdir(), "webai2api-auth-")),
    $: async () => ({ exitCode: 0 }),
    client: { app: { log: () => {} } },
    magpie: { cardActions: true },
    ...extra,
  };
}

test("usage 无真实额度时不伪造 used，并列出卡片操作", async () => {
  const hooks = await WebAI2APIDeepSeek(fakeInput(), {
    baseUrl: "http://127.0.0.1:8800",
    token: "t",
    fetchImpl: async () =>
      new Response(
        JSON.stringify({
          ok: true,
          usage: { windows: [{ name: "今日请求", display: "3 次", aside: true }] },
        }),
        { status: 200 }
      ),
  });
  const u = await hooks.auth.usage(async () => ({ type: "oauth", access: "acc-1" }));
  assert.equal(u.windows[0].used, undefined);
  assert.equal(u.windows[0].display, "3 次");
  assert.ok(u.actions.some((a) => a.id === "relogin"));
});

test("oauth authorize 返回可打开的 url，callback 轮询到 success", async () => {
  let calls = 0;
  const hooks = await WebAI2APIDeepSeek(fakeInput(), {
    baseUrl: "http://127.0.0.1:8800",
    token: "t",
    pollIntervalMs: 0,
    fetchImpl: async (url) => {
      calls += 1;
      if (String(url).endsWith("/internal/login/start")) {
        return new Response(JSON.stringify({ ok: true, session: "acc-9" }), {
          status: 200,
        });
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
  });
  const m = await hooks.auth.methods[0].authorize({});
  assert.equal(m.url, "http://127.0.0.1:8800/internal/login/acc-9");
  assert.equal(m.method, "auto");
  const r = await m.callback();
  assert.deepEqual(r, {
    type: "success",
    access: "acc-9",
    accountId: "我的号",
    expires: 0,
  });
  assert.ok(calls >= 2);
});

test("CanTrustAI 用 api key 建 sidecar 账号并固定请求到它", async () => {
  const seen = {};
  const hooks = await WebAI2APICantrust(fakeInput(), {
    baseUrl: "http://127.0.0.1:8800",
    token: "t",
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
  });
  assert.equal(hooks.auth.methods[0].type, "api");
  const loaded = await hooks.auth.loader(async () => ({
    type: "api",
    key: "sk-test",
  }));
  const payload = JSON.parse(seen.body);
  assert.equal(payload.key, "sk-test");
  await loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST",
    body: "{}",
  });
  assert.equal(seen.headers.get("x-account-id"), "acc-2");
});

test("checkin action 调内部接口并返回人话", async () => {
  const seen = [];
  const hooks = await WebAI2APICantrust(fakeInput(), {
    baseUrl: "http://127.0.0.1:8800",
    token: "t",
    fetchImpl: async (url) => {
      seen.push(String(url));
      if (String(url).endsWith("/internal/accounts")) {
        return new Response(
          JSON.stringify({ ok: true, account: { id: "acc-2", name: "CT" } }),
          { status: 200 }
        );
      }
      return new Response(
        JSON.stringify({ ok: true, outcome: "inactive" }),
        { status: 200 }
      );
    },
  });
  const r = await hooks.auth.action(
    async () => ({ type: "api", key: "sk-test" }),
    {},
    { id: "checkin" }
  );
  assert.ok(seen.some((u) => u.endsWith("/internal/checkin")));
  assert.ok(r.message.includes("没有可签到"));
});
