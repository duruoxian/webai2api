import assert from "node:assert/strict";
import test, { after, beforeEach } from "node:test";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { WebAI2API } from "../index.mjs";
import { magpieCombinedModels, platformForModel } from "../src/providers.mjs";

const directories = [];
const fellBack = Symbol.for("magpie.fellBack");
const json = (body, init) => new Response(JSON.stringify(body), init);
const signedIn = () => ({
  type: "oauth",
  access: "acc-catalog-yuanbao",
  metadata: { account: "acc-catalog-yuanbao", platform: "yuanbao" },
});

beforeEach((t) => {
  t.mock.method(globalThis, "fetch", async () => {
    assert.fail("catalog tests must use injected fetch, never the network");
  });
});
after(() => {
  for (const directory of directories) rmSync(directory, { recursive: true, force: true });
});

function hooksWith(fetchImpl) {
  const directory = mkdtempSync(path.join(tmpdir(), "webai2api-catalog-ownership-"));
  directories.push(directory);
  return WebAI2API({ directory, client: { app: { log() {} } } }, {
    baseUrl: "http://127.0.0.1:8864",
    token: "catalog-fixture-token",
    fetchImpl,
  });
}

const discover = (hooks, models = {}) => hooks.provider.models({ models }, { auth: signedIn() });
const request = (loaded, model) => loaded.fetch("http://placeholder/v1/chat/completions", {
  method: "POST",
  body: JSON.stringify({ model, messages: [] }),
});

for (const [label, retired] of [
  ["legacy unowned id", { id: "GLM-5.3" }],
  ["explicit provider", { id: "GLM-5.3", provider: "chatglm" }],
  ["explicit owned_by", { id: "GLM-5.3", owned_by: "chatglm-web" }],
  ["normalized id and owner", { id: " glm-5.3 ", provider: " ChatGLM " }],
]) {
  test(`successful old sidecar catalog cannot revive retired Zhipu built-ins: ${label}`, async () => {
    const hooks = hooksWith(async () => json({ data: [
      retired,
      { id: "GLM-5.4", provider: "chatglm" },
      { id: "GLM-5.3-Flash", owned_by: "chatglm-web" },
      { id: "GLM-5.5", capabilities: { reasoning: {} } },
      { id: "kimi-k3" },
    ] }));
    const original = Object.freeze({ "GLM-5.3": Object.freeze({ name: "old built-in" }) });
    const models = await discover(hooks, original);
    assert.deepEqual(Object.keys(models), ["GLM-5.4", "GLM-5.3-Flash", "GLM-5.5", "kimi-k3"]);
    assert.equal(models["GLM-5.4"].name, "GLM-5.4");
    assert.equal(models["GLM-5.3-Flash"].name, "GLM-5.3-Flash");
    assert.equal(models["GLM-5.5"].reasoning, undefined);
    assert.equal(models["GLM-5.5"].variants, undefined);
    assert.equal(models[fellBack], undefined);
    assert.equal(original["GLM-5.3"].name, "old built-in");
  });
}

test("a retired-only successful catalog is authoritative empty, without inserting new built-ins", async () => {
  const hooks = hooksWith(async () => json({ data: [{ id: "GLM-5.3", provider: "chatglm" }] }));
  const original = { "GLM-5.3": { name: "old built-in" }, ds: {} };
  const models = await discover(hooks, original);
  assert.deepEqual(models, {});
  assert.equal(models[fellBack], undefined);
  assert.deepEqual(Object.keys(original), ["GLM-5.3", "ds"]);
});

for (const provider of ["my-custom", "yuanbao"]) {
  test(`successful GLM-5.3 ownership takes priority over its retired built-in id: ${provider}`, async () => {
    const hooks = hooksWith(async () => json({ data: [{ id: "GLM-5.3", provider }] }));
    const models = await discover(hooks);
    assert.deepEqual(Object.keys(models), provider === "my-custom" ? [] : ["GLM-5.3"]);
    assert.equal(models[fellBack], undefined);
    if (provider === "yuanbao") assert.equal(models["GLM-5.3"].options.webai2apiPlatform, "yuanbao");
  });
}

