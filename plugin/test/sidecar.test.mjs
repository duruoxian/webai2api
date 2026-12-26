import test, { after } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, readFileSync, readdirSync, writeFileSync, existsSync, rmSync } from "node:fs";
import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { deflateRawSync } from "node:zlib";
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
        ? new Response(JSON.stringify({ status: "ok", version: "0.1.56", protocol_version: 1 }), { status: 200 })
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

test("当前 core 0.3.0 / protocol 1 复用时不误报版本差异", async () => {
  assert.equal(SIDECAR_RELEASE, "plugin-v0.3.0");
  const logs = [], fetcher = usableFetch();
  const result = await ensureSidecar({
    directory: dir(), options: { port: 18417, token: "t" }, log: (message) => logs.push(message),
    fetchImpl: (url, init) => String(url).endsWith("/health")
      ? new Response(JSON.stringify({ version: "0.3.0", protocol_version: 1 }))
      : fetcher(url, init),
    spawnImpl: () => assert.fail("current compatible instance must not spawn"),
  });
  assert.equal(result.baseUrl, "http://127.0.0.1:18417");
  assert.equal(result.token, "t");
  assert.deepEqual(logs, []);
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
  assert.equal(spawned, 0, "已存在不同token的实例，不得再次启动或杀进程");
});

for (const protocol of [undefined, null, "1", 0, 2]) {
  test(`已占用端口协议不兼容时不spawn不kill protocol=${protocol}`, async () => {
    let spawned = 0, killed = 0;
    const fetcher = usableFetch();
    await assert.rejects(ensureSidecar({
      directory: dir(), options: { port: 18403, token: "t", bin: "fixture.exe" },
      fetchImpl: (url, init) => String(url).endsWith("/health")
        ? new Response(JSON.stringify({ version: "0.1.55", protocol_version: protocol }))
        : fetcher(url, init),
      spawnImpl: () => { spawned++; return { pid: 1, kill() { killed++; } }; },
    }), /protocol.*1\.\.1.*重启/);
    assert.equal(spawned, 0); assert.equal(killed, 0);
  });
}

test("同协议不同core版本只诊断不阻断复用", async () => {
  const logs = [], fetcher = usableFetch();
  const result = await ensureSidecar({
    directory: dir(), options: { token: "t" }, log: (message) => logs.push(message),
    fetchImpl: (url, init) => String(url).endsWith("/health")
      ? new Response(JSON.stringify({ version: "0.1.54", protocol_version: 1 }))
      : fetcher(url, init),
    spawnImpl: () => assert.fail("compatible existing instance must not spawn"),
  });
  assert.equal(result.token, "t");
  assert.ok(logs.some((message) => message.includes("core 0.1.54 differs from pinned 0.3.0")));
  assert.ok(logs.every((message) => !message.includes("Bearer")));
});

