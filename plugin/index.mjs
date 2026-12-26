import path from "node:path";
import { existsSync, readFileSync } from "node:fs";
import {
  PLATFORMS,
  PLATFORM_ORDER,
  COMBINED_ID,
  combinedConfigEntry,
  canonicalModelId,
  platformForModel,
  withoutProviderPrefix,
} from "./src/providers.mjs";
import {
  accountBinding, createBindingResolver, describeLocalError, isolateAuthError, usageForHost,
} from "./src/accounts.mjs";
import { createModelLoader } from "./src/registry.mjs";
import { sidecarFetch } from "./src/http.mjs";
import { ensureSidecar } from "./src/sidecar.mjs";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const isPlainObject = (v) => Boolean(v) && typeof v === "object" && !Array.isArray(v);

// 连不上本地 sidecar（未启动/正在拉起/被 kill）：界面只能看到人话，别把
// Node 的 ECONNREFUSED 原文透给用户。
const isSidecarDown = (err) =>
  /ECONNREFUSED|Connection refused|fetch failed|Unable to connect|socket hang up/i.test(
    String(err?.message || err)
  );
const SIDECAR_DOWN_TEXT = "本地服务正在启动，请稍后重试（无需操作）";
const isConnectionRefused = (err) =>
  err?.code === "ECONNREFUSED" || err?.cause?.code === "ECONNREFUSED" ||
  /ECONNREFUSED|Connection refused/i.test(String(err?.message || err));

function generationConnectionRefused(err) {
  // 有结构化错误码时以它为准。断流或超时的附加信息可能提到别处的连接拒绝。
  const code = err?.cause?.code ?? err?.code;
  if (code) return code === "ECONNREFUSED";
  return /^(?:fetch failed:\s*)?(?:connect\s+)?(?:ECONNREFUSED|Connection refused)\b/i.test(
    String(err?.message || err)
  );
}

// 生成 POST 不自动跟随 307/308，否则 fetch 会在插件之外重发请求体。
const generationFetch = (impl = fetch) => (url, init) =>
  impl(url, { ...init, redirect: "manual" });

function discourageReplay(response) {
  // fetch 返回的响应头通常是只读的。直接移交原始流，不预读、复制或取消正文。
  if (response.status < 300) return response;
  const headers = new Headers(response.headers);
  headers.set("x-should-retry", "false");
  return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
}

// 一个 sidecar 服务全部平台：模块级 promise，避免并发启动多个进程。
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

function makeRuntime(input, options = {}) {
  // 运行参数来自第二参数 / 兼容的 options 对象；host option 仅用于已声明的布尔选项。
  const magpieOpts = isPlainObject(input?.magpie?.options) ? input.magpie.options : {};
  const opt = (key, fallback) => {
    // Magpie 对未声明键恒返回 false，不能拿它覆盖 port/bin/token 等运行参数。
    const fromHook = key === "poolMode" ? input?.magpie?.option?.(COMBINED_ID, key) : undefined;
    return fromHook ?? options[key] ?? magpieOpts[key] ?? fallback;
  };
  const clampInt = (value, fallbackValue, min, max) => {
    const n = Number(value);
    return Number.isFinite(n) ? Math.min(max, Math.max(min, Math.trunc(n))) : fallbackValue;
  };

  const log = (msg) => {
    try {
      input?.client?.app?.log?.({ service: "webai2api", level: "info", message: msg });
    } catch {
      // 日志失败不影响请求
    }
  };

  // 启动程序的优先级统一交给 sidecar 解析，显式配置优先于内置程序。
  const sidecarOptions = { ...options, ...magpieOpts };
  for (const k of ["port", "baseUrl", "token", "command", "bin", "download", "pollIntervalMs", "loginTimeoutMs", "poolMode"]) {
    const v = opt(k, undefined);
    if (v !== undefined) sidecarOptions[k] = v;
  }
  // 用最终生效的端口做键：Magpie 选项里改了 port 也不会和默认端口串实例。
  const sidecarKey = [
    input?.directory || process.cwd(),
    sidecarOptions.baseUrl || "",
    sidecarOptions.port || options.port || 18321,
  ].join("|");

  // 显式配置的连接只属于本插件实例。相同地址也可能使用不同的本地授权。
  const fixed = sidecarOptions.baseUrl && sidecarOptions.token
    ? Promise.resolve({
        baseUrl: sidecarOptions.baseUrl.replace(/\/$/, ""),
        token: sidecarOptions.token,
      })
    : null;
  const getSidecar = () => {
    if (fixed) return fixed;
    return sharedSidecar(sidecarKey, () =>
      ensureSidecar({
        $: input?.$,
        directory: input?.directory || process.cwd(),
        options: sidecarOptions,
        log,
      })
    );
  };
  // 插件宿主启动就把 sidecar 拉起来（只开 Magpie 即可用）。
  getSidecar().catch(() => {});

  // sidecar 掉线（被外部 kill / 崩溃）后丢掉缓存的实例，下次调用重新拉起。
  const resetSidecar = () => {
    if (!fixed) sharedSidecars.delete(sidecarKey);
    return getSidecar();
  };

  return {
    input,
    options,
    opt,
    log,
    getSidecar,
    resetSidecar,
    pollIntervalMs: clampInt(opt("pollIntervalMs", 500), 500, 0, 60000),
    // 插件等待登录的上限；sidecar 的登录窗能独立存活 30 分钟，超时也不会被杀。
    loginTimeoutMs: clampInt(opt("loginTimeoutMs", 600000), 600000, 10000, 600000),
  };
}