for (const [label, respond] of [
  ["transport error", async () => { throw new Error("fixture offline"); }],
  ["HTTP error", async () => json({ data: [] }, { status: 503 })],
  ["invalid JSON", async () => new Response("not json")],
  ["invalid catalog", async () => json({ data: [null] })],
]) {
  test(`failed refresh filters old built-ins without mutation and marks the copied fallback: ${label}`, async () => {
    const hooks = hooksWith(respond);
    const survivors = {
      "GLM-5.4": Object.freeze({ options: Object.freeze({ fixtureOption: "keep" }) }),
      "GLM-5.3-Flash": Object.freeze({ name: "keep flash" }),
      ds: Object.freeze({ api: Object.freeze({ id: "ds", npm: "custom-sdk", url: "http://old.invalid/v1" }) }),
      customChoice: Object.freeze({ api: Object.freeze({ id: "GLM-5.3" }), provider: "my-custom" }),
    };
    const original = Object.freeze({
      "GLM-5.3": Object.freeze({ api: Object.freeze({ id: "glm-upstream", fixtureExtension: true }) }),
      "glm-5.3": Object.freeze({}),
      "webai2api/GLM-5.3": Object.freeze({}),
      legacyChoice: Object.freeze({ id: "GLM-5.3", api: Object.freeze({ id: "glm-upstream" }) }),
      wireChoice: Object.freeze({ api: Object.freeze({ id: "GLM-5.3" }) }),
      qualifiedWireChoice: Object.freeze({ api: Object.freeze({ id: "webai2api/GLM-5.3" }) }),
      ...survivors,
    });
    const before = structuredClone(original);
    const models = await discover(hooks, original);
    assert.notEqual(models, original);
    assert.deepEqual(Object.keys(models), Object.keys(survivors));
    for (const [id, model] of Object.entries(survivors)) assert.equal(models[id], model, id);
    assert.equal(models[fellBack], true);
    assert.equal(Object.getOwnPropertyDescriptor(models, fellBack).enumerable, false);
    assert.deepEqual(original, before);
    assert.equal(original[fellBack], undefined);

    const onlyRetired = Object.freeze({ "GLM-5.3": Object.freeze({}) });
    const empty = await discover(hooks, onlyRetired);
    assert.deepEqual(empty, {});
    assert.equal(empty[fellBack], true);
    assert.deepEqual(Object.keys(onlyRetired), ["GLM-5.3"]);
  });
}

for (const [label, ownership, retired] of [
  ["unowned legacy model", {}, true],
  ["explicit built-in provider", { provider: "chatglm" }, true],
  ["explicit built-in owner", { owned_by: "chatglm-web" }, true],
  ["compiled built-in overrides old custom options", { options: { webai2apiPlatform: "chatglm", provider: "my-custom" } }, true],
  ["declared built-in overrides compiled custom owner", { provider: "chatglm", options: { webai2apiPlatform: "my-custom" } }, true],
  ["declared custom overrides other ownership", { provider: "my-custom", owned_by: "chatglm-web", options: { webai2apiPlatform: "chatglm" } }, false],
  ["explicit custom owner", { owned_by: "my-custom-web" }, false],
  ["custom provider in options", { options: { provider: "my-custom" } }, false],
  ["custom owner in options", { options: { owned_by: "my-custom-web" } }, false],
  ["compiled custom overrides old built-in options", { options: { webai2apiPlatform: "my-custom", provider: "chatglm" } }, false],
  ["another built-in provider", { provider: "qwen" }, false],
]) {
  test(`failed refresh respects GLM-5.3 ownership and unaffected catalog identity: ${label}`, async () => {
    const hooks = hooksWith(async () => { throw new Error("fixture offline"); });
    const original = {
      "GLM-5.3": Object.freeze({ ...ownership }),
      alias: Object.freeze({ ...ownership, api: Object.freeze({ id: "GLM-5.3" }) }),
      ds: Object.freeze({ name: "keep" }),
    };
    Object.defineProperty(original, fellBack, { value: true });
    Object.freeze(original);
    const before = structuredClone(original);
    const models = await discover(hooks, original);
    if (retired) {
      assert.notEqual(models, original);
      assert.deepEqual(Object.keys(models), ["ds"]);
    } else {
      assert.equal(models, original);
    }
    assert.equal(models.ds, original.ds);
    assert.equal(models[fellBack], true);
    assert.equal(Object.getOwnPropertyDescriptor(models, fellBack).enumerable, false);
    assert.deepEqual(original, before);
    assert.equal(original[fellBack], true);
  });
}

for (const [label, original] of [
  ["without an old catalog", {}],
  ["with an old catalog", { ds: { name: "stale model" } }],
]) {
  test(`successful empty catalog stays empty ${label}`, async () => {
    const hooks = hooksWith(async () => json({ data: [] }));
    const models = await discover(hooks, original);
    assert.deepEqual(models, {});
    assert.notEqual(models, original);
    assert.equal(models[fellBack], undefined);
  });
}

