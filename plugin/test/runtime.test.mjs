import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import childProcess from "node:child_process";
import { syncBuiltinESMExports } from "node:module";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { _internal } from "../index.mjs";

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
        return new Response(JSON.stringify({ version: "test" }), { status: started ? 200 : 503 });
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
