import assert from "node:assert/strict";
import test from "node:test";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { WebAI2API } from "../index.mjs";
import { createModelLoader } from "../src/registry.mjs";

const fellBack = Symbol.for("magpie.fellBack");
const baseUrl = "http://sidecar.invalid:18477";
const account = (id, platform = "chatglm") => ({ metadata: { account: id, platform } });
const catalog = (...rows) => Response.json({ data: rows });
const error = (status = 503) => new Response(null, { status });

function setupHooks(t, fetchImpl) {
  t.mock.method(globalThis, "fetch", async () => assert.fail("registry tests must use the mock sidecar"));
  const directory = mkdtempSync(path.join(tmpdir(), "webai2api-registry-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  // 即便宿主还未把新登录写入文件，读取目录也不能触发任何账号变更。
  writeFileSync(path.join(directory, "plugin-auth.json"), "{}");
  return WebAI2API({ directory }, { baseUrl, token: "fixture", fetchImpl });
}

const setup = (t, fetchImpl) => setupHooks(t, fetchImpl).provider.models;

test("a registry refresh reads only the catalog and builds complete runtime models", async (t) => {
  const calls = [];
  const load = setup(t, async (url, init) => {
    const headers = new Headers(init.headers);
    calls.push([url, init.method, headers.get("x-webai-catalog"), headers.get("x-account-id")]);
    return catalog({
      id: "GLM-5.4", owned_by: "chatglm-web", tag: "需重新登录", discovery: { status: "discovered" },
      capabilities: { input: ["text", "image"], output: ["text"], reasoning: { supported: false } },
    });
  });
  const models = await load({}, { auth: account("acc-test"), refresh: true });
  assert.deepEqual(calls, [[baseUrl + "/v1/models?refresh=1", "GET", "registry", "acc-test"]]);
  const model = models["GLM-5.4"];
  assert.equal(model.id, "GLM-5.4");
  assert.equal(model.providerID, "webai2api");
  assert.equal(model.status, "active");
  assert.equal(model.tag, "需重新登录");
  assert.equal(model.api.url, baseUrl + "/v1");
  assert.equal(model.api.id, model.id);
  assert.deepEqual(model.headers, {});
  assert.deepEqual(model.cost, { input: 0, output: 0, cache: { read: 0, write: 0 } });
  assert.equal(model.variants, undefined);
  assert.equal(model.capabilities.reasoning, false);
  assert.equal(model.capabilities.attachment, true);
  assert.equal(model.capabilities.toolcall, true);
  assert.deepEqual(model.capabilities.input, { text: true, image: true, audio: false, video: false, pdf: false });
  assert.equal(model.capabilities.output.image, false);
  assert.equal(models[fellBack], undefined);
});

test("current and previously registered Yuanbao session keys use the same wire model", async (t) => {
  const load = setup(t, async () => catalog({ id: "ds" }, { id: "hy4" }, { id: "hy4-flash" }));
  const current = await load();
  assert.deepEqual(Object.keys(current), ["yuanbao-deepseek", "hunyuan-4", "hunyuan-4-flash"]);
  const host = { models: {
    "yuanbao-deepseek": { api: { id: "yuanbao-deepseek" } },
    "yb-deepseek-v3": { api: { id: "yb-deepseek-v3" } },
    ds: {}, hy4: {}, "hy4-flash": {},
    "yb-hunyuan": { provider: "custom" },
    "GLM-5.4": {},
  } };
  const before = structuredClone(host);
  const restored = await load(host);
  for (const [key, wire] of [
    ["yuanbao-deepseek", "ds"], ["yb-deepseek-v3", "ds"], ["ds", "ds"],
    ["hunyuan-4", "hy4"], ["hy4", "hy4"], ["hunyuan-4-flash", "hy4-flash"], ["hy4-flash", "hy4-flash"],
  ]) {
    assert.equal(restored[key].id, key);
    assert.equal(restored[key].api.id, wire);
  }
  assert.equal(restored["yb-hunyuan"], undefined);
  assert.equal(restored["GLM-5.4"], undefined);
  assert.deepEqual(host, before);
});

test("explicit registrations take precedence over generated display names and old aliases", async (t) => {
  const load = setup(t, async () => catalog(
    { id: "ds", provider: "yuanbao" },
    { id: "yuanbao-deepseek", provider: "custom" },
    { id: "yb-deepseek-v3", provider: "custom" },
    { id: "hy4", provider: "yuanbao" },
    { id: "hunyuan-4", provider: "qwen" },
  ));
  const models = await load({ models: { "yb-deepseek-v3": {}, "hunyuan-4": { api: { id: "hy4" } } } });
  assert.deepEqual(Object.keys(models), ["hunyuan-4", "ds", "hy4"]);
  assert.equal(models["hunyuan-4"].options.webai2apiPlatform, "qwen");
  assert.equal(models["hunyuan-4"].api.id, "hunyuan-4");
  assert.equal(models.hy4.api.id, "hy4");
});

test("refresh restores only existing same-platform keys with one webai2api prefix", async (t) => {
  const load = setup(t, async () => catalog(
    { id: "kimi-k3", owned_by: "kimi-web" }, { id: "qwen3.7-plus", owned_by: "qwen-web" },
    { id: "hy4", owned_by: "yuanbao-web" }, { id: "GLM-5.4", owned_by: "chatglm-web" },
  ));
  const pairs = [
    ["webai2api/kimi-k3", "kimi-k3"], ["webai2api/QWEN3.7-PLUS", "qwen3.7-plus"],
    ["webai2api/hunyuan-4", "hy4"],
  ];
  const host = { models: {
    ...Object.fromEntries(pairs.map(([key]) => [key, { api: { id: key } }])),
    "other/kimi-k3": {}, "webai2api/webai2api/kimi-k3": {}, "webai2api/kimi-k2.8": {},
    "webai2api/GLM-5.4": { provider: "custom" }, "webai2api/hy4": { provider: "kimi" },
  } };
  const models = await load(host, { refresh: true });
  for (const [key, wire] of pairs) {
    assert.equal(models[key]?.id, key);
    assert.equal(models[key].api.id, wire);
  }
  assert.deepEqual(Object.keys(models).filter((id) => id.includes("/")).sort(), pairs.map(([key]) => key).sort());
});

test("an explicitly registered full ID keeps its own platform when the short name also exists", async (t) => {
  const full = "webai2api/kimi-k3";
  const seen = [];
  const hooks = setupHooks(t, async (url, init) => {
    if (url === baseUrl + "/v1/models") return catalog(
      { id: full, provider: "chatglm" }, { id: "kimi-k3", provider: "kimi" },
    );
    assert.equal(url, baseUrl + "/v1/chat/completions");
    seen.push([JSON.parse(init.body).model, init.headers.get("x-account-id")]);
    return Response.json({ choices: [] });
  });
  const models = await hooks.provider.models();
  assert.equal(models[full].api.id, full);
  const loader = await hooks.auth.loader(async () => account("acc-glm"), { models });
  for (const model of [full, "kimi-k3"]) {
    await loader.fetch(baseUrl + "/v1/chat/completions", {
      method: "POST", body: JSON.stringify({ model, messages: [] }),
    });
  }
  assert.deepEqual(seen, [[full, "acc-glm"], ["kimi-k3", null]]);
});

test("a Yuanbao display key does not inherit another platform's API or options", async (t) => {
  const load = setup(t, async () => catalog({ id: "hy4", owned_by: "yuanbao-web" }));
  const models = await load({ models: {
    "hunyuan-4": { provider: "custom", api: { id: "unrelated", npm: "custom-sdk" }, options: { stale: true } },
    hy4: { owned_by: "qwen-web", api: { id: "also-unrelated" }, options: { old: true } },
  } });
  const model = models["hunyuan-4"];
  assert.equal(model.api.id, "hy4");
  assert.equal(model.api.npm, "@ai-sdk/openai-compatible");
  assert.deepEqual(model.options, { webai2apiPlatform: "yuanbao" });
});

test("unqualified host metadata can still customize an explicitly owned model with an opaque ID", async (t) => {
  const load = setup(t, async () => catalog({ id: "local-name", provider: "chatglm" }));
  const models = await load({ models: { "local-name": { api: { id: "upstream-name", npm: "host-sdk" } } } });
  assert.equal(models["local-name"].api.id, "upstream-name");
  assert.equal(models["local-name"].api.npm, "host-sdk");
});

test("failed refreshes reuse only the last good rows and apply current host options", async (t) => {
  const responses = [
    catalog({ id: "GLM-6" }), error(), new Response("invalid JSON"),
    catalog({ id: "kimi-k3" }), catalog(), error(),
  ];
  const load = setup(t, async () => responses.shift());
  const previous = await load({ models: { "GLM-6": { options: { old: true } } } });
  previous["GLM-6"].limit.context = 1;
  const host = { models: { "GLM-6": { options: { current: true } }, "kimi-k3": {} } };
  for (let i = 0; i < 2; i++) {
    const models = await load(host);
    assert.deepEqual(Object.keys(models), ["GLM-6"]);
    assert.equal(models["GLM-6"].limit.context, 131072);
    assert.deepEqual(models["GLM-6"].options, { current: true, webai2apiPlatform: "chatglm" });
    assert.equal(models[fellBack], true);
  }
  assert.deepEqual(Object.keys(await load(host)), ["kimi-k3"]);
  const empty = await load(host);
  assert.deepEqual(empty, {});
  assert.equal(empty[fellBack], undefined);
  const offline = await load(host);
  assert.deepEqual(offline, {});
  assert.equal(offline[fellBack], true);
});

test("bad optional metadata cannot invalidate a session or publish malformed limits", async (t) => {
  const load = setup(t, async () => catalog({
    id: "GLM-5.4", limit: { context: -1, output: 2048 }, variants: [null, { toString: null }],
    tag: { toString: null }, capabilities: { input: "bad" },
  }));
  const model = (await load())["GLM-5.4"];
  assert.deepEqual(model.limit, { context: 1048576, output: 2048 });
  assert.deepEqual(Object.keys(model.variants), ["low", "medium", "high"]);
  assert.equal(model.capabilities.attachment, false);
  assert.equal(model.tag, undefined);
});

test("case-only spelling changes preserve a previously selected session key", async (t) => {
  const load = setup(t, async () => catalog({ id: "GLM-5.4" }));
  const models = await load({ models: { "glm-5.4": { api: { id: "glm-5.4" } } } });
  assert.equal(models["glm-5.4"].id, "glm-5.4");
  assert.equal(models["glm-5.4"].api.id, "GLM-5.4");
  assert.equal(models["GLM-5.4"].api.id, "GLM-5.4");
});

test("registry snapshots are isolated by account, platform, plugin and sidecar instance", async (t) => {
  const requests = [catalog({ id: "GLM-6" }), error(), error(), error()];
  const load = setup(t, async () => requests.shift());
  const a = { auth: account("acc-a") };
  const b = { auth: account("acc-b") };
  await load({}, a);
  assert.equal((await load({}, b))["GLM-6"], undefined);
  assert.equal((await load({}, { auth: account("acc-a", "qwen") }))["GLM-6"], undefined);
  assert.deepEqual(Object.keys(await load({}, a)), ["GLM-6"]);
  assert.equal((await setup(t, async () => error())({}, a))["GLM-6"], undefined);

  let sc = { baseUrl, token: "fixture" };
  const results = [catalog({ id: "GLM-6" }), error()];
  const restarting = createModelLoader({
    getSidecar: async () => sc, ensureAccount: async () => ({ account: "acc-a" }),
    fetchImpl: async () => results.shift(),
  });
  await restarting();
  sc = { ...sc };
  assert.equal((await restarting())["GLM-6"], undefined);
});

for (const status of [401, 403]) {
  test("HTTP " + status + " clears previous permissions until the next successful refresh", async (t) => {
    const responses = [catalog({ id: "GLM-6" }), error(status), error(), catalog({ id: "kimi-k3" })];
    const load = setup(t, async () => responses.shift());
    const host = { models: await load() };
    for (let i = 0; i < 2; i++) {
      const denied = await load(host);
      assert.deepEqual(denied, {});
      assert.equal(denied[fellBack], true);
    }
    assert.deepEqual(Object.keys(await load(host)), ["kimi-k3"]);
  });
}

test("a slow old response cannot overwrite a later authoritative empty registry", async (t) => {
  let unblock, started;
  const waiting = new Promise((resolve) => { unblock = resolve; });
  const ready = new Promise((resolve) => { started = resolve; });
  const responses = [waiting, catalog(), error()];
  const load = setup(t, async () => {
    const next = responses.shift();
    started();
    return next;
  });
  const first = load();
  await ready;
  assert.deepEqual(await load({}, { refresh: true }), {});
  unblock(catalog({ id: "GLM-6" }));
  assert.deepEqual(await first, {});
  assert.deepEqual(await load(), {});
});
