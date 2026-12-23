import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const html = readFileSync(new URL("../../webai2api/web/index.html", import.meta.url), "utf8");
const initializer = html.slice(html.indexOf("  const pxEl="), html.indexOf("  const eg=", html.indexOf("  const pxEl=")));

function proxyInput(account) {
  const input = { value: "previous-value", placeholder: "previous-placeholder" };
  vm.runInNewContext(initializer, { acc: account, document: { getElementById: () => input } });
  return input;
}

test("masked proxy credentials are not prefilled and blank editing clearly retains them", () => {
  const input = proxyInput({ proxy: "http://masked:masked@localhost", proxy_masked: true, has_proxy: true });
  assert.equal(input.value, "");
  assert.match(input.placeholder, /留空保持/);
});

test("switching to an ordinary or new account clears the previous proxy mask placeholder", () => {
  const ordinary = proxyInput({ proxy: "http://127.0.0.1:99" });
  assert.equal(ordinary.value, "http://127.0.0.1:99");
  assert.doesNotMatch(ordinary.placeholder, /留空保持/);
  assert.equal(proxyInput(null).value, "");
});

const save = html.match(/async function saveAccount\(\)\{[\s\S]*?\n\}/)?.[0];
assert.ok(save);

for (const [egress, proxy, expected] of [
  ["custom", "", undefined], ["custom", "http://127.0.0.1:99", "http://127.0.0.1:99"], ["direct", "", ""],
]) {
  test(`proxy edits retain, replace or explicitly leave the custom route (${egress}/${proxy || "blank"})`, async () => {
    let sent;
    const fields = { accId: "acc-proxy", accName: "account", accProvider: "qwen", accProxy: proxy, accEgress: egress };
    const context = {
      document: { getElementById: (id) => ({ value: fields[id] || "" }) },
      api: async (_path, _method, body) => { sent = body; return { ok: true }; },
      apiOk: (value) => value.ok, closeModal() {}, refresh() {}, toast() {},
    };
    vm.runInNewContext(save, context);
    await context.saveAccount();
    assert.equal(sent.proxy, expected);
    if (expected === undefined) assert.equal(Object.hasOwn(sent, "proxy"), false);
  });
}
