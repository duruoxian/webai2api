#!/usr/bin/env node
/** Offline Magpie host contract check: in-memory responses, no sidecar or network. */
import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as mod from "../index.mjs";

const pluginDir = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
let failures = 0;
async function ok(label, fn) {
  try {
    await fn();
    console.log(`  ✓ ${label}`);
  } catch (error) {
    failures += 1;
    console.error(`  ✗ ${label}\n    ${error?.stack ?? error}`);
  }
}

console.log("check-plugin: offline Magpie host contract (mock sidecar)");

await ok("package.json entry points (root and nested source checkout)", () => {
  for (const dir of [pluginDir, path.dirname(pluginDir)]) {
    const file = path.join(dir, "package.json");
    if (dir !== pluginDir && !existsSync(file)) continue;
    const pkg = JSON.parse(readFileSync(file, "utf8"));
    assert.equal(pkg.type, "module");
    assert.equal(pkg.magpie.name, "webai2api");
    for (const entry of [pkg.main, pkg.exports["."], pkg.exports["./server"]]) {
      assert.equal(path.resolve(dir, entry), path.join(pluginDir, "index.mjs"));
    }
  }
});

await ok("module exports exactly one plugin function + _internal", () => {
  const fnNames = Object.keys(mod).filter(
    (k) => typeof mod[k] === "function" && k !== "_internal"
  );
  assert.deepEqual(fnNames, ["WebAI2API"]);
  assert.ok(mod._internal && typeof mod._internal === "object");
  assert.equal(typeof mod._internal.makeHooks, "function");
});

await ok("combined provider config and model hook use the mock sidecar", async () => {
  const directory = mkdtempSync(path.join(tmpdir(), "webai2api-check-"));
  const id = "deepseek-v4.1-flash";
  const limit = { context: 4096, output: 512 };
  let calls = 0;
  try {
    const hooks = await mod.WebAI2API({ directory }, {
      baseUrl: "http://sidecar.invalid", token: "check-only-token",
      fetchImpl: async (url, init) => {
        calls += 1;
        assert.equal(url, "http://sidecar.invalid/v1/models");
        assert.equal(init.method, "GET");
        assert.equal(new Headers(init.headers).get("authorization"), "Bearer check-only-token");
        return new Response(JSON.stringify({ data: [{ id, limit }, { id: "unrelated-model" }] }));
      },
    });
    assert.equal(hooks.auth.provider, "webai2api");
    assert.equal(hooks.provider.id, "webai2api");
    const cfg = {};
    await hooks.config(cfg);
    assert.deepEqual(Object.keys(cfg.provider), ["webai2api"]);
    assert.equal(cfg.provider.webai2api.npm, "@ai-sdk/openai-compatible");
    for (const model of [id, "GLM-5.3", "kimi-k3", "qwen3.7-plus", "ct-hy3"]) {
      assert.ok(cfg.provider.webai2api.models[model], `missing combined model: ${model}`);
    }
    const models = await hooks.provider.models({ models: {} });
    assert.equal(calls, 1, "model discovery must call the injected mock");
    assert.deepEqual(Object.keys(models), [id]);
    assert.deepEqual(models[id].limit, limit);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

if (failures) {
  console.error(`\n${failures} check(s) failed`);
  process.exitCode = 1;
} else {
  console.log("\ncheck-plugin: all checks passed");
}