for (const [label, body] of [
  ["null envelope", null],
  ["array envelope", []],
  ["missing data", {}],
  ["null data", { data: null }],
  ["object data", { data: {} }],
  ["string data", { data: "invalid" }],
  ["null model", { data: [null] }],
  ["non-string model id", { data: [{ id: 42 }] }],
  ["empty model id", { data: [{ id: " " }] }],
]) {
  test(`invalid catalog falls back rather than clearing models: ${label}`, async () => {
    const hooks = hooksWith(async () => json(body));
    const original = { ds: { name: "keep existing model" } };
    assert.equal(await discover(hooks, original), original);
    const cold = await discover(hooks);
    assert.deepEqual(Object.keys(cold), Object.keys(magpieCombinedModels()));
    assert.equal(cold[fellBack], true);
    assert.equal(Object.getOwnPropertyDescriptor(cold, fellBack).enumerable, false);
  });
}

for (const [label, respond] of [
  ["transport error", async () => { throw new Error("fixture offline"); }],
  ["HTTP error", async () => json({ data: [] }, { status: 503 })],
  ["invalid JSON", async () => new Response("not json")],
]) {
  test(`failed catalog preserves Magpie fallback identity and marker: ${label}`, async () => {
    const hooks = hooksWith(respond);
    const original = { ds: { name: "keep existing model" } };
    assert.equal(await discover(hooks, original), original);
    const cold = await discover(hooks);
    assert.equal(cold[fellBack], true);
    assert.deepEqual(Object.keys(cold), Object.keys(magpieCombinedModels()));
  });
}

test("explicit catalog ownership wins over static ids and prefixes", async () => {
  const hooks = hooksWith(async () => json({ data: [
    { id: "ds", owned_by: "my-custom-web" },
    { id: "hy4", provider: "my-custom" },
    { id: "yb-hunyuan", owned_by: "my-custom-web" },
    { id: "deepseek-v4.1-flash", provider: "my-custom" },
    { id: "deepseek-reasoner", owned_by: "yuanbao-web" },
    { id: "my-yuanbao-alias", provider: "yuanbao" },
    { id: "unowned-custom-alias" },
    { id: "qwen3.7-plus", owned_by: "qwen-web" },
  ] }));
  const models = await discover(hooks);
  assert.deepEqual(Object.keys(models), ["qwen3.7-plus", "deepseek-reasoner", "my-yuanbao-alias"]);
  assert.equal(models[fellBack], undefined);
});

test("a valid custom-only catalog is an empty built-in catalog, not a refresh failure", async () => {
  const hooks = hooksWith(async () => json({ data: [
    { id: "yb-hunyuan", owned_by: "my-custom-web" },
    { id: "ds", owned_by: "my-custom-web" },
    { id: "hy4-flash", provider: "my-custom" },
  ] }));
  const models = await discover(hooks, { ds: { name: "stale built-in model" } });
  assert.deepEqual(models, {});
  assert.equal(models[fellBack], undefined);
});

test("catalog records without ownership keep legacy prefix compatibility", async () => {
  const ids = ["ds", "hy4", "hy4-flash", "yb-hunyuan", "GLM-5.5", "deepseek-chat"];
  const hooks = hooksWith(async () => json({ data: ids.map((id) => ({ id })) }));
  assert.deepEqual(Object.keys(await discover(hooks)), [
    "GLM-5.5", "yuanbao-deepseek", "hunyuan-4", "hunyuan-4-flash", "yb-hunyuan", "deepseek-chat",
  ]);
});

test("remote name and display override static names without reviving disabled reasoning", async () => {
  const hooks = hooksWith(async () => json({ data: [
    { id: "ds", name: "我的深度模型 · DS", capabilities: { reasoning: { supported: false } }, variants: ["low", "high"] },
    { id: "hy4", display: "元宝专家 · 自定义" },
    { id: "hy4-flash", name: "远端名称", display: "备选显示名称" },
    { id: "GLM-5.4" },
  ] }));
  const models = await discover(hooks);
  assert.equal(models["yuanbao-deepseek"].name, "我的深度模型 · DS");
  assert.equal(models["yuanbao-deepseek"].api.id, "ds");
  assert.equal(models["hunyuan-4"].name, "元宝专家 · 自定义");
  assert.equal(models["hunyuan-4"].api.id, "hy4");
  assert.equal(models["hunyuan-4-flash"].name, "远端名称");
  assert.equal(models["hunyuan-4-flash"].api.id, "hy4-flash");
  assert.equal(models["GLM-5.4"].name, "GLM-5.4");
  assert.equal(models["yuanbao-deepseek"].reasoning, false);
  assert.equal(models["yuanbao-deepseek"].variants, undefined);
  assert.deepEqual(models["hunyuan-4-flash"].variants, { low: {}, high: {} });
});

