import test from "node:test";
import assert from "node:assert/strict";
import { copyFileSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";

const checker = fileURLToPath(new URL("../scripts/check-plugin.mjs", import.meta.url));
const pluginDir = path.dirname(path.dirname(checker));

function run(script, cwd) {
  const result = spawnSync(process.execPath, [script], {
    cwd, encoding: "utf8", timeout: 10000,
  });
  assert.ifError(result.error);
  return { status: result.status, output: result.stdout + result.stderr };
}

function fixture(t, body) {
  const root = mkdtempSync(path.join(tmpdir(), "webai2api-tooling-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const dir = path.join(root, "plugin");
  mkdirSync(path.join(dir, "scripts"), { recursive: true });
  const script = path.join(dir, "scripts", "check-plugin.mjs");
  copyFileSync(checker, script);
  for (const [cwd, entry] of [[root, "./plugin/index.mjs"], [dir, "./index.mjs"]]) {
    writeFileSync(path.join(cwd, "package.json"), JSON.stringify({
      type: "module", main: entry, exports: { ".": entry, "./server": entry },
      magpie: { name: "webai2api" },
    }));
  }
  writeFileSync(path.join(dir, "index.mjs"), `
    export const _internal = { makeHooks() {} };
    export async function WebAI2API(input, options) { ${body} }
  `);
  return { script, root };
}

function failed(result) {
  assert.equal(result.status, 1, result.output);
  assert.match(result.output, /1 check\(s\) failed/);
  assert.doesNotMatch(result.output, /all checks passed/);
}

test("host checker works from repository and nested plugin directories", () => {
  for (const cwd of [path.dirname(pluginDir), pluginDir]) {
    const result = run(checker, cwd);
    assert.equal(result.status, 0, result.output);
    assert.match(result.output, /all checks passed/);
  }
});

test("host checker awaits and reports delayed config failures", (t) => {
  const { script, root } = fixture(t, `return {
    auth: { provider: "webai2api" }, provider: { id: "webai2api" },
    async config() {
      await new Promise((resolve) => setTimeout(resolve, 10));
      throw new Error("delayed config failure");
    },
  };`);
  const result = run(script, root);
  failed(result);
  assert.match(result.output, /delayed config failure/);
});

test("host checker rejects a retired per-platform provider hook", (t) => {
  const { script, root } = fixture(t, `return {
    auth: { provider: "webai2api" }, provider: { id: "webai-deepseek" },
  };`);
  const result = run(script, root);
  failed(result);
  assert.match(result.output, /webai-deepseek/);
});
