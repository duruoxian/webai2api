import assert from "node:assert/strict";
import test, { after, beforeEach } from "node:test";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import childProcess from "node:child_process";
import { syncBuiltinESMExports } from "node:module";
import { WebAI2API } from "../index.mjs";

const directories = [];
const actualBaseUrl = "http://127.0.0.1:51735";
const defaultApiUrl = "http://127.0.0.1:18321/v1";

beforeEach((t) => {
  t.mock.method(globalThis, "fetch", async () => {
    assert.fail("host URL tests must never access the network");
  });
  t.mock.method(childProcess, "spawn", () => {
    assert.fail("host URL tests must never start a sidecar process");
  });
  syncBuiltinESMExports();
  t.after(() => {
    t.mock.restoreAll();
    syncBuiltinESMExports();
  });
});
after(() => {
  for (const directory of directories) rmSync(directory, { recursive: true, force: true });
});

function hooksWithCatalog(catalog, { status = 200 } = {}) {
  const directory = mkdtempSync(path.join(tmpdir(), "webai2api-host-url-"));
  directories.push(directory);
  return WebAI2API({ directory, client: { app: { log() {} } } }, {
    baseUrl: actualBaseUrl,
    port: 51735,
    token: "host-url-fixture-token",
    fetchImpl: async (url) => {
      assert.equal(String(url), `${actualBaseUrl}/v1/models`);
      return new Response(JSON.stringify({ data: catalog }), { status });
    },
  });
}

test("host-compiled built-in APIs use the ensured sidecar URL instead of the static default port", async () => {
  const catalog = [];
  const hooks = hooksWithCatalog(catalog);
  const config = { provider: {} };
  await hooks.config(config);
  const declared = config.provider.webai2api;
  assert.equal(declared.api, defaultApiUrl);
  // Relevant fields of the host's compiled model API, not raw config.models entries.
  const compiled = {
    id: "webai2api",
    npm: declared.npm,
    models: Object.fromEntries(Object.entries(declared.models).map(([id, model]) => [id, {
      ...model,
      id,
      providerID: "webai2api",
      api: { id, npm: declared.npm, url: declared.api },
      options: {},
    }])),
  };
  assert.equal(Object.keys(compiled.models).length, 12);
  const before = structuredClone(compiled);
  catalog.push(...Object.keys(compiled.models).map((id) => ({ id })));

  const models = await hooks.provider.models(compiled);
  assert.equal(Object.keys(models).length, 12);
  for (const [id, model] of Object.entries(models)) {
    assert.equal(model.api.url, `${actualBaseUrl}/v1`, id);
    assert.equal(model.api.id, compiled.models[id].api.id, id);
    assert.equal(model.api.npm, compiled.models[id].api.npm, id);
  }
  assert.deepEqual(compiled, before, "refresh must not mutate the host's compiled catalog");
});

test("sidecar API URL is authoritative while id, npm and custom API extensions survive", async () => {
  const nativeApi = {
    id: "glm-upstream",
    npm: "custom-sdk",
    url: defaultApiUrl,
    fixtureExtension: { custom: true },
  };
  const customApi = { id: "custom-upstream", npm: "external-sdk", url: "https://custom.invalid/v1" };
  const provider = { npm: "@ai-sdk/openai-compatible", models: {
    "GLM-5.4": { api: nativeApi },
    "yb-hunyuan": { api: customApi, owned_by: "my-custom-web" },
  } };
  const before = structuredClone(provider);
  const hooks = hooksWithCatalog([
    { id: "GLM-5.4", owned_by: "chatglm-web" },
    { id: "GLM-5.5", provider: "chatglm" },
    { id: "yb-hunyuan", owned_by: "my-custom-web" },
  ]);

  const models = await hooks.provider.models(provider);
  assert.deepEqual(models["GLM-5.4"].api, { ...nativeApi, url: `${actualBaseUrl}/v1` });
  assert.deepEqual(models["GLM-5.5"].api, {
    id: "GLM-5.5", npm: "@ai-sdk/openai-compatible", url: `${actualBaseUrl}/v1`,
  });
  assert.equal(models["yb-hunyuan"], undefined, "external custom models must not be rewritten as built-ins");
  assert.deepEqual(provider, before);
  assert.equal(provider.models["yb-hunyuan"].api, customApi);
});

test("failed refresh keeps the original compiled API catalog untouched", async () => {
  const original = { ds: { api: { id: "ds", npm: "custom-sdk", url: defaultApiUrl } } };
  const hooks = hooksWithCatalog([], { status: 503 });
  const models = await hooks.provider.models({ models: original });
  assert.equal(models, original);
  assert.equal(models.ds.api.url, defaultApiUrl);
});