function makeHooks(input, options = {}) {
  const rt = makeRuntime(input, options);
  const { opt, log, getSidecar, resetSidecar, pollIntervalMs, loginTimeoutMs } = rt;
  // host 在插件工厂返回后才注册 auth.options，且选项可随后更新，不能缓存初始 false。
  const poolMode = () => Boolean(opt("poolMode", false));
  // ── 与 Magpie 的账号对账 ──────────────────────────────────────────
  // Magpie 删账号只删 plugin-auth.json（host 的 signOut 不通知插件），
  // sidecar 里的副本会留下继续被选号。这里读 Magpie 的认证文件，把已经没有
  // 对应 Magpie 账号的 sidecar 账号删掉；文件读不到就整轮跳过，绝不误删。
  // 刚入库（10 分钟内）的账号跳过：登录成功到 Magpie 落盘之间有窗口期。
  const RECONCILE_INTERVAL_MS = 60000;
  const RECONCILE_FRESH_MS = 10 * 60 * 1000;
  let lastReconcileAt = 0;
  let reconcileInflight = null;

  const magpieLiveAccounts = () => {
    const dir = String(input?.directory || "");
    if (!dir) return null;
    const file = path.join(dir, "plugin-auth.json");
    if (!existsSync(file)) return null;
    let data;
    try {
      data = JSON.parse(readFileSync(file, "utf8"));
    } catch {
      return null;
    }
    if (!isPlainObject(data)) return null;
    const ids = new Set(); // oauth 账号在 sidecar 的 id
    const legacyProviderIds = new Set(Object.values(PLATFORMS).map(({ id }) => id));
    for (const [key, entry] of Object.entries(data)) {
      const providerId = key.split("#")[0];
      const isCombinedProvider = providerId === COMBINED_ID;
      const isLegacyProvider = legacyProviderIds.has(providerId);
      if (!isCombinedProvider && !isLegacyProvider) {
        // Unknown webai legacy providers may still own sidecar accounts; do not infer deletion.
        if (key.startsWith("webai-")) return null;
        continue;
      }
      if (!isPlainObject(entry)) return null;
      const metadata = entry.metadata;
      if (metadata !== undefined && metadata !== null && !isPlainObject(metadata)) return null;
      const hasMetadataAccount = isPlainObject(metadata) && Object.hasOwn(metadata, "account");
      const rawAccount = hasMetadataAccount ? metadata.account : entry.access;
      if (typeof rawAccount !== "string") return null;
      const account = rawAccount.trim();
      if (!/^acc-[A-Za-z0-9_-]{1,124}$/.test(account)) return null;
      if (hasMetadataAccount && typeof entry.access === "string") {
        const accessAccount = entry.access.trim();
        if (/^acc-[A-Za-z0-9_-]{1,124}$/.test(accessAccount) && accessAccount !== account) return null;
      }
      ids.add(account);
    }
    return { ids };
  };

  const reconcileAccounts = async (sc) => {
    if (!sc) return;
    if (reconcileInflight) return reconcileInflight;
    const now = Date.now();
    if (now - lastReconcileAt < RECONCILE_INTERVAL_MS) return;
    lastReconcileAt = now;
    reconcileInflight = (async () => {
      const live = magpieLiveAccounts();
      if (!live) return;
      const res = await sidecarFetch({
        baseUrl: sc.baseUrl,
        token: sc.token,
        path: "/internal/accounts",
        fetchImpl: options.fetchImpl,
      });
      if (!res.ok) return;
      const data = await res.json().catch(() => ({}));
      for (const a of data.accounts || []) {
        const id = String(a.id || "");
        if (!id || live.ids.has(id) || a.login_pending) continue;
        // 刚创建的账号留给正在进行的登录认领。
        const born = Number(a.created_at || 0);
        if (born && now - born * 1000 < RECONCILE_FRESH_MS) continue;
        const del = await sidecarFetch({
          baseUrl: sc.baseUrl,
          token: sc.token,
          path: `/internal/accounts/${encodeURIComponent(id)}`,
          method: "DELETE",
          fetchImpl: options.fetchImpl,
        });
        if (del.ok) log(`[webai2api] 已清理 Magpie 侧不存在的账号 ${id}`);
      }
    })()
      .catch((err) => log(`[webai2api] 账号对账失败: ${err?.message || err}`))
      .finally(() => {
        reconcileInflight = null;
      });
    return reconcileInflight;
  };

  const pollLogin = async (sc, session, platform, signal) => {
    const deadline = Date.now() + loginTimeoutMs;
    let result = null;
    let message = "";
    let aborted = false;
    let downStreak = 0;
    // sidecar 重启检测：重启后内存里的登录会话没了，状态文件会永远停在
    // opening/waiting（没人再写它），轮询 status 只能干等到超时。发现
    // started_at 变了就改走「认领已完成登录」（登录助手是独立进程，凭证
    // 照样会入库），这样用户登录完不用再点一次重试。
    let baselineStart = 0;
    let claimMode = false;

    const successResult = (accountId) => {
      // 面板上直接显示统一的英文平台名，不拼随机四位 ID 后缀。
      const label = PLATFORMS[platform].name;
      return {
        type: "success",
        access: accountId,
        accountId: label,
        expires: 0,
        metadata: { platform, account: accountId, label },
      };
    };

    const tryClaim = async () => {
      const claimRes = await sidecarFetch({
        baseUrl: sc.baseUrl,
        token: sc.token,
        path: `/internal/login/pending/${encodeURIComponent(platform)}?session=${encodeURIComponent(session)}`,
        fetchImpl: options.fetchImpl,
        signal,
      });
      const claim = await claimRes.json().catch(() => ({}));
      if (!claimRes.ok) message = describeLocalError(claimRes.status, "无法查询登录结果，请重新点一次登录");
      return claimRes.ok && claim?.ok ? String(claim.account_id || "") : "";
    };

    while (!result && Date.now() < deadline) {
      if (signal?.aborted) {
        aborted = true;
        message = "登录已取消（Magpie 关闭了等待窗口）";
        break;
      }
      try {
        if (claimMode) {
          const accountId = await tryClaim();
          if (message) break;
          if (accountId) {
            result = successResult(accountId);
            break;
          }
          // 登录助手可能还在跑：下一轮再看
          await sleep(pollIntervalMs);
          continue;
        }
        const res = await sidecarFetch({
          baseUrl: sc.baseUrl,
          token: sc.token,
          path: `/internal/login/status/${encodeURIComponent(session)}`,
          fetchImpl: options.fetchImpl,
          signal,
        });
        downStreak = 0;
        const data = await res.json().catch(() => ({}));
        if (!res.ok || data?.ok === false) {
          message = describeLocalError(res.status, "无法查询本次登录，请重新点一次登录");
          break;
        }
        const startedAt = Number(data?.started_at || 0);
        if (startedAt) {
          if (!baselineStart) baselineStart = startedAt;
          else if (startedAt !== baselineStart) {
            log("[webai2api] sidecar 重启过，改走登录结果认领");
            claimMode = true;
            await sleep(0);
            continue;
          }
        }
        const status = data?.state?.status;
        if (status === "success") {
          const account = String(data?.account?.id || session);
          const claimRes = await sidecarFetch({
            baseUrl: sc.baseUrl,
            token: sc.token,
            path: `/internal/login/claim/${encodeURIComponent(account)}`,
            method: "POST",
            fetchImpl: options.fetchImpl,
            signal,
          });
          const claim = await claimRes.json().catch(() => ({}));
          if (!claimRes.ok || !claim.ok) {
            message = describeLocalError(claimRes.status, claim.error || "登录结果确认失败，请重新点一次登录");
            break;
          }
          result = successResult(account);
          break;
        }
        if (status === "error" || status === "failed") {
          message = data?.state?.message || "登录失败";
          break;
        }
      } catch (err) {
        if (signal?.aborted) {
          aborted = true;
          message = "登录已取消（Magpie 关闭了等待窗口）";
          break;
        }
        log(`[webai2api] login poll error: ${err?.message || err}`);
        // sidecar 掉线（重启/崩溃）：登录会话已随进程丢失，再等也没意义。
        // 连续 3 次连不上就直接给可读结论，别让用户对着 10 分钟超时。
        if (isSidecarDown(err) && ++downStreak >= 3) {
          message = "登录会话已失效（本地服务重启），请重新点一次登录";
          break;
        }
      }
      await sleep(pollIntervalMs);
    }

    if (!result) {
      log(`[webai2api] login ended: ${message || "登录超时"}`);
      // 任何时候都不杀登录窗：sidecar 的窗口能独立存活 30 分钟，
      // 完成后用户再点一次登录就会直接认领（见 sidecar 的 pending 逻辑）。
      return {
        type: "failed",
        error: aborted
          ? "登录窗口仍开着：完成登录后，再点一次登录即可把账号加进来"
          : message || "还在等登录：完成登录后，再点一次登录即可把账号加进来",
      };
    }
    return result;
  };

  // 登录窗口由 sidecar 自己打开（内嵌 WebView2），opened:true 告诉 Magpie 不要再开浏览器标签页。
  const startLogin = async (platform, signal) => {
    let sc;
    try {
      sc = await getSidecar();
    } catch (err) {
      log(`[webai2api] 登录失败（sidecar 未就绪）: ${err?.message || err}`);
      return { type: "failed", error: SIDECAR_DOWN_TEXT };
    }
    let res;
    try {
      res = await sidecarFetch({
        baseUrl: sc.baseUrl,
        token: sc.token,
        path: "/internal/login/start",
        method: "POST",
        body: { platform, name: PLATFORMS[platform].name },
        fetchImpl: options.fetchImpl,
        signal,
      });
    } catch (err) {
      // 仅明确拒连且未取消时重试；模糊断线可能已开出登录窗口，不能重放。
      if (signal?.aborted || !isConnectionRefused(err)) throw err;
      log(`[webai2api] sidecar 掉线，重启后重试登录：${err?.message || err}`);
      try {
        sc = await resetSidecar();
        res = await sidecarFetch({
          baseUrl: sc.baseUrl,
          token: sc.token,
          path: "/internal/login/start",
          method: "POST",
          body: { platform, name: PLATFORMS[platform].name },
          fetchImpl: options.fetchImpl,
          signal,
        });
      } catch (retryErr) {
        log(`[webai2api] 登录启动失败: ${retryErr?.message || retryErr}`);
        return { type: "failed", error: SIDECAR_DOWN_TEXT };
      }
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) {
      return { type: "failed", error: describeLocalError(res.status, data.error || SIDECAR_DOWN_TEXT) };
    }
    const session = String(data.session);
    return {
      // 给 Magpie 一个可展示的地址，让它保留等待窗口；opened:true 表示
      // 页面已由 sidecar 的内嵌 WebView2 打开，宿主不要再开浏览器标签页。
      url: `${sc.baseUrl}/internal/login/${encodeURIComponent(session)}`,
      instructions: data.reused === true
        ? `正在恢复 ${PLATFORMS[platform].name} 登录。若登录窗口仍打开，请完成登录并返回 Magpie。`
        : `已打开 ${PLATFORMS[platform].name} 登录窗口，完成登录后回到 Magpie。`,
      method: "auto",
      opened: true,
      async callback(_code, { signal: cbSignal } = {}) {
        return pollLogin(sc, session, platform, cbSignal);
      },
    };
  };

  const ensureAccount = async (auth) => accountBinding(auth, poolMode());

  const methods = PLATFORM_ORDER.map((platform) => ({
    type: "oauth",
    label: PLATFORMS[platform].name,
    authorize: (_inputs, { signal } = {}) => startLogin(platform, signal),
  }));

  return {
    config: async (cfg) => {
      cfg.provider ??= {};
      cfg.provider[COMBINED_ID] ??= combinedConfigEntry();
    },

    auth: {
      provider: COMBINED_ID,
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
      async loader(getAuth, provider) {
        let sc = null;
        try {
          sc = await getSidecar();
        } catch (err) {
          log(`[webai2api] sidecar unavailable: ${err?.message || err}`);
        }
        const resolveBinding = createBindingResolver(options.fetchImpl);
        const resolvePlatform = (raw) => {
          const short = withoutProviderPrefix(raw);
          const canonical = canonicalModelId(short);
          const models = provider?.models;
          if (!isPlainObject(models)) return platformForModel(short);
          // 完整 ID 可能归属另一平台。显式 custom 同样结束查找，不能再按短名绑定。
          for (const key of new Set([raw, short, canonical])) {
            if (Object.hasOwn(models, key)) {
              const entry = models[key];
              return entry ? platformForModel(key, entry) : "";
            }
            // 网关允许大小写差异。仅匹配目录中已有的键或 API ID；归属或目标冲突时不猜测。
            const lower = key.toLowerCase();
            let match;
            for (const [id, entry] of Object.entries(models)) {
              if (!entry) continue;
              const apiId = entry.api?.id;
              const wire = typeof apiId === "string" && apiId ? apiId : id;
              if (id.toLowerCase() !== lower && wire.toLowerCase() !== lower) continue;
              const platform = platformForModel(key, entry);
              if (match && (match.model !== wire || match.platform !== platform)) return "";
              match = { model: wire, platform };
            }
            if (match) return match.platform;
          }
          return "";
        };
        return {
          baseURL: sc ? `${sc.baseUrl}/v1` : "http://127.0.0.1:18321/v1",
          async fetch(url, init) {
            // SDK 可传 Request 或 URL + init，保持当次请求的方法、内容及取消信号。
            if (url instanceof Request) {
              const req = new Request(url, init);
              init = {
                method: req.method, headers: req.headers, signal: req.signal,
                body: req.body ? await req.arrayBuffer() : undefined,
              };
              url = req.url;
            }
            init?.signal?.throwIfAborted?.();
            // 登录切换即时生效。并发请求和同一请求内的重试各自保留原绑定。
            const pooled = poolMode();
            const binding = accountBinding(await getAuth(), pooled);
            // 首次启动失败不应把该 loader 永久锁死；失败的启动 promise 已被
            // sharedSidecar 清掉，后续请求可以重新获取，成功后仍复用此闭包。
            if (!sc) {
              try {
                sc = await getSidecar();
              } catch (err) {
                log(`[webai2api] sidecar unavailable: ${err?.message || err}`);
                throw new Error(SIDECAR_DOWN_TEXT);
              }
            }
            // 没登录、且没开账号池：直接说清楚，别悄悄用 sidecar 里的旧账号
            //（Magpie 里移除账号后，sidecar 里的记录还在）。
            if (!pooled && !binding.account) {
              throw new Error("webai2api: 还没有登录账号，请在 Magpie 里点登录");
            }
            const u = new URL(url);

            const generation = init?.method?.toUpperCase() === "POST" &&
              /^\/v1\/(?:chat\/completions|messages)\/?$/.test(u.pathname);

            // 只根据模型选择绑定的平台，原始请求体不变。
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
            const modelPlatform = resolvePlatform(String(payload?.model || "").trim());

            const send = async () => {
              // 查询失败不缓存空平台，也不发送生成；下次请求仍可补齐。连接拒绝
              // 与下方生成请求共用一次重连边界，不会重放已开始的输出。
              const connection = sc;
              const current = await resolveBinding(connection, binding, init?.signal);
              // 账号固定只在「这个账号的平台 == 请求模型的平台」时生效；
              // 换平台模型时仍交给 sidecar 的对应账号池。
              const account =
                current.account && modelPlatform && current.platform === modelPlatform
                  ? current.account
                  : "";
              init?.signal?.throwIfAborted?.();
              return sidecarFetch({
                baseUrl: connection.baseUrl,
                token: connection.token,
                path: `${u.pathname}${u.search}`,
                method: init?.method || "GET",
                body: init?.body,
                headers: init?.headers,
                account,
                fetchImpl: generation ? generationFetch(options.fetchImpl) : options.fetchImpl,
                signal: init?.signal,
              });
            };

            let res;
            try {
              res = await send();
            } catch (err) {
              // 仅在连接明确未建立时重试；模糊断线可能已触发生成，不能重放。
              const refused = generation ? generationConnectionRefused(err) : isConnectionRefused(err);
              if (init?.signal?.aborted || !refused) {
                throw err;
              }
              log("[webai2api] 无法连接本地服务，重新连接一次");
              sc = await resetSidecar();
              res = await send();
            }

            // 收到响应后不再重连或换模型，旧版服务也一样。仅给生成错误添加 SDK 提示。
            const result = await isolateAuthError(res, modelPlatform);
            return generation ? discourageReplay(result) : result;
          },
        };
      },

      async usage(getAuth) {
        try {
          const sc = await getSidecar();
          await reconcileAccounts(sc).catch(() => {});
          const auth = await getAuth();
          const binding = await ensureAccount(auth).catch(() => ({ account: "", platform: "" }));
          const q = binding.account
            ? `account=${encodeURIComponent(binding.account)}`
            : binding.platform
              ? `platform=${encodeURIComponent(binding.platform)}`
              : "";
          const res = await sidecarFetch({
            baseUrl: sc.baseUrl,
            token: sc.token,
            path: q ? `/internal/usage?${q}` : "/internal/usage",
            fetchImpl: options.fetchImpl,
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok) {
            return { error: describeLocalError(res.status, data.error || SIDECAR_DOWN_TEXT),
              windows: [], signIn: "kept" };
          }
          return usageForHost(data.usage, binding);
        } catch (err) {
          log(`[webai2api] usage 获取失败: ${err?.message || err}`);
          // 额度取不到不算致命错误，也不该把 ECONNREFUSED 原文摆到面板上；
          // 顺手把 sidecar 重新拉起来，下一轮刷新就正常了。
          if (isSidecarDown(err)) resetSidecar().catch(() => {});
          return {
            error: isSidecarDown(err) ? SIDECAR_DOWN_TEXT : "额度暂时无法获取，稍后自动重试",
            windows: [], signIn: "kept",
          };
        }
      },
    },

    provider: {
      id: COMBINED_ID,
      models: createModelLoader({ getSidecar, ensureAccount, fetchImpl: options.fetchImpl }),
    },
  };
}

// 单一供应商：一个 webai2api 条目，登录时选平台。
export const WebAI2API = (input, options) => makeHooks(input, options);

export const _internal = { makeHooks, makeRuntime, PLATFORMS, PLATFORM_ORDER };
