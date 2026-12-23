import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import childProcess from "node:child_process";
import { syncBuiltinESMExports } from "node:module";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { _internal, WebAI2API } from "../index.mjs";

const pluginDir = fileURLToPath(new URL("..", import.meta.url));
const bundled = path.join(pluginDir, "bin", process.platform === "win32" ? "webai2api.exe" : "webai2api");

for (const choice of ["bin", "WEBAI2API_BIN", "WEBAI2API_PYTHON"]) {
  test(`runtime 有内置程序时仍尊重 ${choice}`, async (t) => {
    const directory = fs.mkdtempSync(path.join(tmpdir(), "webai2api-runtime-"));
    const saved = Object.fromEntries(["WEBAI2API_BIN", "WEBAI2API_PYTHON"].map((key) => [key, process.env[key]]));
    const exists = fs.existsSync;
    const commands = [];
    let started = false;
    t.after(() => {
      t.mock.restoreAll();
      syncBuiltinESMExports();
      for (const [key, value] of Object.entries(saved)) {
        if (value === undefined) delete process.env[key];
        else process.env[key] = value;
      }
      fs.rmSync(directory, { recursive: true, force: true });
    });
    delete process.env.WEBAI2API_BIN;
    delete process.env.WEBAI2API_PYTHON;
    if (choice !== "bin") process.env[choice] = "explicit-sidecar";
    t.mock.method(fs, "existsSync", (file) => String(file) === bundled || exists(file));
    t.mock.method(childProcess, "spawn", (command, args) => {
      commands.push([command, ...args]);
      started = true;
      return { pid: 424242, on() {}, unref() {}, kill() {} };
    });
    syncBuiltinESMExports();
    t.mock.method(globalThis, "fetch", async (url) => {
      if (String(url).endsWith("/health")) {
        return new Response(JSON.stringify({ version: "test", protocol_version: 1 }), { status: started ? 200 : 503 });
      }
      return new Response(JSON.stringify({ ok: true, accounts: [] }), { status: 200 });
    });
    const runtime = _internal.makeRuntime({ directory }, {
      ...(choice === "bin" ? { bin: "explicit-sidecar" } : {}),
    });
    await runtime.getSidecar();
    assert.equal(commands.length, 1);
    assert.equal(commands[0][0], "explicit-sidecar");
    if (choice === "WEBAI2API_PYTHON") assert.deepEqual(commands[0].slice(1, 3), ["-m", "webai2api"]);
  });
}

function healthyRuntimeInput(t, magpie) {
  const directory = fs.mkdtempSync(path.join(tmpdir(), "webai2api-host-options-"));
  t.after(() => {
    t.mock.restoreAll();
    syncBuiltinESMExports();
    fs.rmSync(directory, { recursive: true, force: true });
  });
  t.mock.method(childProcess, "spawn", () => {
    assert.fail("host option tests must not start a real sidecar");
  });
  syncBuiltinESMExports();
  t.mock.method(globalThis, "fetch", async (url) => {
    const target = new URL(String(url));
    assert.equal(target.hostname, "127.0.0.1", "only synthetic local health probes are allowed");
    if (target.pathname === "/health") {
      return new Response(JSON.stringify({ version: "host-option-fixture", protocol_version: 1 }));
    }
    assert.equal(target.pathname, "/internal/accounts");
    return new Response(JSON.stringify({ ok: true, accounts: [] }));
  });
  return { directory, magpie };
}

for (const source of ["arguments", "magpie.options"]) {
  for (const poolMode of [false, true]) {
    test(`host boolean option API preserves ${source} runtime settings (poolMode=${poolMode})`, async (t) => {
      const supplied = {
        port: 52932,
        bin: "fixture-explicit-sidecar",
        command: ["fixture-command", "--port", "52932"],
        download: true,
        token: "host-option-fixture-token",
        pollIntervalMs: 417,
        loginTimeoutMs: 45000,
        poolMode: !poolMode,
      };
      const asked = [];
      const input = healthyRuntimeInput(t, {
        ...(source === "magpie.options" ? { options: supplied } : {}),
        option(provider, key) {
          assert.equal(provider, "webai2api");
          asked.push(key);
          return key === "poolMode" ? poolMode : false;
        },
      });
      const runtime = _internal.makeRuntime(input, source === "arguments" ? supplied : {});
      const sidecar = await runtime.getSidecar();
      assert.equal(sidecar.baseUrl, "http://127.0.0.1:52932");
      assert.equal(sidecar.token, supplied.token);
      for (const [key, value] of Object.entries(supplied)) {
        if (key !== "poolMode") assert.deepEqual(runtime.opt(key), value, key);
      }
      assert.equal(runtime.pollIntervalMs, 417);
      assert.equal(runtime.loginTimeoutMs, 45000);
      assert.equal(runtime.opt("poolMode"), poolMode, "an explicit host false is still authoritative");
      assert.deepEqual([...new Set(asked)], ["poolMode"], "only declared boolean options use the host hook");
    });
  }
}

test("unknown host boolean keys do not replace runtime defaults with false", async (t) => {
  const input = healthyRuntimeInput(t, { option: () => false });
  const runtime = _internal.makeRuntime(input, { port: 52932, token: "host-option-fixture-token" });
  await runtime.getSidecar();
  assert.equal(runtime.pollIntervalMs, 1500);
  assert.equal(runtime.loginTimeoutMs, 600000);
  assert.equal(runtime.opt("bin", "fallback-bin"), "fallback-bin");
  assert.equal(runtime.opt("download", true), true);
  assert.equal(runtime.opt("poolMode", true), false);
});

test("late-registered host poolMode is read at use time and disabling it restores the login guard", async (t) => {
  let registered = false;
  let chosen = true;
  const requests = [];
  const input = healthyRuntimeInput(t, {
    option(provider, key) {
      assert.equal(provider, "webai2api");
      return registered && key === "poolMode" ? chosen : false;
    },
  });
  const hooks = WebAI2API(input, {
    baseUrl: "http://127.0.0.1:52932",
    token: "host-option-fixture-token",
    fetchImpl: async (url, init) => {
      requests.push({ url, headers: new Headers(init.headers) });
      return new Response(JSON.stringify({ choices: [] }));
    },
  });
  // The real host only registers auth.options after the plugin factory returns.
  registered = true;
  const loaded = await hooks.auth.loader(async () => undefined);
  const send = () => loaded.fetch("http://placeholder/v1/chat/completions", {
    method: "POST", body: JSON.stringify({ model: "deepseek-v4.1-flash", messages: [] }),
  });
  assert.equal((await send()).status, 200);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, "http://127.0.0.1:52932/v1/chat/completions");
  assert.equal(requests[0].headers.get("x-account-id"), null);

  chosen = false;
  await assert.rejects(send(), /还没有登录账号/);
  assert.equal(requests.length, 1, "disabling pool mode must block unauthenticated generation");
});