test("platform lookup uses explicit metadata and only infers unowned models", () => {
  assert.equal(platformForModel("ds", { owned_by: "my-custom-web" }), "");
  assert.equal(platformForModel("yb-hunyuan", { provider: "my-custom" }), "");
  assert.equal(platformForModel("deepseek-alias", { owned_by: "yuanbao-web" }), "yuanbao");
  assert.equal(platformForModel("no-prefix-alias", { provider: "yuanbao" }), "yuanbao");
  assert.equal(platformForModel("webai2api/ds"), "yuanbao");
  assert.equal(platformForModel("deepseek-chat"), "deepseek");
});

test("loader never pins an explicitly custom model using its old built-in prefix", async () => {
  const pins = [];
  const hooks = hooksWith(async (_url, init) => {
    pins.push(new Headers(init.headers).get("x-account-id"));
    return json({ choices: [] });
  });
  const loaded = await hooks.auth.loader(async () => signedIn(), { models: {
    ds: { owned_by: "my-custom-web" },
    "yb-hunyuan": { provider: "my-custom" },
    hy4: { options: { owned_by: "my-custom-web" } },
  } });
  for (const model of ["ds", "webai2api/ds", "yb-hunyuan", "hy4"]) await request(loaded, model);
  assert.deepEqual(pins, [null, null, null, null]);
});

test("compiled catalog options retain ownership for account binding and leave request ids intact", async () => {
  const seen = [];
  const hooks = hooksWith(async (url, init) => {
    if (new URL(String(url)).pathname === "/v1/models") return json({ data: [
      { id: "my-yuanbao-alias", owned_by: "yuanbao-web" },
      { id: "deepseek-reasoner", provider: "yuanbao" },
      { id: "ds", owned_by: "my-custom-web" },
      { id: "yb-hunyuan", provider: "my-custom" },
    ] });
    assert.equal(new URL(String(url)).pathname, "/v1/chat/completions");
    seen.push({ model: JSON.parse(init.body).model, pin: new Headers(init.headers).get("x-account-id") });
    return json({ choices: [] });
  });
  const models = await discover(hooks);
  // Magpie compiles known model fields; arbitrary top-level catalog fields do not survive.
  const compiled = Object.fromEntries(Object.entries(models).map(([id, model]) => [id, {
    id, providerID: "webai2api", api: model.api, options: structuredClone(model.options || {}),
  }]));
  const loaded = await hooks.auth.loader(async () => signedIn(), { models: compiled });
  for (const model of ["my-yuanbao-alias", "webai2api/deepseek-reasoner", "ds", "webai2api/yb-hunyuan"]) {
    await request(loaded, model);
  }
  assert.deepEqual(seen, [
    { model: "my-yuanbao-alias", pin: "acc-catalog-yuanbao" },
    { model: "webai2api/deepseek-reasoner", pin: "acc-catalog-yuanbao" },
    { model: "ds", pin: null },
    { model: "webai2api/yb-hunyuan", pin: null },
  ]);
});

test("a refreshed owner overrides stale compiled ownership while preserving unrelated model options", async () => {
  const pins = [];
  const hooks = hooksWith(async (url, init) => {
    if (new URL(String(url)).pathname === "/v1/models") {
      return json({ data: [{ id: "ds", provider: "deepseek" }] });
    }
    pins.push(new Headers(init.headers).get("x-account-id"));
    return json({ choices: [] });
  });
  const models = await discover(hooks, { ds: { options: {
    provider: "yuanbao", owned_by: "yuanbao-web", webai2apiPlatform: "yuanbao", fixtureOption: "keep",
  } } });
  assert.equal(models.ds.options.fixtureOption, "keep");
  const loaded = await hooks.auth.loader(async () => signedIn(), { models: {
    ds: { api: models.ds.api, options: structuredClone(models.ds.options) },
  } });
  await request(loaded, "ds");
  assert.deepEqual(pins, [null]);
});

test("authoritative empty loader catalog does not infer removed models from static prefixes", async () => {
  const pins = [];
  const hooks = hooksWith(async (_url, init) => {
    pins.push(new Headers(init.headers).get("x-account-id"));
    return json({ choices: [] });
  });
  const loaded = await hooks.auth.loader(async () => signedIn(), { models: {} });
  await request(loaded, "ds");
  await request(loaded, "yb-hunyuan");
  assert.deepEqual(pins, [null, null]);
});