test("新启动自有进程协议不兼容时只回收自己", async () => {
  let spawned = 0, killed = 0;
  const fetcher = usableFetch();
  await assert.rejects(ensureSidecar({
    directory: dir(), options: { token: "t", bin: "fixture.exe" },
    fetchImpl: (url, init) => String(url).endsWith("/health")
      ? new Response(JSON.stringify({ version: "0.1.55", protocol_version: 2 }), { status: spawned ? 200 : 503 })
      : fetcher(url, init),
    spawnImpl: () => { spawned++; return { pid: 1, kill() { killed++; } }; },
  }), /protocol.*重启/);
  assert.equal(spawned, 1); assert.equal(killed, 1);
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
  const saved = readFileSync(path.join(d, "webai2api", "data", "internal-token"), "utf8").trim();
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
  const directory = dir();
  const args = () => ({
    directory,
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
  assert.equal(spawned, 1, "同目录同端口只应 spawn 一次");
});

test("没有 token 时生成并保存，再用于鉴权探针", async () => {
  const d = dir();
  const result = await ensureSidecar({
    directory: d,
    options: { port: 18410 },
    fetchImpl: async (url, init) => {
      if (String(url).endsWith("/health")) {
        return new Response(JSON.stringify({ version: "0.1.56", protocol_version: 1 }));
      }
      const saved = readFileSync(path.join(d, "webai2api", "data", "internal-token"), "utf8").trim();
      assert.match(saved, /^[0-9a-f-]{36}$/);
      assert.equal(new Headers(init.headers).get("authorization"), `Bearer ${saved}`);
      return new Response(JSON.stringify({ ok: true }));
    },
    spawnImpl: () => { throw new Error("不应启动已有的可用 sidecar"); },
  });
  assert.equal(result.token, readFileSync(path.join(d, "webai2api", "data", "internal-token"), "utf8").trim());
});

for (const malformedPath of ["/health", "/internal/accounts"]) {
  test(`${malformedPath} JSON 损坏时不复用已有 sidecar`, async () => {
    let spawned = 0;
    await assert.rejects(ensureSidecar({
      directory: dir(),
      options: { port: malformedPath === "/health" ? 18411 : 18412, token: "t", bin: "webai2api.exe" },
      fetchImpl: (url, init) => {
        if (String(url).endsWith(malformedPath)) return new Response("not JSON");
        return usableFetch()(url, init);
      },
      spawnImpl: () => { spawned++; return { pid: 10 + spawned }; },
    }), /端口已占用/);
    assert.equal(spawned, 0);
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
        String(url).endsWith("/health") ? { version: "fixture", protocol_version: 1 } : { ok: true }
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

test("自有子进程立即退出时提前失败，不等满 healthTimeoutMs", async () => {
  let polls = 0;
  let killed = 0;
  const started = Date.now();
  const fakeChild = {
    pid: 4242,
    exitCode: 1,
    signalCode: null,
    kill() { killed += 1; },
  };
  await assert.rejects(
    ensureSidecar({
      directory: dir(),
      options: { port: 18414, token: "t", bin: "webai2api.exe" },
      fetchImpl: async () => {
        polls += 1;
        return new Response("", { status: 503 });
      },
      spawnImpl: () => fakeChild,
      healthTimeoutMs: 10000,
      pollIntervalMs: 50,
    }),
    /提前退出/
  );
  assert.ok(Date.now() - started < 3000, "不应等待整个 healthTimeoutMs");
  assert.ok(polls <= 3, `应只做少量健康探测，实际 ${polls}`);
});

test("自有子进程通过 exit 事件提前退出时也会提前失败并回收", async () => {
  let polls = 0;
  let killed = 0;
  const listeners = [];
  const fakeChild = {
    pid: 4243,
    exitCode: null,
    signalCode: null,
    on(event, fn) {
      if (event === "exit") listeners.push(fn);
    },
    kill() { killed += 1; },
  };
  const started = Date.now();
  await assert.rejects(
    ensureSidecar({
      directory: dir(),
      options: { port: 18415, token: "t", bin: "webai2api.exe" },
      fetchImpl: async () => {
        polls += 1;
        return new Response("", { status: 503 });
      },
      spawnImpl: () => {
        queueMicrotask(() => {
          fakeChild.exitCode = 2;
          for (const fn of listeners) fn(2, null);
        });
        return fakeChild;
      },
      healthTimeoutMs: 10000,
      pollIntervalMs: 50,
    }),
    /提前退出.*退出码 2/
  );
  assert.ok(Date.now() - started < 3000, "不应等待整个 healthTimeoutMs");
  assert.ok(polls <= 3, `应只做少量健康探测，实际 ${polls}`);
  assert.equal(killed, 1, "失败时应回收自有子进程");
});

test("不同目录即使同端口也各自独立启动，不共享 starting Promise", async () => {
  const d1 = dir();
  const d2 = dir();
  const tokens = ["token-dir-1", "token-dir-2"];
  let spawned = 0;
  const readyDirs = new Set();
  const fetcher = (directory, expectedToken) => (url, init) => {
    if (String(url).endsWith("/health")) {
      return Promise.resolve(readyDirs.has(directory)
        ? new Response(JSON.stringify({ version: "fixture", protocol_version: 1 }), { status: 200 })
        : new Response("", { status: 503 }));
    }
    if (String(url).includes("/internal/accounts")) {
      const ok = readyDirs.has(directory) &&
        new Headers(init?.headers).get("authorization") === `Bearer ${expectedToken}`;
      return Promise.resolve(new Response(JSON.stringify({ ok }), { status: ok ? 200 : 401 }));
    }
    return Promise.resolve(new Response("", { status: 404 }));
  };
  const makeArgs = (directory, token, index) => ({
    directory,
    options: { port: 18416, token, bin: "webai2api.exe" },
    fetchImpl: fetcher(directory, token),
    spawnImpl: () => {
      spawned += 1;
      readyDirs.add(directory);
      return { pid: 500 + index };
    },
    healthTimeoutMs: 1000,
    pollIntervalMs: 20,
  });
  const [r1, r2] = await Promise.all([
    ensureSidecar(makeArgs(d1, tokens[0], 1)),
    ensureSidecar(makeArgs(d2, tokens[1], 2)),
  ]);
  assert.equal(spawned, 2, "不同目录同端口必须各自 spawn 一次");
  assert.equal(r1.token, tokens[0]);
  assert.equal(r2.token, tokens[1]);
  assert.equal(readFileSync(path.join(d1, "webai2api", "data", "internal-token"), "utf8").trim(), tokens[0]);
  assert.equal(readFileSync(path.join(d2, "webai2api", "data", "internal-token"), "utf8").trim(), tokens[1]);
});

const digest = (bytes) => createHash("sha256").update(bytes).digest("hex");
const fixturePlatform = process.platform === "win32" ? "win64" : process.platform === "darwin" ? `macos-${process.arch === "arm64" ? "arm64" : "x64"}` : "linux-x64";
const fixtureBin = process.platform === "win32" ? "webai2api.exe" : "webai2api";

// Inert ZIPs only: no binary in these tests is ever executed.
function pinnedFixture({ root = "", entries, zipEntries, crcError = false, method = 8 } = {}) {
  const prefix = root ? `${root}/` : "";
  const files = entries || {
    [`${prefix}${fixtureBin}`]: Buffer.from("inert executable"),
    [`${prefix}_internal/python312.dll`]: Buffer.from("inert native dependency"),
    [`${prefix}_internal/base_library.zip`]: Buffer.from("inert stdlib"),
  };
  const bundle = { schema_version: 1, archive_root: root, bin_name: fixtureBin,
    exec_relpath: `${prefix}${fixtureBin}`, file_count: Object.keys(files).length,
    files: Object.fromEntries(Object.entries(files).map(([name, bytes]) => [name, { sha256: digest(bytes), size: bytes.length }])) };
  const bundleBytes = Buffer.from(JSON.stringify(bundle));
  const records = [...Object.entries(files), [`${prefix}bundle.json`, bundleBytes]];
  const archive = zipFixture(zipEntries || records, { crcError, method });
  const asset = { kind: "sidecar", platform_id: fixturePlatform,
    archive_name: `webai2api-sidecar-0.1.56-${fixturePlatform}.zip`,
    url: "https://release.invalid/inert.zip", size: archive.length, sha256: digest(archive),
    archive_root: root, exec_relpath: bundle.exec_relpath, bin_name: fixtureBin,
    bundle_sha256: digest(bundleBytes) };
  const manifest = { schema_version: 1, core_version: "0.1.56", plugin_version: "0.4.0",
    protocol_version: 1, plugin_protocol: { min: 1, max: 1 }, sidecar_release: "plugin-v0.1.56",
    status: "prepared", assets: [asset] };
  return { files, bundleBytes, records, archive, asset, manifest };
}

function zipFixture(records, { crcError = false, method = 8 } = {}) {
  const locals = [], centrals = [];
  let offset = 0;
  for (const [name, value, attrs = 0] of records) {
    const filename = Buffer.from(name), data = Buffer.from(value);
    const packed = method === 8 ? deflateRawSync(data) : data;
    let crc = 0xffffffff;
    for (const byte of data) {
      crc ^= byte;
      for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ ((crc & 1) ? 0xedb88320 : 0);
    }
    crc = ((crc ^ 0xffffffff) ^ (crcError ? 1 : 0)) >>> 0;
    const local = Buffer.alloc(30), central = Buffer.alloc(46);
    local.writeUInt32LE(0x04034b50, 0); local.writeUInt16LE(20, 4); local.writeUInt16LE(0x800, 6);
    local.writeUInt16LE(method, 8); local.writeUInt32LE(crc, 14);
    local.writeUInt32LE(packed.length, 18); local.writeUInt32LE(data.length, 22); local.writeUInt16LE(filename.length, 26);
    central.writeUInt32LE(0x02014b50, 0); central.writeUInt16LE(0x314, 4); central.writeUInt16LE(20, 6);
    central.writeUInt16LE(0x800, 8); central.writeUInt16LE(method, 10); central.writeUInt32LE(crc, 16);
    central.writeUInt32LE(packed.length, 20); central.writeUInt32LE(data.length, 24); central.writeUInt16LE(filename.length, 28);
    central.writeUInt32LE(attrs >>> 0, 38); central.writeUInt32LE(offset, 42);
    locals.push(local, filename, packed); centrals.push(central, filename);
    offset += local.length + filename.length + packed.length;
  }
  const directory = Buffer.concat(centrals), end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0); end.writeUInt16LE(records.length, 8); end.writeUInt16LE(records.length, 10);
  end.writeUInt32LE(directory.length, 12); end.writeUInt32LE(offset, 16);
  return Buffer.concat([...locals, directory, end]);
}

function integrityArgs(fixture, dataDir = dir()) {
  return { options: {}, port: 18409, dataDir, releaseManifest: fixture.manifest,
    bundled: path.join(dataDir, "missing", fixtureBin), log: () => {},
    fetchImpl: async (url) => {
      assert.equal(url, fixture.asset.url);
      return new Response(fixture.archive);
    } };
}

function seedPinnedCache(fixture, dataDir) {
  const cache = path.join(dataDir, "sidecar", fixture.manifest.sidecar_release);
  mkdirSync(cache, { recursive: true });
  for (const [name, bytes] of [...Object.entries(fixture.files), [`${fixture.asset.archive_root ? fixture.asset.archive_root + "/" : ""}bundle.json`, fixture.bundleBytes]]) {
    const file = path.join(cache, name);
    mkdirSync(path.dirname(file), { recursive: true }); writeFileSync(file, bytes);
  }
  return cache;
}

test("可信缓存命中也核验完整onedir及固定bundle摘要", async (t) => {
  clearResolverOverrides(t);
  const fixture = pinnedFixture(), dataDir = dir(), cache = seedPinnedCache(fixture, dataDir);
  const args = integrityArgs(fixture, dataDir);
  args.fetchImpl = async () => { throw new Error("cache must not download"); };
  const exe = path.join(cache, fixture.asset.exec_relpath);
  assert.deepEqual(await resolveCmd(args), [exe, "--headless", "--port", "18409"]);
  writeFileSync(path.join(cache, "_internal", "python312.dll"), "tampered");
  await assert.rejects(resolveCmd(args), /cache must not download|完整性|integrity/);
  assert.equal(existsSync(cache), false, "invalid cache must never remain ready");
});

test("篡改cache并重写本地bundle不能绕过可信pin", async (t) => {
  clearResolverOverrides(t);
  const fixture = pinnedFixture(), dataDir = dir(), cache = seedPinnedCache(fixture, dataDir);
  const bundle = JSON.parse(fixture.bundleBytes);
  const altered = Buffer.from("tampered");
  writeFileSync(path.join(cache, fixtureBin), altered);
  bundle.files[fixtureBin] = { sha256: digest(altered), size: altered.length };
  writeFileSync(path.join(cache, "bundle.json"), JSON.stringify(bundle));
  const args = integrityArgs(fixture, dataDir);
  args.fetchImpl = async () => { throw new Error("offline rebuild requested"); };
  await assert.rejects(resolveCmd(args), /offline rebuild requested|完整性|integrity/);
  assert.equal(existsSync(cache), false);
});

for (const [root, method] of [["", 0], ["webai2api", 8]]) {
  test(`离线新安装原子保留完整onedir root=${root || "flat"} method=${method}`, async (t) => {
    clearResolverOverrides(t);
    const fixture = pinnedFixture({ root, method }), args = integrityArgs(fixture);
    let downloads = 0;
    const fetcher = args.fetchImpl;
    args.fetchImpl = (...params) => { downloads++; return fetcher(...params); };
    const cache = path.join(args.dataDir, "sidecar", fixture.manifest.sidecar_release);
    const [exe] = await resolveCmd(args);
    assert.equal(exe, path.join(cache, fixture.asset.exec_relpath));
    for (const [name, bytes] of Object.entries(fixture.files)) assert.deepEqual(readFileSync(path.join(cache, name)), bytes);
    assert.deepEqual(readdirSync(path.dirname(cache)), [fixture.manifest.sidecar_release]);
    assert.equal(downloads, 1);
    assert.equal((await resolveCmd(args))[0], exe);
    assert.equal(downloads, 1, "a fully verified cache does not download again");
  });
}

test("无可信资产pin时失败关闭且不发网络", async (t) => {
  clearResolverOverrides(t);
  const fixture = pinnedFixture(), args = integrityArgs(fixture);
  fixture.manifest.status = "unpublished"; fixture.manifest.assets = [];
  args.fetchImpl = async () => { assert.fail("unpublished manifest must not fetch"); };
  await assert.rejects(resolveCmd(args), /not prepared/);
});

test("错误摘要与截断下载不发布cache且清理临时产物", async (t) => {
  clearResolverOverrides(t);
  for (const kind of ["hash", "short", "long"]) {
    const fixture = pinnedFixture(), args = integrityArgs(fixture);
    if (kind === "hash") fixture.asset.sha256 = "0".repeat(64);
    if (kind === "short") args.fetchImpl = async () => new Response(fixture.archive.subarray(0, 20));
    if (kind === "long") args.fetchImpl = async () => new Response(Buffer.concat([fixture.archive, Buffer.from("extra")]));
    await assert.rejects(resolveCmd(args), /sha256|size mismatch/);
    assert.deepEqual(readdirSync(path.join(args.dataDir, "sidecar")), []);
  }
});

test("HTTP失败与中途断线不发布半成品", async (t) => {
  clearResolverOverrides(t);
  for (const response of [() => new Response("no", { status: 503 }), () => new Response(new ReadableStream({
    start(controller) { controller.enqueue(new Uint8Array([80, 75])); controller.error(new Error("disconnected fixture")); },
  }))]) {
    const fixture = pinnedFixture(), args = integrityArgs(fixture);
    args.fetchImpl = async () => response();
    await assert.rejects(resolveCmd(args), /HTTP 503|disconnected fixture/);
    assert.deepEqual(readdirSync(path.join(args.dataDir, "sidecar")), []);
  }
});

test("CRC损坏即使archive摘要匹配也拒绝，重试可成功", async (t) => {
  clearResolverOverrides(t);
  const bad = pinnedFixture({ crcError: true }), args = integrityArgs(bad);
  await assert.rejects(resolveCmd(args), /CRC/);
  assert.deepEqual(readdirSync(path.join(args.dataDir, "sidecar")), []);
  const good = pinnedFixture();
  assert.ok(existsSync((await resolveCmd(integrityArgs(good, args.dataDir)))[0]));
});

for (const name of ["../escape", "/absolute", "C:/drive", "a\\evil", "a/../escape", "a//b", "a/./b", "aux.txt", "a/evil:stream", "a/dot."]) {
  test(`拒绝不安全ZIP路径 ${name}`, async (t) => {
    clearResolverOverrides(t);
    const fixture = pinnedFixture();
    fixture.archive = zipFixture([...fixture.records, [name, Buffer.from("inert")]]);
    fixture.asset.sha256 = digest(fixture.archive); fixture.asset.size = fixture.archive.length;
    const args = integrityArgs(fixture);
    await assert.rejects(resolveCmd(args), /unsafe/);
    assert.deepEqual(readdirSync(path.join(args.dataDir, "sidecar")), []);
    assert.equal(existsSync(path.join(args.dataDir, "escape")), false);
  });
}

for (const kind of ["symlink", "fifo", "duplicate", "case-collision", "local-name", "unlisted", "missing"]) {
  test(`拒绝ZIP异常条目 ${kind}`, async (t) => {
    clearResolverOverrides(t);
    const fixture = pinnedFixture();
    let records = fixture.records;
    if (kind === "symlink") records = [...records, ["link", Buffer.from("elsewhere"), 0o120777 << 16]];
    if (kind === "fifo") records = [...records, ["fifo", Buffer.alloc(0), 0o010600 << 16]];
    if (kind === "duplicate") records = [...records, records[0]];
    if (kind === "case-collision") records = [...records, [fixtureBin.toUpperCase(), Buffer.from("collision")]];
    if (kind === "unlisted") records = [...records, ["extra.dll", Buffer.from("not pinned")]];
    if (kind === "missing") records = records.slice(1);
    fixture.archive = zipFixture(records);
    if (kind === "local-name") fixture.archive[30] ^= 1;
    fixture.asset.sha256 = digest(fixture.archive); fixture.asset.size = fixture.archive.length;
    const args = integrityArgs(fixture);
    await assert.rejects(resolveCmd(args), /integrity/);
    assert.deepEqual(readdirSync(path.join(args.dataDir, "sidecar")), []);
  });
}

test("下载停滞按 stall 时限中止并报可读原因，不必等满总超时", async (t) => {
  clearResolverOverrides(t);
  const fixture = pinnedFixture(), args = integrityArgs(fixture), cache = path.join(args.dataDir, "sidecar", fixture.manifest.sidecar_release);
  args.downloadTimeouts = { totalMs: 10000, stallMs: 60 };
  args.fetchImpl = async () => new Response(new ReadableStream({
    start(controller) {
      // 只发 ZIP 头两字节后就挂着不再传输；必须按 60ms 停滞线失败而非 10s 总线。
      controller.enqueue(new Uint8Array([80, 75]));
    },
  }));
  const started = Date.now();
  await assert.rejects(resolveCmd(args), /下载停滞|停滞/);
  assert.ok(Date.now() - started < 5000, "stall 超时先生效，不干等总超时");
  assert.equal(existsSync(cache), false, "半成品不得发布缓存");
});

test("cache缺依赖或多文件自动废弃并从可信ZIP重建", async (t) => {
  clearResolverOverrides(t);
  for (const kind of ["missing", "extra"]) {
    const fixture = pinnedFixture(), args = integrityArgs(fixture), cache = seedPinnedCache(fixture, args.dataDir);
    if (kind === "missing") rmSync(path.join(cache, "_internal", "python312.dll"));
    else writeFileSync(path.join(cache, "extra.dll"), "unlisted");
    await resolveCmd(args);
    assert.deepEqual(readFileSync(path.join(cache, "_internal", "python312.dll")), fixture.files["_internal/python312.dll"]);
    assert.equal(existsSync(path.join(cache, "extra.dll")), false);
  }
});

test("sidecar 写进缓存的运行日志及轮转文件不算损坏，也不触发重下", async (t) => {
  clearResolverOverrides(t);
  for (const root of ["", "webai2api"]) {
    const fixture = pinnedFixture({ root }), args = integrityArgs(fixture), cache = seedPinnedCache(fixture, args.dataDir);
    const prefix = root ? `${root}/` : "";
    writeFileSync(path.join(cache, `${prefix}webai2api.log`), "runtime log\n");
    writeFileSync(path.join(cache, `${prefix}webai2api.log.1`), "rotated log\n");
    let downloads = 0;
    const fetcher = args.fetchImpl;
    args.fetchImpl = async (...params) => { downloads += 1; return fetcher(...params); };
    assert.equal((await resolveCmd(args))[0], path.join(cache, fixture.asset.exec_relpath));
    assert.equal(downloads, 0, "运行日志不该让缓存失效重下");
    // 只放过 webai2api.log 及其数字轮转后缀；其他多出来的文件仍判损坏并重建。
    writeFileSync(path.join(cache, `${prefix}webai2api.log.evil`), "not a rotation");
    await resolveCmd(args);
    assert.equal(downloads, 1, "非日志文件必须仍触发可信重建");
    assert.equal(existsSync(path.join(cache, `${prefix}webai2api.log.evil`)), false);
  }
});

test("cache 校验失败时把真实原因写日志再重建", async (t) => {
  clearResolverOverrides(t);
  const fixture = pinnedFixture(), args = integrityArgs(fixture), cache = seedPinnedCache(fixture, args.dataDir);
  const logs = [];
  args.log = (message) => logs.push(message);
  writeFileSync(path.join(cache, "extra.dll"), "unlisted");
  await resolveCmd(args);
  assert.ok(logs.some((m) => /缓存校验失败/.test(m) && /mismatch/.test(m)), logs.join("\n"));
});

test("内置整包也必须匹配可信manifest，不能以任意exe跳过校验", async (t) => {
  clearResolverOverrides(t);
  const fixture = pinnedFixture(), args = integrityArgs(fixture), cache = seedPinnedCache(fixture, dir());
  args.bundled = path.join(cache, fixtureBin);
  args.fetchImpl = async () => { assert.fail("bundled should not download"); };
  assert.equal((await resolveCmd(args))[0], args.bundled);
  writeFileSync(args.bundled, "tampered");
  await assert.rejects(resolveCmd(args), /sha256|size/);
});

test("并发新安装只下载一次且仅发布完整cache", async (t) => {
  clearResolverOverrides(t);
  const fixture = pinnedFixture(), args = integrityArgs(fixture);
  const fetcher = args.fetchImpl;
  let downloads = 0;
  args.fetchImpl = async (...params) => { downloads++; await Promise.resolve(); return fetcher(...params); };
  const [a, b] = await Promise.all([resolveCmd(args), resolveCmd(args)]);
  assert.deepEqual(a, b); assert.equal(downloads, 1);
  assert.deepEqual(readdirSync(path.join(args.dataDir, "sidecar")), [fixture.manifest.sidecar_release]);
});
