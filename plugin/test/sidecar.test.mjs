import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { ensureSidecar } from "../src/sidecar.mjs";

const dir = () => mkdtempSync(path.join(tmpdir(), "webai2api-side-"));

const healthOk = () =>
  new Response(JSON.stringify({ status: "ok", version: "0.1.53" }), { status: 200 });

test("健康检查通过时复用，不 spawn", async () => {
  let spawned = 0;
  const r = await ensureSidecar({
    directory: dir(),
    options: { port: 18321, token: "t" },
    fetchImpl: async () => healthOk(),
    spawnImpl: () => {
      spawned += 1;
      return { pid: 1 };
    },
  });
  assert.equal(r.baseUrl, "http://127.0.0.1:18321");
  assert.equal(r.token, "t");
  assert.equal(spawned, 0);
});

test("不健康时启动 sidecar，并等待健康", async () => {
  let spawned = 0;
  let healthy = false;
  const r = await ensureSidecar({
    directory: dir(),
    options: { port: 18322, token: "t" },
    fetchImpl: async () =>
      healthy ? healthOk() : new Response("", { status: 503 }),
    spawnImpl: (cmd, env) => {
      spawned += 1;
      assert.ok(cmd.includes("--headless"));
      assert.equal(env.WAPI_INTERNAL_TOKEN, "t");
      healthy = true;
      return { pid: 2 };
    },
  });
  assert.equal(spawned, 1);
  assert.equal(r.baseUrl, "http://127.0.0.1:18322");
});

test("token 落盘且跨调用复用", async () => {  const d = dir();
  const first = await ensureSidecar({
    directory: d,
    options: { port: 18323 },
    fetchImpl: async () => healthOk(),
    spawnImpl: () => ({ pid: 3 }),
  });
  const saved = readFileSync(
    path.join(d, "webai2api", "internal-token"),
    "utf8"
  ).trim();
  assert.equal(saved, first.token);

  const second = await ensureSidecar({
    directory: d,
    options: { port: 18323 },
    fetchImpl: async () => healthOk(),
    spawnImpl: () => ({ pid: 4 }),
  });
  assert.equal(second.token, first.token);
});

test("WEBAI2API_BIN 决定启动命令", async () => {
  const old = process.env.WEBAI2API_BIN;
  process.env.WEBAI2API_BIN = "C:/tools/webai2api.exe";
  let cmd = [];
  try {
    let healthy = false;
    await ensureSidecar({
      directory: dir(),
      options: { port: 18324, token: "t" },
      fetchImpl: async () =>
        healthy ? healthOk() : new Response("", { status: 503 }),
      spawnImpl: (c) => {
        cmd = c;
        healthy = true;
        return { pid: 5 };
      },
    });
  } finally {
    if (old === undefined) delete process.env.WEBAI2API_BIN;
    else process.env.WEBAI2API_BIN = old;
  }
  assert.equal(cmd[0], "C:/tools/webai2api.exe");
  assert.ok(cmd.includes("--headless"));
});
