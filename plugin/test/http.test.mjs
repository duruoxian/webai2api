import test from "node:test";
import assert from "node:assert/strict";
import { sidecarFetch } from "../src/http.mjs";

for (const account of ["", "acc-bound"]) {
  test(`x-account-id 仅由当前可信绑定决定（${account || "pool"}）`, async () => {
    let seen;
    await sidecarFetch({
      baseUrl: "http://127.0.0.1:1", token: "t", path: "/v1/chat/completions",
      account, headers: { authorization: "Bearer upstream", "x-account-id": "acc-stale" },
      fetchImpl: async (_url, init) => {
        seen = new Headers(init.headers);
        return new Response("{}");
      },
    });
    assert.equal(seen.get("authorization"), "Bearer t");
    assert.equal(seen.get("x-account-id"), account || null);
  });
}

test("ArrayBuffer body 逐字节透传", async () => {
  const bytes = new TextEncoder().encode('{"model":"x"}').buffer;
  let seen;
  await sidecarFetch({
    baseUrl: "http://127.0.0.1:1",
    token: "t",
    path: "/v1/chat/completions",
    method: "POST",
    body: bytes,
    fetchImpl: async (_url, init) => {
      seen = init;
      return new Response("{}", { status: 200 });
    },
  });
  assert.ok(seen.body instanceof ArrayBuffer);
  assert.deepEqual(new Uint8Array(seen.body), new Uint8Array(bytes));
});

test("空 token 本地快速失败", async () => {
  await assert.rejects(
    sidecarFetch({
      baseUrl: "http://127.0.0.1:1",
      token: "",
      path: "/v1/models",
      fetchImpl: async () => new Response("{}", { status: 200 }),
    }),
    /missing internal token/
  );
});

test("非法 header 报错包含 path", async () => {
  await assert.rejects(
    sidecarFetch({
      baseUrl: "http://127.0.0.1:1",
      token: "t",
      path: "/v1/models",
      headers: { "x-bad": "a\nb" },
      fetchImpl: async () => new Response("{}", { status: 200 }),
    }),
    /invalid headers for \/v1\/models/
  );
});
