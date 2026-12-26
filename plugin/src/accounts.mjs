import { PLATFORMS } from "./providers.mjs";
import { sidecarFetch } from "./http.mjs";

export function accountBinding(auth, pooled) {
  if (pooled) return { account: "", platform: "" };
  return {
    account: String(auth?.metadata?.account || auth?.access || "").trim(),
    platform: String(auth?.metadata?.platform || "").trim().toLowerCase(),
  };
}

// 仅缓存旧版账号缺失的平台归属，不缓存哪个账号处于登录状态。
export function createBindingResolver(fetchImpl) {
  let last;
  return async (sc, binding, signal) => {
    const { account, platform } = binding;
    if (!account || platform) return binding;
    if (last?.sc === sc && last.account === account) return last.binding;
    const fail = () => new Error("webai2api: 无法确认已登录账号的平台，请刷新账号或重新登录");
    const res = await sidecarFetch({
      baseUrl: sc.baseUrl, token: sc.token, path: "/internal/accounts", fetchImpl, signal,
    });
    if (!res.ok) {
      await res.body?.cancel().catch(() => {});
      throw fail();
    }
    const data = await res.json().catch(() => null);
    if (data?.ok !== true || !Array.isArray(data.accounts)) throw fail();
    const matches = data.accounts.filter((row) => row?.id === account);
    const owner = String(matches[0]?.provider || "").trim().toLowerCase();
    if (matches.length !== 1 || !Object.hasOwn(PLATFORMS, owner)) throw fail();
    const resolved = { account, platform: owner };
    last = { sc, account, binding: resolved };
    return resolved;
  };
}

const LOCAL_AUTH_ERROR = "插件无法连接已授权的本地服务，请完全退出 Magpie 后重新打开，并检查插件配置。";

export function describeLocalError(status, fallback) {
  return status === 401 || status === 403 ? LOCAL_AUTH_ERROR : fallback;
}

export function usageForHost(usage, binding) {
  const { account_status, windows, ...fields } = usage || {};
  // 共享池、旧版服务、手动停用、暂时不可达都不能证明某个宿主账号已经过期。
  const expired = binding.account && account_status === "expired";
  return { ...fields, windows: Array.isArray(windows) ? windows : [], signIn: expired ? "expired" : "kept" };
}

export async function isolateAuthError(response, platform) {
  if (response.status !== 401) return response;
  const reason = response.headers.get("x-webai-reason");
  // 一个 Magpie 供应商包含五个平台。网站拒绝该模型或本地连接鉴权失败
  // 都不能作为宿主轮换/暂停所有账号的依据。明确失败，不重放本次生成。
  let message;
  if (reason === "api_key_invalid") {
    message = LOCAL_AUTH_ERROR;
  } else if (reason === "upstream_auth" || reason === "account_unavailable") {
    const name = PLATFORMS[platform]?.name || "所选模型对应的平台";
    message = reason === "account_unavailable"
      ? name + " 当前没有可用的登录。请在 Magpie → 供应商 → webai2api 中确认已选中该平台的有效账号，必要时重新登录并重新获取模型。"
      : name + " 拒绝了本次登录验证。请在 Magpie → 供应商 → webai2api 中检查该平台的账号，必要时重新登录。";
  } else {
    return response;
  }
  await response.body?.cancel().catch(() => {});
  const headers = new Headers(response.headers);
  for (const key of ["content-encoding", "content-length", "www-authenticate", "transfer-encoding"]) {
    headers.delete(key);
  }
  headers.set("content-type", "application/json");
  headers.set("x-webai2api-original-status", "401");
  return Response.json({ error: { message, type: "invalid_request_error", code: reason } },
    { status: 422, headers });
}