test("compiled models can be resolved by api id rather than only the host's model key", async () => {
  const pins = [];
  const hooks = hooksWith(async (_url, init) => {
    pins.push(new Headers(init.headers).get("x-account-id"));
    return json({ choices: [] });
  });
  const loaded = await hooks.auth.loader(async () => signedIn(), { models: {
    customChoice: { api: { id: "ds" }, options: { provider: "my-custom" } },
    yuanbaoChoice: { api: { id: "no-prefix-wire-model" }, options: { owned_by: "yuanbao-web" } },
  } });
  await request(loaded, "ds");
  await request(loaded, "no-prefix-wire-model");
  assert.deepEqual(pins, [null, "acc-catalog-yuanbao"]);
});

test("case-only request changes preserve the registered account and target website in errors", async () => {
  const seen = [];
  const hooks = hooksWith(async (_url, init) => {
    seen.push([JSON.parse(init.body).model, init.headers.get("x-account-id")]);
    return new Response(null, { status: 401, headers: { "x-webai-reason": "account_unavailable" } });
  });
  const bound = async () => ({ metadata: { platform: "kimi", account: "acc-kimi" } });
  const loaded = await hooks.auth.loader(bound, { models: {
    "kimi-k3": { options: { webai2apiPlatform: "kimi" } },
    choice: { api: { id: "wire-model" }, provider: "kimi" },
  } });
  const requests = ["KIMI-K3", "webai2api/KIMI-K3", "webai2api/WIRE-MODEL"];
  for (const model of requests) {
    const response = await request(loaded, model);
    assert.match((await response.json()).error.message, /Kimi/);
  }
  assert.deepEqual(seen, requests.map(model => [model, "acc-kimi"]));
});

test("matching only by case does not enable legacy model retries", async () => {
  const paths = [];
  const hooks = hooksWith(async (url) => {
    paths.push(new URL(url).pathname);
    return new Response(null, { status: 429 });
  });
  const loaded = await hooks.auth.loader(async () => signedIn(), { models: { "kimi-k3": { provider: "kimi" } } });
  assert.equal((await request(loaded, "webai2api/KIMI-K3")).status, 429);
  assert.deepEqual(paths, ["/v1/chat/completions"]);
});

test("a case-insensitive full ID wins over the short ID and ambiguous matches never pin", async () => {
  const pins = [];
  const hooks = hooksWith(async (_url, init) => {
    pins.push(init.headers.get("x-account-id"));
    return json({ choices: [] });
  });
  const loaded = await hooks.auth.loader(async () => signedIn(), { models: {
    "webai2api/GLM-5.4": { provider: "yuanbao" }, "glm-5.4": { provider: "chatglm" },
    "webai2api/HY4": { provider: "custom" }, hy4: { provider: "yuanbao" },
    "webai2api/Ds": { provider: "yuanbao" }, "webai2api/DS": { provider: "kimi" }, ds: {},
    first: { api: { id: "WIRE" }, provider: "yuanbao" }, second: { api: { id: "Wire" }, provider: "custom" },
  } });
  for (const model of ["webai2api/glm-5.4", "webai2api/hy4", "webai2api/ds", "wire", "other/hy4", "hy4"]) {
    await request(loaded, model);
  }
  assert.deepEqual(pins, ["acc-catalog-yuanbao", null, null, null, null, "acc-catalog-yuanbao"]);
});

test("ownership stays loader-local and legacy loaders retain unowned prefix binding", async () => {
  const pins = [];
  const hooks = hooksWith(async (_url, init) => {
    pins.push(new Headers(init.headers).get("x-account-id"));
    return json({ choices: [] });
  });
  const custom = await hooks.auth.loader(async () => signedIn(), { models: { ds: { owned_by: "my-custom-web" } } });
  const builtin = await hooks.auth.loader(async () => signedIn(), { models: { ds: { owned_by: "yuanbao-web" } } });
  const legacy = await hooks.auth.loader(async () => signedIn());
  const unowned = await hooks.auth.loader(async () => signedIn(), { models: { ds: { api: { id: "ds" }, options: {} } } });
  for (const loaded of [custom, builtin, legacy, unowned, custom]) await request(loaded, "ds");
  assert.deepEqual(pins, [null, "acc-catalog-yuanbao", "acc-catalog-yuanbao", "acc-catalog-yuanbao", null]);
});
