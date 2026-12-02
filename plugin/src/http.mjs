// 所有对 sidecar 的请求都从这里走：内部 Bearer + 账号固定头。
export async function sidecarFetch({
  baseUrl,
  token,
  path,
  method = "GET",
  body,
  headers = {},
  account = "",
  fetchImpl = fetch,
  signal,
}) {
  const h = new Headers(headers);
  // 上游凭证由 sidecar 的账号池管理；Magpie 侧带来的 key 不透传。
  h.set("authorization", `Bearer ${token}`);
  if (account) h.set("x-account-id", String(account));
  if (body !== undefined && !h.has("content-type")) {
    h.set("content-type", "application/json");
  }
  return fetchImpl(`${baseUrl.replace(/\/$/, "")}${path}`, {
    method,
    headers: h,
    body:
      body === undefined
        ? undefined
        : typeof body === "string" || body instanceof Uint8Array
          ? body
          : JSON.stringify(body),
    signal,
  });
}
