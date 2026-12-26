import assert from "node:assert/strict";
import test, { beforeEach } from "node:test";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { WebAI2API } from "../index.mjs";

const sidecar = "http://sidecar.invalid:18442";
const chatPath = "/v1/chat/completions";
const chatUrl = "http://client.invalid" + chatPath;
const signedIn = (account, platform = "kimi") => ({ type: "oauth", access: account, metadata: { account, platform } });
const ok = () => Response.json({ choices: [] });
const send = (loader, model = "kimi-k3") => loader.fetch(chatUrl, {
  method: "POST", body: JSON.stringify({ model, messages: [] }),
});
const pin = (init) => init.headers.get("x-account-id");

beforeEach((t) => {
  t.mock.method(globalThis, "fetch", async () => assert.fail("account tests must use the mock sidecar"));
  const directory = mkdtempSync(path.join(tmpdir(), "webai2api-accounts-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  t.hooks = (fetchImpl, magpie = {}, token = "fixture") => WebAI2API({ directory, magpie }, {
    baseUrl: sidecar, token, pollIntervalMs: 0, fetchImpl,
  });
});

test("one loader follows re-login, sign-out and pool changes without reusing an old pin", async (t) => {
  const pins = [];
  let pooled = false;
  let current = signedIn("acc-first");
  const hooks = t.hooks(async (_url, init) => {
    pins.push(pin(init));
    return ok();
  }, { option: () => pooled });
  const loader = await hooks.auth.loader(async () => current);
  await send(loader);
  current = signedIn("acc-second", " KIMI ");
  await send(loader);
  current = undefined;
  await assert.rejects(send(loader), /还没有登录账号/);
  pooled = true;
  await send(loader);
  current = signedIn("acc-third");
  await send(loader);
  pooled = false;
  await send(loader);
  assert.deepEqual(pins, ["acc-first", "acc-second", null, null, "acc-third"]);
});

test("concurrent legacy lookup and a connection-refused retry keep their original account", async (t) => {
  const pins = [];
  let current = { access: "acc-old" };
  let unblock, started;
  const pending = new Promise((resolve) => { unblock = resolve; });
  const ready = new Promise((resolve) => { started = resolve; });
  const hooks = t.hooks(async (url, init) => {
    if (url.endsWith("/internal/accounts")) {
      started();
      await pending;
      return Response.json({ ok: true, accounts: [{ id: "acc-old", provider: "kimi" }] });
    }
    pins.push(pin(init));
    if (pins.length === 2) throw Object.assign(new Error("fixture"), { code: "ECONNREFUSED" });
    return ok();
  });
  const loader = await hooks.auth.loader(async () => current);
  const first = send(loader);
  await ready;
  current = signedIn("acc-new");
  await send(loader);
  unblock();
  await first;
  assert.deepEqual(pins, ["acc-new", "acc-old", "acc-old"]);
});

test("SDK Request preserves method, bytes, query, headers and cancellation while overriding stale pins", async (t) => {
  const seen = [];
  const hooks = t.hooks(async (url, init) => {
    seen.push({ url, ...init });
    return ok();
  });
  const loader = await hooks.auth.loader(async () => signedIn("acc-bound"));
  const controller = new AbortController();
  const body = JSON.stringify({ model: "webai2api/kimi-k3", messages: [{ role: "user", content: "离线样例" }] });
  const request = () => new Request(chatUrl + "?trace=test", {
    method: "POST", headers: { "x-account-id": "acc-stale", "x-fixture": "keep" },
    body, signal: controller.signal,
  });
  await loader.fetch(request());
  controller.abort();
  await assert.rejects(loader.fetch(request()), { name: "AbortError" });
  assert.equal(seen.length, 1);
  assert.equal(seen[0].url, sidecar + chatPath + "?trace=test");
  assert.equal(seen[0].method, "POST");
  assert.equal(new TextDecoder().decode(seen[0].body), body);
  assert.equal(seen[0].headers.get("x-fixture"), "keep");
  assert.equal(pin(seen[0]), "acc-bound");
  assert.equal(seen[0].signal.aborted, true);
});

test("separate fixed configurations never borrow another instance's authorization at the same address", async (t) => {
  const seen = [];
  const connect = async (label) => t.hooks(async (_url, init) => {
    seen.push(init.headers.get("authorization") === "Bearer fixture-" + label);
    return ok();
  }, {}, "fixture-" + label).auth.loader(async () => signedIn("acc-test"));
  const first = await connect("first");
  const second = await connect("second");
  await Promise.all([send(first), send(second)]);
  await send(first);
  assert.deepEqual(seen, [true, true, true]);
});

