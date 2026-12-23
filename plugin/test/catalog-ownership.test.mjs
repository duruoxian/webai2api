import assert from "node:assert/strict";
import test, { after, beforeEach } from "node:test";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { WebAI2API } from "../index.mjs";
import { combinedModels, platformForModel } from "../src/providers.mjs";

const directories = [];
const fellBack = Symbol.for("magpie.fellBack");
const json = (body, init) => new Response(JSON.stringify(body), init);
const signedIn = () => ({
  type: "oauth",
  access: "acc-catalog-cantrust",
  metadata: { account: "acc-catalog-cantrust", platform: "cantrust" },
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

for (const [label, original] of [
  ["without an old catalog", {}],
  ["with an old catalog", { "ct-hy3": { name: "stale model" } }],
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
    const original = { "ct-hy3": { name: "keep existing model" } };
    assert.equal(await discover(hooks, original), original);
    const cold = await discover(hooks);
    assert.deepEqual(Object.keys(cold), Object.keys(combinedModels()));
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
    const original = { "ct-hy3": { name: "keep existing model" } };
    assert.equal(await discover(hooks, original), original);
    const cold = await discover(hooks);
    assert.equal(cold[fellBack], true);
    assert.deepEqual(Object.keys(cold), Object.keys(combinedModels()));
  });
}

test("explicit catalog ownership wins over static ids and prefixes", async () => {
  const hooks = hooksWith(async () => json({ data: [
    { id: "ct-hy3", owned_by: "my-custom-web" },
    { id: "ct-deepseek-v4.1-flash", provider: "my-custom" },
    { id: "ct-custom-alias", owned_by: "my-custom-web" },
    { id: "deepseek-v4.1-flash", provider: "my-custom" },
    { id: "deepseek-reasoner", owned_by: "cantrust-web" },
    { id: "my-cantrust-alias", provider: "cantrust" },
    { id: "unowned-custom-alias" },
    { id: "qwen3.7-plus", owned_by: "qwen-web" },
  ] }));
  const models = await discover(hooks);
  assert.deepEqual(Object.keys(models), ["deepseek-reasoner", "my-cantrust-alias", "qwen3.7-plus"]);
  assert.equal(models[fellBack], undefined);
});

test("a valid custom-only catalog is an empty built-in catalog, not a refresh failure", async () => {
  const hooks = hooksWith(async () => json({ data: [
    { id: "ct-custom-alias", owned_by: "my-custom-web" },
    { id: "ct-hy3", owned_by: "my-custom-web" },
    { id: "ct-mimo-v2.6-flash", provider: "my-custom" },
  ] }));
  const models = await discover(hooks, { "ct-hy3": { name: "stale built-in model" } });
  assert.deepEqual(models, {});
  assert.equal(models[fellBack], undefined);
});

test("catalog records without ownership keep legacy prefix compatibility", async () => {
  const ids = ["ct-hy3", "ct-deepseek-v4.1-flash", "ct-mimo-v2.6-flash", "ct-custom-alias", "GLM-5.5", "deepseek-chat"];
  const hooks = hooksWith(async () => json({ data: ids.map((id) => ({ id })) }));
  assert.deepEqual(Object.keys(await discover(hooks)), ids);
});

test("platform lookup uses explicit metadata and only infers unowned models", () => {
  assert.equal(platformForModel("ct-hy3", { owned_by: "my-custom-web" }), "");
  assert.equal(platformForModel("ct-custom-alias", { provider: "my-custom" }), "");
  assert.equal(platformForModel("deepseek-alias", { owned_by: "cantrust-web" }), "cantrust");
  assert.equal(platformForModel("no-prefix-alias", { provider: "cantrust" }), "cantrust");
  assert.equal(platformForModel("webai2api/ct-hy3"), "cantrust");
  assert.equal(platformForModel("deepseek-chat"), "deepseek");
});

test("loader never pins an explicitly custom model using its old built-in prefix", async () => {
  const pins = [];
  const hooks = hooksWith(async (_url, init) => {
    pins.push(new Headers(init.headers).get("x-account-id"));
    return json({ choices: [] });
  });
  const loaded = await hooks.auth.loader(async () => signedIn(), { models: {
    "ct-hy3": { owned_by: "my-custom-web" },
    "ct-custom-alias": { provider: "my-custom" },
    "ct-deepseek-v4.1-flash": { options: { owned_by: "my-custom-web" } },
  } });
  for (const model of ["ct-hy3", "webai2api/ct-hy3", "ct-custom-alias", "ct-deepseek-v4.1-flash"]) await request(loaded, model);
  assert.deepEqual(pins, [null, null, null, null]);
});

test("compiled catalog options retain ownership for account binding and leave request ids intact", async () => {
  const seen = [];
  const hooks = hooksWith(async (url, init) => {
    if (new URL(String(url)).pathname === "/v1/models") return json({ data: [
      { id: "my-cantrust-alias", owned_by: "cantrust-web" },
      { id: "deepseek-reasoner", provider: "cantrust" },
      { id: "ct-hy3", owned_by: "my-custom-web" },
      { id: "ct-custom-alias", provider: "my-custom" },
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
  for (const model of ["my-cantrust-alias", "webai2api/deepseek-reasoner", "ct-hy3", "webai2api/ct-custom-alias"]) {
    await request(loaded, model);
  }
  assert.deepEqual(seen, [
    { model: "my-cantrust-alias", pin: "acc-catalog-cantrust" },
    { model: "webai2api/deepseek-reasoner", pin: "acc-catalog-cantrust" },
    { model: "ct-hy3", pin: null },
    { model: "webai2api/ct-custom-alias", pin: null },
  ]);
});

test("a refreshed owner overrides stale compiled ownership while preserving unrelated model options", async () => {
  const pins = [];
  const hooks = hooksWith(async (url, init) => {
    if (new URL(String(url)).pathname === "/v1/models") {
      return json({ data: [{ id: "ct-hy3", provider: "deepseek" }] });
    }
    pins.push(new Headers(init.headers).get("x-account-id"));
    return json({ choices: [] });
  });
  const models = await discover(hooks, { "ct-hy3": { options: {
    provider: "cantrust", owned_by: "cantrust-web", webai2apiPlatform: "cantrust", fixtureOption: "keep",
  } } });
  assert.equal(models["ct-hy3"].options.fixtureOption, "keep");
  const loaded = await hooks.auth.loader(async () => signedIn(), { models: {
    "ct-hy3": { api: models["ct-hy3"].api, options: structuredClone(models["ct-hy3"].options) },
  } });
  await request(loaded, "ct-hy3");
  assert.deepEqual(pins, [null]);
});

test("authoritative empty loader catalog does not infer removed models from static prefixes", async () => {
  const pins = [];
  const hooks = hooksWith(async (_url, init) => {
    pins.push(new Headers(init.headers).get("x-account-id"));
    return json({ choices: [] });
  });
  const loaded = await hooks.auth.loader(async () => signedIn(), { models: {} });
  await request(loaded, "ct-hy3");
  await request(loaded, "ct-custom-alias");
  assert.deepEqual(pins, [null, null]);
});

test("compiled models can be resolved by api id rather than only the host's model key", async () => {
  const pins = [];
  const hooks = hooksWith(async (_url, init) => {
    pins.push(new Headers(init.headers).get("x-account-id"));
    return json({ choices: [] });
  });
  const loaded = await hooks.auth.loader(async () => signedIn(), { models: {
    customChoice: { api: { id: "ct-hy3" }, options: { provider: "my-custom" } },
    cantrustChoice: { api: { id: "no-prefix-wire-model" }, options: { owned_by: "cantrust-web" } },
  } });
  await request(loaded, "ct-hy3");
  await request(loaded, "no-prefix-wire-model");
  assert.deepEqual(pins, [null, "acc-catalog-cantrust"]);
});

test("ownership stays loader-local and legacy loaders retain unowned prefix binding", async () => {
  const pins = [];
  const hooks = hooksWith(async (_url, init) => {
    pins.push(new Headers(init.headers).get("x-account-id"));
    return json({ choices: [] });
  });
  const custom = await hooks.auth.loader(async () => signedIn(), { models: { "ct-hy3": { owned_by: "my-custom-web" } } });
  const builtin = await hooks.auth.loader(async () => signedIn(), { models: { "ct-hy3": { owned_by: "cantrust-web" } } });
  const legacy = await hooks.auth.loader(async () => signedIn());
  const unowned = await hooks.auth.loader(async () => signedIn(), { models: { "ct-hy3": { api: { id: "ct-hy3" }, options: {} } } });
  for (const loaded of [custom, builtin, legacy, unowned, custom]) await request(loaded, "ct-hy3");
  assert.deepEqual(pins, [null, "acc-catalog-cantrust", "acc-catalog-cantrust", "acc-catalog-cantrust", null]);
});
