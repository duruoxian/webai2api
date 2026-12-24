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
const valueOf = (flag) => {
  const index = process.argv.indexOf(flag);
  if (index < 0) return undefined;
  assert.ok(process.argv[index + 1] && !process.argv[index + 1].startsWith("--"), `${flag} requires a value`);
  return path.resolve(process.argv[index + 1]);
};
const requireAssets = process.argv.includes("--require-assets");
const manifestPath = valueOf("--manifest") || path.join(pluginDir, "release-manifest.json");
const archivePath = valueOf("--sidecar-archive");

// Copied host-only checker fixtures intentionally have no sidecar source tree.
// Actual source and packed plugin artifacts always take this mandatory check.
if (existsSync(path.join(pluginDir, "src", "sidecar.mjs")) || requireAssets || archivePath) {
  await ok("packaged release manifest, independent versions and protocol", async () => {
    const { validateReleaseManifest } = await import("../src/sidecar.mjs");
    const manifest = JSON.parse(readFileSync(manifestPath, "utf8"));
    validateReleaseManifest(manifest, { requireAssets: requireAssets || !!archivePath });
    const nested = JSON.parse(readFileSync(path.join(pluginDir, "package.json"), "utf8"));
    assert.equal(nested.version, manifest.plugin_version);
    assert.ok(nested.files.includes("release-manifest.json"));
    const rootPath = path.join(path.dirname(pluginDir), "package.json");
    if (existsSync(rootPath)) {
      const root = JSON.parse(readFileSync(rootPath, "utf8"));
      assert.equal(root.version, manifest.plugin_version);
      assert.ok(root.files.includes("plugin/release-manifest.json"));
    }
    if (requireAssets) assert.ok(manifest.assets.some((asset) => asset.platform_id === "win64"), "Magpie Windows release needs a real win64 pin");
  });
}

if (archivePath) {
  await ok("local sidecar archive: fresh install and verified cache, never execute", async () => {
    assert.ok(!process.env.WEBAI2API_BIN && !process.env.WEBAI2API_PYTHON, "unset explicit sidecar overrides for archive verification");
    const { resolveCmd } = await import("../src/sidecar.mjs");
    const manifest = JSON.parse(readFileSync(manifestPath, "utf8"));
    const asset = manifest.assets.find((candidate) => candidate.archive_name === path.basename(archivePath));
    assert.ok(asset, "archive is not pinned in the packaged manifest");
    const directory = mkdtempSync(path.join(tmpdir(), "webai2api-install-check-"));
    let downloads = 0;
    try {
      const bytes = readFileSync(archivePath);
      const args = { options: {}, port: 18409, dataDir: directory, releaseManifest: manifest,
        bundled: path.join(directory, "missing", "webai2api.exe"),
        fetchImpl: async (url) => { assert.equal(url, asset.url); downloads++; return new Response(bytes); } };
      const first = await resolveCmd(args);
      assert.ok(existsSync(first[0]));
      const cached = await resolveCmd({ ...args, fetchImpl: async () => { throw new Error("cache must not fetch"); } });
      assert.deepEqual(cached, first);
      assert.equal(downloads, 1);
    } finally { rmSync(directory, { recursive: true, force: true }); }
  });
}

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
        return new Response(JSON.stringify({ data: [
          { id, limit }, { id: "GLM-5.3", provider: "chatglm" }, { id: "unrelated-model" },
        ] }));
      },
    });
    assert.equal(hooks.auth.provider, "webai2api");
    assert.equal(hooks.provider.id, "webai2api");
    const cfg = {};
    await hooks.config(cfg);
    assert.deepEqual(Object.keys(cfg.provider), ["webai2api"]);
    assert.equal(cfg.provider.webai2api.npm, "@ai-sdk/openai-compatible");
    for (const model of [id, "GLM-5.4", "GLM-5.3-Flash", "kimi-k3", "qwen3.7-plus", "hunyuan-4-flash", "hunyuan-4", "yuanbao-deepseek"]) {
      assert.ok(cfg.provider.webai2api.models[model], `missing combined model: ${model}`);
    }
    const idKey = (v) => String(v || "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");
    for (const [mid, m] of Object.entries(cfg.provider.webai2api.models)) {
      assert.ok(idKey(m.name).includes(idKey(mid)), `model ${mid} name=${m.name} would show grey id suffix`);
    }
    assert.equal(cfg.provider.webai2api.models["hunyuan-4-flash"].api.id, "hy4-flash");
    assert.equal(cfg.provider.webai2api.models["hunyuan-4"].api.id, "hy4");
    assert.equal(cfg.provider.webai2api.models["yuanbao-deepseek"].api.id, "ds");
    const glmIds = ["GLM-5.4", "GLM-5.3-Flash"];
    assert.deepEqual(Object.keys(cfg.provider.webai2api.models).filter((model) => /^glm/i.test(model)), glmIds);
    for (const model of glmIds) assert.equal(cfg.provider.webai2api.models[model].name, model);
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