for (const reason of ["account_unavailable", "upstream_auth", "api_key_invalid"]) {
  test("recognized 401 " + reason + " is isolated without replaying or exposing the original payload", async (t) => {
    let cancelled = 0;
    const calls = [];
    const hooks = t.hooks(async (url) => {
      calls.push(url);
      return new Response(new ReadableStream({
        start(controller) { controller.enqueue(new TextEncoder().encode("private-fixture-message")); },
        cancel() { cancelled++; },
      }), { status: 401, headers: {
        "x-webai-reason": reason, "x-request-id": "fixture-id", "www-authenticate": "fixture",
        "content-length": "23", "content-encoding": "gzip", "content-type": "text/event-stream",
      } });
    });
    const loader = await hooks.auth.loader(async () => signedIn("acc-qwen", "qwen"));
    const response = await send(loader);
    assert.equal(response.status, 422);
    assert.equal(response.headers.get("x-should-retry"), "false");
    assert.equal(response.headers.get("x-webai2api-original-status"), "401");
    assert.equal(response.headers.get("x-webai-reason"), reason);
    assert.equal(response.headers.get("x-request-id"), "fixture-id");
    assert.match(response.headers.get("content-type"), /^application\/json/);
    for (const key of ["content-length", "content-encoding", "www-authenticate"]) {
      assert.equal(response.headers.has(key), false);
    }
    const { error } = await response.json();
    assert.equal(error.code, reason);
    assert.match(error.message, reason === "api_key_invalid" ? /本地服务/ : /Kimi/);
    if (reason === "account_unavailable") assert.match(error.message, /有效账号.*重新登录.*重新获取模型/);
    if (reason === "upstream_auth") assert.match(error.message, /拒绝了本次登录验证/);
    assert.doesNotMatch(error.message, /private-fixture-message|Qwen/);
    assert.equal(cancelled, 1);
    assert.deepEqual(calls, [sidecar + chatPath]);
  });
}

test("unknown 401 preserves status, reason and original body without a retry", async (t) => {
  const original = new Response("fixture message", { status: 401, headers: { "x-webai-reason": "other" } });
  const loader = await t.hooks(async () => original).auth.loader(async () => signedIn("acc-test"));
  const response = await send(loader);
  assert.equal(response.status, 401);
  assert.equal(response.headers.get("x-webai-reason"), "other");
  assert.equal(response.headers.get("x-should-retry"), "false");
  assert.equal(await response.text(), "fixture message");
});

test("a pinned 429 cannot be replaced by a 401 on an alternate model", async (t) => {
  const calls = [];
  const hooks = t.hooks(async (url, init) => {
    calls.push([url, pin(init), init.body]);
    return calls.length === 1
      ? new Response("limited", { status: 429, headers: { "x-webai-reason": "rate_limited" } })
      : new Response(null, { status: 401, headers: { "x-webai-reason": "upstream_auth" } });
  });
  const loader = await hooks.auth.loader(async () => signedIn("acc-bound"));
  const response = await send(loader);
  assert.equal(response.status, 429);
  assert.equal(response.headers.get("x-should-retry"), "false");
  assert.equal(response.headers.get("x-webai-reason"), "rate_limited");
  assert.equal(await response.text(), "limited");
  assert.deepEqual(calls, [[sidecar + chatPath, "acc-bound", JSON.stringify({ model: "kimi-k3", messages: [] })]]);
});

test("only explicit expiry on an individually bound account changes Magpie sign-in status", async (t) => {
  const paths = [];
  let pooled = false;
  let status;
  const hooks = t.hooks(async (url) => {
    paths.push(url.slice(sidecar.length));
    return Response.json({ ok: true, usage: {
      windows: [{ display: "3 次" }], account_status: status, signIn: "expired",
    } });
  }, { option: () => pooled });
  const usage = () => hooks.auth.usage(async () => signedIn("acc-selected"));
  for (status of [undefined, "unknown", "disabled", "keys_lost", "expired"]) {
    const report = await usage();
    assert.deepEqual(report, { windows: [{ display: "3 次" }], signIn: status === "expired" ? "expired" : "kept" });
    assert.equal(paths.at(-1), "/internal/usage?account=acc-selected");
  }
  pooled = true;
  assert.equal((await usage()).signIn, "kept");
  assert.equal(paths.at(-1), "/internal/usage");
});

test("unreachable or unauthorized local usage never signs the website account out", async (t) => {
  let attempts = 0;
  const hooks = t.hooks(async () => {
    if (++attempts === 1) throw new Error("ECONNREFUSED");
    return Response.json({ ok: false, error: "private-fixture-message" }, { status: 401 });
  });
  for (const pattern of [/本地服务正在启动/, /本地服务/]) {
    const report = await hooks.auth.usage(async () => signedIn("acc-selected"));
    assert.deepEqual(report.windows, []);
    assert.equal(report.signIn, "kept");
    assert.match(report.error, pattern);
    assert.doesNotMatch(report.error, /ECONNREFUSED|private-fixture-message/);
  }
});

for (const stage of ["start", "status", "claim", "pending"]) {
  test("local 401 at login " + stage + " returns immediately without exposing raw errors", async (t) => {
    const steps = [];
    const controller = new AbortController();
    const hooks = t.hooks(async (url) => {
      const step = new URL(url).pathname.split("/")[3];
      if (step === "pending") assert.equal(new URL(url).searchParams.get("session"), "acc-login");
      steps.push(step);
      if (steps.length > 4) controller.abort();
      if (step === stage) return Response.json({ error: "private-fixture-message" }, { status: 401 });
      if (step === "start") return Response.json({ ok: true, session: "acc-login" });
      return Response.json({
        ok: true, started_at: steps.length, state: { status: stage === "pending" ? "waiting" : "success" },
        account: { id: "acc-login" },
      });
    });
    const start = await hooks.auth.methods[0].authorize();
    const result = stage === "start" ? start : await start.callback(null, { signal: controller.signal });
    assert.equal(result.type, "failed");
    assert.match(result.error, /本地服务/);
    assert.doesNotMatch(result.error, /private-fixture-message|登录已失效/);
    assert.deepEqual(steps, {
      start: ["start"], status: ["start", "status"], claim: ["start", "status", "claim"],
      pending: ["start", "status", "status", "pending"],
    }[stage]);
  });
}
