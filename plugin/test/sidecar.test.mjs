import test, { after } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, readFileSync, readdirSync, writeFileSync, existsSync, rmSync } from "node:fs";
import { execFile, spawnSync } from "node:child_process";
import { tmpdir } from "node:os";
import path from "node:path";
import { ensureSidecar, resolveCmd, SIDECAR_RELEASE } from "../src/sidecar.mjs";

const directories = [];
const dir = () => {
  const directory = mkdtempSync(path.join(tmpdir(), "webai2api-side-"));
  directories.push(directory);
  return directory;
};
after(() => {
  for (const directory of directories) rmSync(directory, { recursive: true, force: true });
});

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

test("没有 token 时生成并保存，再用于鉴权探针", async () => {
  const d = dir();
  const result = await ensureSidecar({
    directory: d,
    options: { port: 18410 },
    fetchImpl: async (url, init) => {
      if (String(url).endsWith("/health")) {
        return new Response(JSON.stringify({ version: "0.1.53" }));
      }
      const saved = readFileSync(path.join(d, "webai2api", "internal-token"), "utf8").trim();
      assert.match(saved, /^[0-9a-f-]{36}$/);
      assert.equal(new Headers(init.headers).get("authorization"), `Bearer ${saved}`);
      return new Response(JSON.stringify({ ok: true }));
    },
    spawnImpl: () => { throw new Error("不应启动已有的可用 sidecar"); },
  });
  assert.equal(result.token, readFileSync(path.join(d, "webai2api", "internal-token"), "utf8").trim());
});

for (const malformedPath of ["/health", "/internal/accounts"]) {
  test(`${malformedPath} JSON 损坏时不复用已有 sidecar`, async () => {
    let spawned = 0;
    const result = await ensureSidecar({
      directory: dir(),
      options: { port: malformedPath === "/health" ? 18411 : 18412, token: "t", bin: "webai2api.exe" },
      fetchImpl: (url, init) => {
        if (!spawned && String(url).endsWith(malformedPath)) return new Response("not JSON");
        return usableFetch()(url, init);
      },
      spawnImpl: () => { spawned++; return { pid: 10 + spawned }; },
    });
    assert.equal(spawned, 1);
    assert.equal(result.token, "t");
  });
}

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

// 单文件、无压缩 ZIP：让系统 tar 真正校验 CRC，而不是模拟解压失败。
function fixtureZip(name, content, corruptCrc = false) {
  const filename = Buffer.from(name);
  const data = Buffer.from(content);
  let crc = 0xffffffff;
  for (const byte of data) {
    crc ^= byte;
    for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ ((crc & 1) ? 0xedb88320 : 0);
  }
  crc = ((crc ^ 0xffffffff) ^ (corruptCrc ? 1 : 0)) >>> 0;
  const local = Buffer.alloc(30);
  local.writeUInt32LE(0x04034b50, 0);
  local.writeUInt16LE(20, 4);
  local.writeUInt32LE(crc, 14);
  local.writeUInt32LE(data.length, 18);
  local.writeUInt32LE(data.length, 22);
  local.writeUInt16LE(filename.length, 26);
  const central = Buffer.alloc(46);
  central.writeUInt32LE(0x02014b50, 0);
  central.writeUInt16LE(20, 4);
  central.writeUInt16LE(20, 6);
  central.writeUInt32LE(crc, 16);
  central.writeUInt32LE(data.length, 20);
  central.writeUInt32LE(data.length, 24);
  central.writeUInt16LE(filename.length, 28);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(1, 8);
  end.writeUInt16LE(1, 10);
  end.writeUInt32LE(central.length + filename.length, 12);
  end.writeUInt32LE(local.length + filename.length + data.length, 16);
  return Buffer.concat([local, filename, data, central, filename, end]);
}

function clearResolverOverrides(t) {
  for (const key of ["WEBAI2API_BIN", "WEBAI2API_PYTHON"]) {
    const saved = process.env[key];
    delete process.env[key];
    t.after(() => {
      if (saved === undefined) delete process.env[key];
      else process.env[key] = saved;
    });
  }
}

const offlineResolver = (dataDir) => ({
  options: {},
  port: 18409,
  dataDir,
  fetchImpl: async () => { throw new Error("不应联网"); },
  log: () => {},
  bundled: "C:/definitely/missing/webai2api.exe",
});

