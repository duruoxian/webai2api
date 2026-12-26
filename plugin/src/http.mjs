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
  const secret = String(token || "").trim();
  if (!secret) throw new Error("webai2api: missing internal token");
  let h;
  try {
    h = new Headers(headers);
  } catch (err) {
    throw new Error(`webai2api: invalid headers for ${path}: ${err?.message || err}`);
  }
  // 上游凭证由 sidecar 的账号池管理；Magpie 侧带来的 key 不透传。
  h.set("authorization", `Bearer ${secret}`);
  // 空绑定交给对应平台的账号池，不继承宿主请求中残留的固定头。
  h.delete("x-account-id");
  // 降级时请求体的字节数可能变化，交给 fetch 重新计算长度。
  h.delete("content-length");
  if (account) h.set("x-account-id", String(account));
  let passThrough = body;
  if (body !== undefined && !h.has("content-type")) {
    h.set("content-type", "application/json");
  }
  if (
    body !== undefined &&
    typeof body !== "string" &&
    !(body instanceof Uint8Array) &&
    !(body instanceof ArrayBuffer) &&
    !(body instanceof Blob) &&
    !(body instanceof ReadableStream)
  ) {
    passThrough = JSON.stringify(body);
  }
  return fetchImpl(`${baseUrl.replace(/\/$/, "")}${path}`, {
    method,
    headers: h,
    body: passThrough,
    signal,
  });
}
