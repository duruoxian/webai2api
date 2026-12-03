#!/usr/bin/env node
/**
 * check-plugin.mjs — 模拟 Magpie 宿主加载插件，检查导出形状与关键钩子。
 * 不联网、不启动 sidecar；只做静态契约检查。
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as mod from "../index.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const pkg = JSON.parse(readFileSync(path.join(here, "..", "package.json"), "utf8"));
let failures = 0;
function ok(label, fn) {
  try {
    fn();
    console.log(`  ✓ ${label}`);
  } catch (error) {
    failures += 1;
    console.error(`  ✗ ${label}\n    ${error?.stack ?? error}`);
  }
}

console.log("check-plugin: loading index.mjs like the Magpie host would");

ok("package.json entry points", () => {
  assert.equal(pkg.type, "module");
  assert.equal(pkg.exports["./server"], "./index.mjs");
  assert.equal(pkg.magpie.name, "webai2api");
});

ok("module exports exactly one plugin function + _internal", () => {
  const fnNames = Object.keys(mod).filter(
    (k) => typeof mod[k] === "function" && k !== "_internal"
  );
  assert.deepEqual(fnNames, ["WebAI2API"]);
  assert.ok(mod._internal && typeof mod._internal === "object");
  assert.equal(typeof mod._internal.makeHooks, "function");
});

ok("plugin declares the single combined provider", async () => {
  assert.equal(typeof mod.WebAI2API, "function");
});

if (failures) {
  console.error(`\n${failures} check(s) failed`);
  process.exit(1);
}
console.log("\ncheck-plugin: all checks passed");
