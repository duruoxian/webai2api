import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { ensureSidecar, resolveCmd, SIDECAR_RELEASE } from "../src/sidecar.mjs";

const dir = () => mkdtempSync(path.join(tmpdir(), "webai2api-side-"));

// 同时满足 /health 与带 token 的 /internal/accounts 才算可复用。
function usableFetch({ token = "t", healthy = true, accountsOk = true } = {}) {
  return async (url, init) => {
    const u = String(url);
    if (u.endsWith("/health")) {
      return healthy
        ? new Response(JSON.stringify({ status: "ok", version: "0.1.53" }), { status: 200 })
        : new Response("", { status: 503 });
    }
    if (u.includes("/internal/accounts")) {
      const h = new Headers(init?.headers);
      if (accountsOk && h.get("authorization") === `Bearer ${token}`) {
        return new Response(JSON.stringify({ ok: true, accounts: [] }), { status: 200 });
      }
      return new Response(JSON.stringify({ ok: false }), { status: 401 });
    }
    return new Response("", { status: 404 });
  };
}

test("鉴权探针通过时复用，不 spawn", async () => {
  let spawned = 0;
  const r = await ensureSidecar({
    directory: dir(),
    options: { port: 18401, token: "t" },
    fetchImpl: usableFetch(),
    spawnImpl: () => {
      spawned += 1;
      return { pid: 1 };
    },
  });
  assert.equal(r.baseUrl, "http://127.0.0.1:18401");
  assert.equal(r.token, "t");
  assert.equal(spawned, 0);
});

test("health 通过但 token 不匹配时不复用，也不启动", async () => {
  let spawned = 0;
  await assert.rejects(
    ensureSidecar({
      directory: dir(),
      options: { port: 18402, token: "local-token", bin: "webai2api.exe" },
      fetchImpl: usableFetch({ token: "other-instance-token", accountsOk: false }),
      spawnImpl: () => {
        spawned += 1;
        return { pid: 1 };
      },
      healthTimeoutMs: 600,
      pollIntervalMs: 50,
    }),
    /token 不匹配|启动超时/
  );
  assert.equal(spawned, 1, "会尝试启动自己的实例（占用端口时最终超时）");
});

test("不健康时启动 sidecar，并等待鉴权通过", async () => {
  let spawned = 0;
  let healthy = false;
  const r = await ensureSidecar({
    directory: dir(),
    options: { port: 18403, token: "t", bin: "webai2api.exe" },
    fetchImpl: (url, init) => usableFetch({ healthy, token: "t" })(url, init),
    spawnImpl: (cmd, env) => {
      spawned += 1;
      assert.ok(cmd.includes("--headless"));
      assert.equal(env.WAPI_INTERNAL_TOKEN, "t");
      healthy = true;
      return { pid: 2 };
    },
  });
  assert.equal(spawned, 1);
  assert.equal(r.baseUrl, "http://127.0.0.1:18403");
});

test("token 落盘且跨调用复用", async () => {
  const d = dir();
  const first = await ensureSidecar({
    directory: d,
    options: { port: 18404, token: "fixed-token" },
    fetchImpl: usableFetch({ token: "fixed-token" }),
    spawnImpl: () => ({ pid: 3 }),
  });
  const saved = readFileSync(path.join(d, "webai2api", "internal-token"), "utf8").trim();
  assert.equal(saved, "fixed-token");
  assert.equal(first.token, "fixed-token");

  const second = await ensureSidecar({
    directory: d,
    options: { port: 18404 },
    fetchImpl: usableFetch({ token: saved }),
    spawnImpl: () => ({ pid: 4 }),
  });
  assert.equal(second.token, first.token);
});

test("并发调用共用一个启动流程", async () => {
  let spawned = 0;
  const fetcher = usableFetch({ healthy: false });
  const args = () => ({
    directory: dir(),
    options: { port: 18405, token: "t", bin: "webai2api.exe" },
    fetchImpl: fetcher,
    spawnImpl: () => {
      spawned += 1;
      return { pid: 5 };
    },
    healthTimeoutMs: 400,
    pollIntervalMs: 50,
  });
  await Promise.allSettled([ensureSidecar(args()), ensureSidecar(args())]);
  assert.equal(spawned, 1, "同一端口只应 spawn 一次");
});

test("WEBAI2API_BIN 决定启动命令", async () => {
  const old = process.env.WEBAI2API_BIN;
  process.env.WEBAI2API_BIN = "C:/tools/webai2api.exe";
  let cmd = [];
  try {
    let healthy = false;
    await ensureSidecar({
      directory: dir(),
      options: { port: 18406, token: "t" },
      fetchImpl: (url, init) => usableFetch({ healthy, token: "t" })(url, init),
      spawnImpl: (c) => {
        cmd = c;
        healthy = true;
        return { pid: 6 };
      },
    });
  } finally {
    if (old === undefined) delete process.env.WEBAI2API_BIN;
    else process.env.WEBAI2API_BIN = old;
  }
  assert.equal(cmd[0], "C:/tools/webai2api.exe");
  assert.ok(cmd.includes("--headless"));
});

test("内置 bin 缺失且禁止下载时给出明确错误", async () => {
  const oldBin = process.env.WEBAI2API_BIN;
  const oldPy = process.env.WEBAI2API_PYTHON;
  delete process.env.WEBAI2API_BIN;
  delete process.env.WEBAI2API_PYTHON;
  try {
    await assert.rejects(
      resolveCmd({
        options: { download: false },
        port: 18407,
        dataDir: dir(),
        fetchImpl: usableFetch({ healthy: false }),
        log: () => {},
        bundled: "C:/definitely/missing/webai2api.exe",
      }),
      /找不到 sidecar/
    );
  } finally {
    if (oldBin !== undefined) process.env.WEBAI2API_BIN = oldBin;
    if (oldPy !== undefined) process.env.WEBAI2API_PYTHON = oldPy;
  }
});

test("内置 bin 优先于下载", async () => {
  const oldBin = process.env.WEBAI2API_BIN;
  const oldPy = process.env.WEBAI2API_PYTHON;
  delete process.env.WEBAI2API_BIN;
  delete process.env.WEBAI2API_PYTHON;
  try {
    const cmd = await resolveCmd({
      options: {},
      port: 18408,
      dataDir: dir(),
      fetchImpl: () => {
        throw new Error("不应联网下载");
      },
      log: () => {},
      bundled: process.execPath, // 任意存在的文件即可
    });
    assert.equal(cmd[0], process.execPath);
    assert.ok(cmd.includes("--headless"));
  } finally {
    if (oldBin !== undefined) process.env.WEBAI2API_BIN = oldBin;
    if (oldPy !== undefined) process.env.WEBAI2API_PYTHON = oldPy;
  }
});

test("坏 zip 解压失败后会被删掉，下次重新下载", async () => {
  const d = dir();
  const cacheDir = path.join(d, "webai2api", "sidecar", SIDECAR_RELEASE);
  mkdirSync(cacheDir, { recursive: true });
  const zipPath = path.join(cacheDir, "sidecar.zip");
  writeFileSync(zipPath, "not a zip");

  await assert.rejects(
    resolveCmd({
      options: {},
      port: 18409,
      dataDir: path.join(d, "webai2api"),
      fetchImpl: async () => {
        throw new Error("不应联网");
      },
      log: () => {},
      bundled: "C:/definitely/missing/webai2api.exe",
    }),
    /解压失败/
  );
  assert.equal(existsSync(zipPath), false);
});