test("CRC 损坏的 zip 留下 exe 后失败，不得污染就绪缓存", {
  skip: process.platform !== "win32" && "需要 Windows 系统 bsdtar 的 ZIP 支持",
}, async (t) => {
  clearResolverOverrides(t);
  const d = dir();
  const dataDir = path.join(d, "webai2api");
  const sidecarDir = path.join(dataDir, "sidecar");
  const cacheDir = path.join(sidecarDir, SIDECAR_RELEASE);
  mkdirSync(cacheDir, { recursive: true });
  const zipPath = path.join(cacheDir, "sidecar.zip");
  const exe = path.join(cacheDir, "webai2api.exe");
  writeFileSync(zipPath, fixtureZip("webai2api.exe", "corrupt fixture", true));

  // 确认这个坏包会先落盘 exe 再返回失败，覆盖真正的缓存投毒路径。
  const extracted = dir();
  const tar = path.join(process.env.SystemRoot || "C:\\Windows", "System32", "tar.exe");
  const probe = spawnSync(tar, ["-xf", zipPath, "-C", extracted], { encoding: "utf8", windowsHide: true });
  assert.ifError(probe.error);
  assert.notEqual(probe.status, 0);
  assert.match(probe.stderr, /CRC/i);
  assert.equal(readFileSync(path.join(extracted, "webai2api.exe"), "utf8"), "corrupt fixture");

  await assert.rejects(resolveCmd(offlineResolver(dataDir)), /解压失败/);
  assert.equal(existsSync(exe), false, "失败解压留下的 exe 不能成为就绪缓存");
  assert.equal(existsSync(zipPath), false);
  assert.deepEqual(readdirSync(cacheDir), [], "坏包和部分解压内容必须清理");
  assert.deepEqual(readdirSync(sidecarDir), [SIDECAR_RELEASE], "不得遗留临时解压目录");

  // 用本地新包重试，不能直接复用上次失败留下的 exe。
  writeFileSync(zipPath, fixtureZip("webai2api.exe", "valid fixture"));
  assert.equal((await resolveCmd(offlineResolver(dataDir)))[0], exe);
  assert.equal(readFileSync(exe, "utf8"), "valid fixture");
  assert.equal(existsSync(zipPath), false);
  assert.deepEqual(readdirSync(cacheDir), ["webai2api.exe"]);
  assert.deepEqual(readdirSync(sidecarDir), [SIDECAR_RELEASE]);
});

test("已有有效缓存 exe 时直接复用，不解压或下载", async (t) => {
  clearResolverOverrides(t);
  const dataDir = dir();
  const cacheDir = path.join(dataDir, "sidecar", SIDECAR_RELEASE);
  mkdirSync(cacheDir, { recursive: true });
  const exe = path.join(cacheDir, "webai2api.exe");
  writeFileSync(exe, "previously validated fixture");
  const args = offlineResolver(dataDir);
  args.log = () => { throw new Error("不应下载或重新发布缓存"); };
  assert.deepEqual(await resolveCmd(args), [exe, "--headless", "--port", "18409"]);
  assert.equal(readFileSync(exe, "utf8"), "previously validated fixture");
});

async function waitForFakeChildExit(pid) {
  const deadline = Date.now() + 3000;
  while (Date.now() < deadline) {
    try {
      process.kill(pid, 0);
    } catch (err) {
      if (err.code === "ESRCH") return;
      throw err;
    }
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
  assert.fail(`inert Node fixture ${pid} 未退出`);
}

test("Node fallback 的 stderr 管道不阻止宿主自然退出，且回收自有子进程", async () => {
  const d = dir();
  const readyPath = path.join(d, "fake-child.pid");
  const fakeSource = `
    import { writeFileSync } from "node:fs";
    process.stderr.write("inert fixture stderr\\n");
    writeFileSync(process.argv[1], String(process.pid));
    setInterval(() => {}, 1000);
  `;
  const hostSource = `
    import { existsSync } from "node:fs";
    import { ensureSidecar } from ${JSON.stringify(new URL("../src/sidecar.mjs", import.meta.url).href)};
    const [directory, readyPath] = process.argv.slice(1);
    await ensureSidecar({
      directory,
      options: {
        port: 18413,
        token: "fixture-token",
        command: [process.execPath, "--input-type=module", "-e", ${JSON.stringify(fakeSource)}, "--", readyPath],
      },
      fetchImpl: async (url) => new Response(JSON.stringify(
        String(url).endsWith("/health") ? { version: "fixture" } : { ok: true }
      ), { status: existsSync(readyPath) ? 200 : 503 }),
      healthTimeoutMs: 3000,
      pollIntervalMs: 20,
    });
    process.stdout.write("host finished\\n");
  `;
  try {
    const result = await new Promise((resolve) => {
      execFile(process.execPath, ["--input-type=module", "-e", hostSource, "--", d, readyPath], {
        timeout: 5000,
        windowsHide: true,
      }, (error, stdout, stderr) => resolve({ error, stdout, stderr }));
    });
    assert.match(result.stdout, /host finished/, result.stderr);
    assert.equal(result.error, null, "ensureSidecar 完成后，Node 宿主应自然退出而不是超时");
    await waitForFakeChildExit(Number(readFileSync(readyPath, "utf8")));
  } finally {
    // 失败版本的宿主会被 watchdog 杀掉；无论断言结果如何都回收并等候假子进程退出。
    const pidPath = existsSync(readyPath) ? readyPath : path.join(d, "webai2api", "sidecar.pid");
    if (existsSync(pidPath)) {
      const pid = Number(readFileSync(pidPath, "utf8"));
      assert.ok(Number.isInteger(pid) && pid > 0);
      try { process.kill(pid); } catch (err) { if (err.code !== "ESRCH") throw err; }
      await waitForFakeChildExit(pid);
    }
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
