import path from "node:path";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import {
  PLATFORMS,
  providerConfigEntry,
  MODEL_PREFIXES,
  MODEL_FALLBACKS,
} from "./src/providers.mjs";
import { sidecarFetch } from "./src/http.mjs";
import { ensureSidecar } from "./src/sidecar.mjs";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const isPlainObject = (v) => Boolean(v) && typeof v === "object" && !Array.isArray(v);

// 插件目录：本地安装时 bin/webai2api.exe 随插件一起分发。
const pluginDir = path.dirname(fileURLToPath(import.meta.url));
const bundledSidecar = path.join(
  pluginDir,
  "bin",
  process.platform === "win32" ? "webai2api.exe" : "webai2api"
);

// 五个供应商共享同一个 sidecar：模块级 promise，避免并发启动 5 个进程。
const sharedSidecars = new Map();

function sharedSidecar(key, factory) {
  let p = sharedSidecars.get(key);
  if (!p) {
    p = factory();
    sharedSidecars.set(key, p);
    p.catch(() => sharedSidecars.delete(key));
  }
  return p;
}

// 每个平台一个插件函数；Magpie 会把它们当成独立供应商。
function makeHooks(platform, input, options = {}) {
  const def = PLATFORMS[platform];
  if (!def) throw new Error(`unknown platform: ${platform}`);

  // Magpie 插件选项：第二参数 + input.magpie.options + magpie.option(provider, key)。
  const magpieOpts = isPlainObject(input?.magpie?.options) ? input.magpie.options : {};
  const opt = (key, fallback) => {
    const fromHook = input?.magpie?.option?.(def.id, key);
    const value = fromHook ?? options[key] ?? magpieOpts[key] ?? fallback;
    return value;
  };
  const clampInt = (value, fallbackValue, min, max) => {
    const n = Number(value);
    return Number.isFinite(n) ? Math.min(max, Math.max(min, Math.trunc(n))) : fallbackValue;
  };
  const pollIntervalMs = clampInt(opt("pollIntervalMs", 1500), 1500, 0, 60000);
  const loginTimeoutMs = clampInt(opt("loginTimeoutMs", 180000), 180000, 1000, 600000);
  const cardActions = Boolean(input?.magpie?.cardActions);
  const poolMode = Boolean(opt("poolMode", false));
  const fallbackChain = MODEL_FALLBACKS[platform] || {};
  const RETRYABLE = new Set([429, 500, 502, 503, 504]);

  // 本地安装优先用插件自带的 sidecar（明天只装插件即可）。
  const sidecarOptions = { ...options, ...magpieOpts };
  for (const k of ["port", "baseUrl", "token", "command", "pollIntervalMs", "loginTimeoutMs", "poolMode"]) {
    const v = opt(k, undefined);
    if (v !== undefined) sidecarOptions[k] = v;
  }
  if (!sidecarOptions.command && existsSync(bundledSidecar)) {
    sidecarOptions.command = [
      bundledSidecar,
      "--headless",
      "--port",
      String(sidecarOptions.port || 18321),
    ];
  }

  const sidecarKey = [
    input?.directory || process.cwd(),
    options.baseUrl || "",
    options.port || 18321,
  ].join("|");

  const log = (msg) => {
    try {
      input?.client?.app?.log?.({ service: "webai2api", level: "info", message: msg });
    } catch {
      // 日志失败不影响请求
    }
  };

  const getSidecar = () => {
    if (options.baseUrl && options.token) {
      return sharedSidecar(`fixed:${sidecarKey}`, () =>
        Promise.resolve({
          baseUrl: options.baseUrl.replace(/\/$/, ""),
          token: options.token,
        })
      );
    }
    return sharedSidecar(sidecarKey, () =>
      ensureSidecar({
        $: input?.$,
        directory: input?.directory || process.cwd(),
        options: sidecarOptions,
        log,
      })
    );
  };
  // 插件宿主启动就把 sidecar 拉起来（只开 Magpie 即可用，R3）。
  getSidecar().catch(() => {});

  const staticModels = () => ({ ...def.models });

  // Magpie 账号 → sidecar 账号 id。
  // - oauth 登录：access 就是 sidecar 账号 id；
  // - api key（CanTrustAI）：首次使用时在 sidecar 建账号（同 key 幂等），并记住映射。
  const ensureAccount = async (auth) => {
    // pool 模式：不固定账号，交给 sidecar 的账号池（粘性 + 冷却 + 日限额）。
    if (poolMode) return "";
    if (auth?.metadata?.account) return String(auth.metadata.account);
    if (auth?.access) return String(auth.access);
    if (auth?.type === "api" && auth.key) {
      const sc = await getSidecar();
      const res = await sidecarFetch({
        baseUrl: sc.baseUrl,
        token: sc.token,
        path: "/internal/accounts",
        method: "POST",
        body: { platform, name: def.name, key: auth.key },
        fetchImpl: options.fetchImpl,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        throw new Error(data.error || `sidecar ${res.status}`);
      }
      return String(data.account.id);
    }
    return "";
  };

  const startLogin = async (signal) => {
    const sc = await getSidecar();
    const res = await sidecarFetch({
      baseUrl: sc.baseUrl,
      token: sc.token,
      path: "/internal/login/start",
      method: "POST",
      body: { platform, name: def.name },
      fetchImpl: options.fetchImpl,
      signal,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) {
      return { type: "failed", error: data.error || `sidecar ${res.status}` };
    }
    const session = String(data.session);
    return {
      url: `${sc.baseUrl}/internal/login/${encodeURIComponent(session)}`,
      instructions: "请在弹出的浏览器窗口完成登录，完成后回到 Magpie。",
      method: "auto",
      async callback(_code, { signal: cbSignal } = {}) {
        return pollLogin(sc, session, cbSignal);
      },
    };
  };

  const cancelLogin = async (sc, session) => {
    try {
      // 不传原 signal：用户取消后仍要完成清理请求。
      await sidecarFetch({
        baseUrl: sc.baseUrl,
        token: sc.token,
        path: `/internal/login/cancel/${encodeURIComponent(session)}`,
        method: "POST",
        fetchImpl: options.fetchImpl,
      });
    } catch {
      // 取消失败不影响返回给用户的结果
    }
  };

  const pollLogin = async (sc, session, signal) => {
    const deadline = Date.now() + loginTimeoutMs;
    let result = null;
    let message = "";
    while (!result && Date.now() < deadline) {
      if (signal?.aborted) {
        message = "登录已取消";
        break;
      }
      try {
        const res = await sidecarFetch({
          baseUrl: sc.baseUrl,
          token: sc.token,
          path: `/internal/login/status/${encodeURIComponent(session)}`,
          fetchImpl: options.fetchImpl,
          signal,
        });
        const data = await res.json().catch(() => ({}));
        const status = data?.state?.status;
        if (status === "success") {
          result = {
            type: "success",
            // access 和 accountId 都必须是 sidecar 账号 id；显示名只在 metadata 里。
            access: session,
            accountId: data?.account?.id || session,
            expires: 0,
          };
          break;
        }
        if (status === "error" || status === "failed") {
          message = data?.state?.message || "登录失败";
          break;
        }
      } catch (err) {
        if (signal?.aborted) {
          message = "登录已取消";
          break;
        }
        log(`[webai2api] login poll error: ${err?.message || err}`);
      }
      await sleep(pollIntervalMs);
    }

    if (!result) {
      await cancelLogin(sc, session);
      return { type: "failed", error: message || "登录超时" };
    }
    return result;
  };

  const methods =
    platform === "cantrust"
      ? [{ type: "api", label: "CanTrustAI API Key", placeholder: "sk-…" }]
      : [
          {
            type: "oauth",
            label: `登录${def.name}`,
            authorize: (inputs, { signal } = {}) => startLogin(signal),
          },
        ];

  return {
    config: async (cfg) => {
      cfg.provider ??= {};
      cfg.provider[def.id] ??= providerConfigEntry(platform);
    },

    auth: {
      provider: def.id,
      options: [
        {
          key: "poolMode",
          label: "共享账号池 / Shared account pool",
          description:
            "Leave one Magpie account enabled and let the sidecar rotate between all signed-in accounts for this website (session sticky, cooldown on 429, daily cap).",
          default: false,
        },
      ],
      methods,
      async loader(getAuth) {
        let sc = null;
        try {
          sc = await getSidecar();
        } catch (err) {
          log(`[webai2api] sidecar unavailable: ${err?.message || err}`);
        }
        const auth = await getAuth();
        let account = "";
        try {
          account = await ensureAccount(auth);
        } catch (err) {
          log(`[webai2api] account bind failed: ${err?.message || err}`);
        }
        return {
          baseURL: sc ? `${sc.baseUrl}/v1` : "http://127.0.0.1:18321/v1",
          async fetch(url, init) {
            if (!sc) throw new Error("webai2api sidecar 未就绪");
            const u = new URL(url);
            const send = (body) =>
              sidecarFetch({
                baseUrl: sc.baseUrl,
                token: sc.token,
                path: `${u.pathname}${u.search}`,
                method: init?.method || "GET",
                body,
                headers: init?.headers,
                account,
                fetchImpl: options.fetchImpl,
                signal: init?.signal,
              });

            let res = await send(init?.body);

            // Kimi / Qwen：429/5xx 时按平台内降级链换模型重试。
            let payload = null;
            try {
              let raw = init?.body;
              if (raw instanceof ArrayBuffer) raw = new TextDecoder().decode(raw);
              else if (ArrayBuffer.isView(raw)) {
                raw = new TextDecoder().decode(new Uint8Array(raw.buffer, raw.byteOffset, raw.byteLength));
              }
              if (typeof raw === "string") payload = JSON.parse(raw);
            } catch {
              payload = null;
            }
            const rawModel = String(payload?.model || "");
            // 兼容 <provider>/<model> 形式（Magpie 有时会把前缀带上）。
            const model = rawModel.replace(/^webai-[^/]+\//, "");
            const chain = model ? fallbackChain[model] : null;
            if (!RETRYABLE.has(res.status) || !chain?.length) return res;

            try { await res.body?.cancel?.(); } catch { /* ignore */ }
            for (const alt of chain) {
              log(`[webai2api] ${model} → ${alt}（上游 ${res.status}）`);
              const altRes = await send(JSON.stringify({ ...payload, model: alt }));
              if (!RETRYABLE.has(altRes.status)) {
                try {
                  const headers = new Headers(altRes.headers);
                  headers.set("x-webai2api-fallback", `${model}->${alt}`);
                  return new Response(altRes.body, {
                    status: altRes.status,
                    statusText: altRes.statusText,
                    headers,
                  });
                } catch {
                  return altRes;
                }
              }
              try { await altRes.body?.cancel?.(); } catch { /* ignore */ }
              res = altRes;
            }
            return res;
          },
        };
      },

      async usage(getAuth) {
        try {
          const sc = await getSidecar();
          const auth = await getAuth();
          const account = await ensureAccount(auth);
          const q = account
            ? `account=${encodeURIComponent(account)}`
            : `platform=${encodeURIComponent(platform)}`;
          const res = await sidecarFetch({
            baseUrl: sc.baseUrl,
            token: sc.token,
            path: `/internal/usage?${q}`,
            fetchImpl: options.fetchImpl,
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok) {
            return { error: data.error || `sidecar ${res.status}`, windows: [] };
          }
          const usage = data.usage || {};
          // Magpie 用量页已有会话/模型统计；这里只提供账号级窗口，不放死按钮。
          if (!Array.isArray(usage.windows)) usage.windows = [];
          return usage;
        } catch (err) {
          return { error: String(err?.message || err), windows: [] };
        }
      },

    },

    provider: {
      id: def.id,
      async models(provider, { auth } = {}) {
        const fallback = () => {
          // 宿主靠对象同一性或符号识别「模型列表刷新失败」，避免覆盖用户配置。
          if (provider?.models && Object.keys(provider.models).length) return provider.models;
          const out = staticModels();
          Object.defineProperty(out, Symbol.for("magpie.fellBack"), { value: true });
          return out;
        };
        try {
          const sc = await getSidecar();
          const account = await ensureAccount(auth).catch(() => "");
          const res = await sidecarFetch({
            baseUrl: sc.baseUrl,
            token: sc.token,
            path: `/v1/models?platform=${encodeURIComponent(platform)}`,
            account,
            fetchImpl: options.fetchImpl,
          });
          if (!res.ok) return fallback();
          const data = await res.json();
          const out = { ...staticModels() };
          const prefixes = MODEL_PREFIXES[platform] || [];
          for (const m of data?.data || []) {
            const id = String(m?.id || "").trim();
            if (!id) continue;
            if (prefixes.length && !prefixes.some((p) => id.toLowerCase().startsWith(p))) {
              continue;
            }
            // 以 sidecar 元数据为准，但保留静态兜底字段：改 data/models.json 立即生效。
            const entry = {
              name: id,
              limit: { context: 262144, output: 32768 },
              tool_call: true,
              ...(out[id] || {}),
              ...(m.limit ? { limit: m.limit } : {}),
              ...(m.capabilities?.reasoning
                ? { reasoning: true }
                : m.capabilities && typeof m.capabilities === "object"
                  ? {}
                  : {}),
            };
            out[id] = entry;
            // 档位/标签由 sidecar 的模型元数据驱动（data/models.json 的 meta），
            // 新增平台/模型无需改插件代码。
            if (Array.isArray(m.variants) && m.variants.length) {
              entry.reasoning = true;
              entry.variants = Object.fromEntries(
                m.variants.map((v) => [String(v), {}])
              );
            }
            if (m.tag) entry.tag = String(m.tag);
            if (typeof m.free === "boolean") entry.free = m.free;
            if (typeof m.rate === "number") entry.rate = m.rate;
          }
          return out;
        } catch {
          return fallback();
        }
      },
    },
  };
}

export const WebAI2APIDeepSeek = (input, options) => makeHooks("deepseek", input, options);
export const WebAI2APIGLM = (input, options) => makeHooks("chatglm", input, options);
export const WebAI2APIKimi = (input, options) => makeHooks("kimi", input, options);
export const WebAI2APIQwen = (input, options) => makeHooks("qwen", input, options);
export const WebAI2APICantrust = (input, options) => makeHooks("cantrust", input, options);

export const _internal = { makeHooks, PLATFORMS };
