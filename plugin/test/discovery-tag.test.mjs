import assert from "node:assert/strict";
import test from "node:test";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { WebAI2API } from "../index.mjs";

const json = (body, init) => new Response(JSON.stringify(body), init);

test("newly discovered models receive 新发现 tag and custom name without affecting built-ins", async () => {
  const directory = mkdtempSync(path.join(tmpdir(), "webai2api-discovery-tag-"));
  try {
    const hooks = WebAI2API({ directory, client: { app: { log() {} } } }, {
      baseUrl: "http://127.0.0.1:8865",
      token: "discovery-fixture-token",
      fetchImpl: async () => json({
        data: [
          {
            id: "GLM-5.4",
            owned_by: "chatglm-web",
            variants: ["low", "medium", "high"],
          },
          {
            id: "GLM-5.5",
            name: "GLM 5.5 Preview",
            owned_by: "chatglm-web",
            variants: ["low", "medium", "high"],
            discovery: { source: "discovered", status: "discovered" },
          },
          {
            id: "qwen4-max",
            name: "Qwen4 Max",
            owned_by: "qwen-web",
            discovery: { source: "discovered", status: "smoke_passed" },
          },
          {
            id: "kimi-k4",
            owned_by: "kimi-web",
            tag: "Beta",
            discovery: { source: "discovered", status: "discovered" },
          },
        ],
      }),
    });

    const models = await hooks.provider.models({ models: {} }, {
      auth: { type: "oauth", access: "acc-1", metadata: { account: "acc-1", platform: "chatglm" } },
    });

    assert.equal(models["GLM-5.4"].tag, undefined);
    assert.equal(models["GLM-5.5"].name, "GLM 5.5 Preview");
    assert.equal(models["GLM-5.5"].tag, "新发现");
    assert.equal(models["qwen4-max"].name, "Qwen4 Max");
    assert.equal(models["qwen4-max"].tag, undefined);
    assert.equal(models["kimi-k4"].tag, "Beta");
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test("sidecar Bun.spawn passes windowsHide: true to prevent console flashes", async () => {
  const { readFileSync } = await import("node:fs");
  const { fileURLToPath } = await import("node:url");
  const here = path.dirname(fileURLToPath(import.meta.url));
  const src = readFileSync(path.join(here, "..", "src", "sidecar.mjs"), "utf8");
  const block = src.match(/Bun\.spawn\(cmd,\s*\{[\s\S]*?\}\);/);
  assert.ok(block, "expected Bun.spawn call in sidecar.mjs");
  assert.match(block[0], /windowsHide:\s*true/);
});

test("provider.models forwards refresh=true as /v1/models?refresh=1 in a single request", async () => {
  const directory = mkdtempSync(path.join(tmpdir(), "webai2api-refresh-"));
  const paths = [];
  try {
    const hooks = WebAI2API({ directory, client: { app: { log() {} } } }, {
      baseUrl: "http://127.0.0.1:8866",
      token: "refresh-fixture-token",
      fetchImpl: async (url) => {
        const u = new URL(url);
        paths.push(`${u.pathname}${u.search}`);
        return json({ data: [{ id: "GLM-5.4", owned_by: "chatglm-web" }] });
      },
    });
    await hooks.provider.models({ models: {} }, {});
    await hooks.provider.models({ models: {} }, { refresh: true });
    assert.deepEqual(paths, ["/v1/models", "/v1/models?refresh=1"]);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});
