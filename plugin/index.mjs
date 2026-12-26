import path from "node:path";
import { existsSync, readFileSync } from "node:fs";
import {
  PLATFORMS,
  PLATFORM_ORDER,
  COMBINED_ID,
  combinedConfigEntry,
  combinedFallbacks,
  magpieCombinedModels,
  canonicalModelId,
  magpieDisplayFor,
  platformForModel,
  staticModelEntry,
  isRetiredBuiltinModel,
} from "./src/providers.mjs";
import { sidecarFetch } from "./src/http.mjs";
import { ensureSidecar, hasSidecarCache } from "./src/sidecar.mjs";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const isPlainObject = (v) => Boolean(v) && typeof v === "object" && !Array.isArray(v);

// 连不上本地 sidecar（未启动/正在拉起/被 kill）：界面只能看到人话，别把
// Node 的 ECONNREFUSED 原文透给用户。
const isSidecarDown = (err) =>
  /ECONNREFUSED|Connection refused|fetch failed|Unable to connect|socket hang up/i.test(
    String(err?.message || err)
  );
const SIDECAR_DOWN_TEXT = "本地服务正在启动，请稍后重试（无需操作）";
// sidecar 起不来时，登录窗口/推理请求只能看到这里返回的文案；把真实原因
// （下载被网络中断、安装包校验失败、进程提前退出、端口被占……）如实说出来，
// 不能一律伪装成「正在启动，请稍后重试」让人干等。
const sidecarStartErrorText = (err) => {
  const reason = String(err?.message || err || "").trim();
  if (!reason || /ECONNREFUSED|Connection refused/i.test(reason)) return SIDECAR_DOWN_TEXT;
  // doEnsure 自己给出的结论（进程提前退出、端口被占、校验失败……）原样带上，
  // 免得 stderr 里碰巧出现 timeout 等字样时被误判成下载失败。
  const concluded = /^(?:找不到 sidecar|无效的 sidecar 端口|sidecar 端口已占用|sidecar 进程提前退出|sidecar 启动超时|sidecar 下载失败|sidecar integrity|没有可用的 spawn)/;
  if (!concluded.test(reason) &&
      /ECONNRESET|ECONNABORTED|ENOTFOUND|ETIMEDOUT|fetch failed|Unable to connect|socket hang up|aborted|timeout|timed out/i.test(reason)) {
    return "本地服务启动失败：无法下载 sidecar（网络连接中断或超时）。请检查网络或代理后重试";
  }
  const short = reason.length > 300 ? `${reason.slice(0, 300)}…` : reason;
  return `本地服务启动失败：${short}`;
};
const isConnectionRefused = (err) =>
  err?.code === "ECONNREFUSED" || err?.cause?.code === "ECONNREFUSED" ||
  /ECONNREFUSED|Connection refused/i.test(String(err?.message || err));

// 在 ms 内等 promise 落定；超时/取消只返回结果标记，不会取消原 promise
//（sidecar 下载/启动继续在后台跑）。Magpie 给 authorize 的预算只有 1 分钟，
// 下载 43 MB 的 sidecar 可能更久，所以 authorize 不能干等，慢准备要交给
// callback（Magpie 给 Finish 10 分钟）。
const waitAtMost = (promise, ms, signal) =>
  new Promise((resolve) => {
    let settled = false;
    const done = (result) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      signal?.removeEventListener?.("abort", onAbort);
      resolve(result);
    };
    const onAbort = () => done({ aborted: true });
    const timer = setTimeout(() => done({ timeout: true }), ms);
    if (signal?.aborted) return onAbort();
    signal?.addEventListener?.("abort", onAbort, { once: true });
    promise.then((value) => done({ value }), (error) => done({ error }));
  });

// 一个 sidecar 服务全部平台：模块级 promise，避免并发启动多个进程。
const sharedSidecars = new Map();

function sharedSidecar(key, factory) {
  let p = sharedSidecars.get(key);
  if (!p) {
    p = factory();
    sharedSidecars.set(key, p);
    // 只清理自己这一份：旧 promise 失败时可能已经换成了新的（例如 callback
    // 里 resetSidecar 重新拉起的），不能把新的也删掉。
    p.catch(() => { if (sharedSidecars.get(key) === p) sharedSidecars.delete(key); });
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
    options.baseUrl || "",
    sidecarOptions.port || options.port || 18321,
  ].join("|");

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
  // 插件宿主启动就把 sidecar 拉起来（只开 Magpie 即可用）。这个预热在插件
  // 加载上下文里发起（不绑定任何登录的 signInSignal），authorize 超时返回
  // 后不会被取消；deferredLogin 的 callback 优先复用它。
  let warmPromise = getSidecar();
  warmPromise.catch(() => { warmPromise = null; });

  // sidecar 掉线（被外部 kill / 崩溃）后丢掉缓存的实例，下次调用重新拉起。
  const resetSidecar = () => {
    if (!options.baseUrl) sharedSidecars.delete(sidecarKey);
    return getSidecar();
  };

  return {
    input,
    options,
    opt,
    log,
    getSidecar,
    resetSidecar,
    warmSidecar: () => warmPromise,
    pollIntervalMs: clampInt(opt("pollIntervalMs", 500), 500, 0, 60000),
    // 插件等待登录的上限；sidecar 的登录窗能独立存活 30 分钟，超时也不会被杀。
    loginTimeoutMs: clampInt(opt("loginTimeoutMs", 600000), 600000, 10000, 600000),
    // authorize 里最多等 sidecar 就绪多久（必须远小于 Magpie 的 1 分钟预算）；
    // 超过就先返回「正在准备」说明，剩下的准备与轮询交给 callback。
    authorizeWaitMs: clampInt(opt("authorizeWaitMs", 15000), 15000, 0, 45000),
  };
}

function makeHooks(input, options = {}) {
  const rt = makeRuntime(input, options);
  const { opt, log, getSidecar, resetSidecar, warmSidecar, pollIntervalMs, loginTimeoutMs, authorizeWaitMs } = rt;
  // host 在插件工厂返回后才注册 auth.options，且选项可随后更新，不能缓存初始 false。
  const poolMode = () => Boolean(opt("poolMode", false));
  // 新 sidecar 由网关统一执行模型降级；旧 sidecar 没有能力位时继续使用
  // 静态兼容链。协商只在遇到可重试响应时读取，避免普通请求增加往返。
  const legacyFallbackChain = combinedFallbacks();
  let fallbackModeKnown = false;
  let fallbackMode = "";
  let fallbackModePromise = null;
  const readFallbackMode = async () => {
    if (fallbackModeKnown) return fallbackMode;
    if (!fallbackModePromise) {
      fallbackModePromise = (async () => {
        try {
          const sc = await getSidecar();
          const res = await sidecarFetch({
            baseUrl: sc.baseUrl,
            token: sc.token,
            path: "/internal/meta",
            fetchImpl: options.fetchImpl,
          });
          if (res.ok) {
            const meta = await res.json().catch(() => null);
            fallbackMode = meta && typeof meta === "object"
              ? String(meta?.capabilities?.model_fallback || "")
              : "";
          } else {
            // 旧 sidecar 无此端点（404）或响应不是 JSON：不阻塞读体，按旧链兼容。
            try { await res.body?.cancel?.(); } catch { /* ignore */ }
            fallbackMode = "";
          }
          if (fallbackMode !== "gateway") {
            log("[webai2api] deprecated-sidecar/no-meta: fallback to static chain");
          }
        } catch {
          fallbackMode = "";
        } finally {
          fallbackModeKnown = true;
        }
        return fallbackMode;
      })();
    }
    return fallbackModePromise;
  };
  const RETRYABLE = new Set([429, 500, 502, 503, 504]);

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

  const pollLogin = async (sc, session, platform, signal, deadline = Date.now() + loginTimeoutMs) => {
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
        path: `/internal/login/pending/${encodeURIComponent(platform)}`,
        fetchImpl: options.fetchImpl,
        signal,
      });
      const claim = await claimRes.json().catch(() => ({}));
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
          const claim = await claimRes.json();
          if (!claimRes.ok || !claim.ok) {
            message = claim.error || "登录结果确认失败，请重新点一次登录";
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

  // authorize 里 sidecar 没在预算内就绪时的说明：讲清正在准备什么、要多久、
  // 完成后会发生什么，别让用户只看到「正在准备」四个字不知道在等什么。
  // 按状态分支：缓存缺失 = 首次要下载 43 MB；缓存已在 = 只是校验/启动慢。
  const loginPreparingText = (platform) => {
    const cached = hasSidecarCache(input?.directory || process.cwd());
    const why = cached
      ? "本地 sidecar 已就位，正在做完整性校验并启动服务（通常几十秒）"
      : "本机还没有 sidecar，首次使用需要从 GitHub Releases 下载约 43 MB 的安装包并逐个文件核对 sha256，网络慢时可能要一两分钟";
    return `正在准备「${PLATFORMS[platform].name}」登录窗口：${why}。` +
      "完成后登录窗口会自动弹出，请保持 Magpie 打开并稍候，不必重复点击登录；" +
      "若下载失败（连不上 GitHub），界面上的错误会写明原因。";
  };

  const postLoginStart = (sc, platform, signal) =>
    sidecarFetch({
      baseUrl: sc.baseUrl,
      token: sc.token,
      path: "/internal/login/start",
      method: "POST",
      body: { platform, name: PLATFORMS[platform].name },
      fetchImpl: options.fetchImpl,
      signal,
    });

  // 让 sidecar 打开登录窗口。返回 { sc, session } 或 { error: 可读文案 }；
  // 模糊断线（可能已经开窗）原样抛出，由调用方决定不重放。
  const startLoginWindow = async (platform, sc, signal) => {
    let res;
    try {
      res = await postLoginStart(sc, platform, signal);
    } catch (err) {
      // 仅明确拒连且未取消时重试；模糊断线可能已开出登录窗口，不能重放。
      if (signal?.aborted || !isConnectionRefused(err)) throw err;
      log(`[webai2api] sidecar 掉线，重启后重试登录：${err?.message || err}`);
      try {
        sc = await resetSidecar();
        res = await postLoginStart(sc, platform, signal);
      } catch (retryErr) {
        log(`[webai2api] 登录启动失败: ${retryErr?.message || retryErr}`);
        return { error: sidecarStartErrorText(retryErr) };
      }
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) {
      return { error: data.error || `本地服务没有返回登录会话（HTTP ${res.status}）` };
    }
    return { sc, session: String(data.session) };
  };

  // authorize 60 秒预算内 sidecar 没准备好：先返回可读的等待状态，真正的
  // 下载/启动/开窗/轮询放进 callback —— Magpie 对 method:"auto" 的 callback
  // 给 10 分钟（signInTimeout），且宿主把 fetch 绑在 callback 自己的 signal 上，
  // 不会被 authorize 的 1 分钟取消砍断。
  const deferredLogin = (platform, overallDeadline) => ({
    url: "",
    instructions: loginPreparingText(platform),
    method: "auto",
    opened: true,
    async callback(_code, { signal: cbSignal } = {}) {
      const cancelled = "登录已取消（Magpie 关闭了等待窗口）";
      if (cbSignal?.aborted) return { type: "failed", error: cancelled };
      let sc;
      try {
        // authorize 里发起的启动绑定在 authorize 的取消信号上：Go 一拿到
        // authorize 结果就会 cancel，宿主会把它的 fetch 一起中止。所以这里
        // 只复用插件加载时的预热（不绑定登录信号），否则在 callback 自己的
        // 10 分钟上下文里重新拉起。
        const warm = warmSidecar();
        sc = warm ? await warm : await resetSidecar();
      } catch (err) {
        log(`[webai2api] 登录失败（sidecar 不可用）: ${err?.message || err}`);
        return { type: "failed", error: sidecarStartErrorText(err) };
      }
      if (cbSignal?.aborted) return { type: "failed", error: cancelled };
      let started;
      try {
        started = await startLoginWindow(platform, sc, cbSignal);
      } catch (err) {
        if (cbSignal?.aborted) return { type: "failed", error: cancelled };
        log(`[webai2api] 登录启动失败: ${err?.message || err}`);
        return { type: "failed", error: "本地服务未能开始登录（连接中断），请重新点一次登录" };
      }
      if (started.error) return { type: "failed", error: started.error };
      return pollLogin(started.sc, started.session, platform, cbSignal, overallDeadline);
    },
  });

  // 登录窗口由 sidecar 自己打开（内嵌 WebView2），opened:true 告诉 Magpie 不要再开浏览器标签页。
  const startLogin = async (platform, signal) => {
    const overallDeadline = Date.now() + loginTimeoutMs;
    const ready = await waitAtMost(Promise.resolve(getSidecar()), authorizeWaitMs, signal);
    if (ready.aborted) return { type: "failed", error: "登录已取消（Magpie 关闭了等待窗口）" };
    if (ready.error) {
      log(`[webai2api] 登录失败（sidecar 不可用）: ${ready.error?.message || ready.error}`);
      return { type: "failed", error: sidecarStartErrorText(ready.error) };
    }
    if (ready.timeout) {
      log(`[webai2api] sidecar 尚未在 ${authorizeWaitMs}ms 内就绪，先返回准备说明，由 callback 继续`);
      return deferredLogin(platform, overallDeadline);
    }
    const started = await startLoginWindow(platform, ready.value, signal);
    if (started.error) return { type: "failed", error: started.error };
    return {
      // 给 Magpie 一个可展示的地址，让它保留等待窗口；opened:true 表示
      // 页面已由 sidecar 的内嵌 WebView2 打开，宿主不要再开浏览器标签页。
      url: `${started.sc.baseUrl}/internal/login/${encodeURIComponent(started.session)}`,
      instructions: `已打开 ${PLATFORMS[platform].name} 登录窗口，完成登录后回到 Magpie。`,
      method: "auto",
      opened: true,
      async callback(_code, { signal: cbSignal } = {}) {
        return pollLogin(started.sc, started.session, platform, cbSignal, overallDeadline);
      },
    };
  };

  // Magpie 账号 → sidecar 账号。返回 { account, platform }：
  // - 账号池模式：都不固定，交给 sidecar 按模型选池；
  // - oauth 登录：metadata.platform 记录这是哪个平台的账号。
  const ensureAccount = async (auth) => {
    const platform = String(auth?.metadata?.platform || "").toLowerCase();
    if (poolMode()) return { account: "", platform: "" };
    if (auth?.metadata?.account) {
      return { account: String(auth.metadata.account), platform };
    }
    if (auth?.access) return { account: String(auth.access), platform };
    return { account: "", platform };
  };

  // 旧认证只有账号 id，没有 metadata.platform。必须从 sidecar 精确补齐，
  // 不能把“尚未确认平台”当作跨平台请求而悄悄落到共享账号池。
  const completeAccountBinding = async (sc, binding, signal) => {
    if (poolMode() || !binding.account || binding.platform) return binding;
    const fail = () => new Error("webai2api: 无法确认已登录账号的平台，请刷新账号或重新登录");
    const res = await sidecarFetch({
      baseUrl: sc.baseUrl,
      token: sc.token,
      path: "/internal/accounts",
      fetchImpl: options.fetchImpl,
      signal,
    });
    if (!res.ok) {
      try { await res.body?.cancel?.(); } catch { /* ignore */ }
      throw fail();
    }
    const data = await res.json().catch(() => null);
    if (data?.ok !== true || !Array.isArray(data.accounts)) throw fail();
    const matches = data.accounts.filter((a) => isPlainObject(a) && a.id === binding.account);
    if (matches.length !== 1) throw fail();
    const platform = String(matches[0].provider || "").trim().toLowerCase();
    if (!Object.hasOwn(PLATFORMS, platform)) throw fail();
    return { account: binding.account, platform };
  };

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
        const auth = await getAuth();
        let binding = { account: "", platform: "" };
        try {
          binding = await ensureAccount(auth);
        } catch (err) {
          log(`[webai2api] account bind failed: ${err?.message || err}`);
        }
        const requestPlatform = (model) => {
          if (!isPlainObject(provider?.models)) return platformForModel(model);
          const entry = provider.models[model] ?? Object.values(provider.models).find((m) => m?.api?.id === model);
          // 已编译目录是此 loader 的权威边界；被过滤的 custom / 已删除 ID 不再按前缀固定账号。
          return entry ? platformForModel(model, entry) : "";
        };
        return {
          baseURL: sc ? `${sc.baseUrl}/v1` : "http://127.0.0.1:18321/v1",
          async fetch(url, init) {
            init?.signal?.throwIfAborted?.();
            // 首次启动失败不应把该 loader 永久锁死；失败的启动 promise 已被
            // sharedSidecar 清掉，后续请求可以重新获取，成功后仍复用此闭包。
            if (!sc) {
              try {
                sc = await getSidecar();
              } catch (err) {
                log(`[webai2api] sidecar unavailable: ${err?.message || err}`);
                throw new Error(sidecarStartErrorText(err));
              }
            }
            // 没登录、且没开账号池：直接说清楚，别悄悄用 sidecar 里的旧账号
            //（Magpie 里移除账号后，sidecar 里的记录还在）。
            if (!poolMode() && !binding.account) {
              throw new Error("webai2api: 还没有登录账号，请在 Magpie 里点登录");
            }
            const u = new URL(url);

            // 解析请求体里的模型：既要按模型判平台，也要做平台内降级。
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
            // 兼容 <provider>/<model> 形式（Magpie 有时会把前缀带上）及元宝展示 ID。
            const strippedModel = rawModel.replace(/^[^/]+\//, "");
            const model = canonicalModelId(strippedModel);
            const modelPlatform = requestPlatform(strippedModel) || requestPlatform(model);

            const send = async (body) => {
              // 查询失败不缓存空平台，也不发送生成；下次请求仍可补齐。连接拒绝
              // 与下方生成请求共用一次重连边界，不会重放已开始的输出。
              binding = await completeAccountBinding(sc, binding, init?.signal);
              // 账号固定只在「这个账号的平台 == 请求模型的平台」时生效；
              // 换平台模型时仍交给 sidecar 的对应账号池。
              const account =
                binding.account && modelPlatform && binding.platform === modelPlatform
                  ? binding.account
                  : "";
              return sidecarFetch({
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
            };

            let res;
            try {
              res = await send(init?.body);
            } catch (err) {
              // 仅在连接明确未建立时重试；模糊断线可能已触发生成，不能重放。
              if (init?.signal?.aborted || !isConnectionRefused(err)) {
                throw err;
              }
              log(`[webai2api] sidecar 掉线，重启中：${err?.message || err}`);
              sc = await resetSidecar();
              res = await send(init?.body);
            }

            // 新 sidecar 的网关已经执行降级，插件只透传其结果头；只有读取不到
            // 能力位时才启用旧版本静态链，保持向后兼容。
            if (!RETRYABLE.has(res.status)) return res;
            const chain = model ? legacyFallbackChain[model] : null;
            if (!chain?.length) return res;
            const mode = await readFallbackMode();
            if (mode === "gateway") return res;

            for (const alt of chain) {
              try { await res.body?.cancel?.(); } catch { /* ignore */ }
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
              res = altRes;
            }
            return res;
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
            return { error: data.error || SIDECAR_DOWN_TEXT, windows: [] };
          }
          const usage = data.usage || {};
          if (!Array.isArray(usage.windows)) usage.windows = [];
          return usage;
        } catch (err) {
          log(`[webai2api] usage 获取失败: ${err?.message || err}`);
          // 额度取不到不算致命错误，也不该把 ECONNREFUSED 原文摆到面板上；
          // 顺手把 sidecar 重新拉起来，下一轮刷新就正常了。
          if (isSidecarDown(err)) resetSidecar().catch(() => {});
          return {
            error: isSidecarDown(err) ? SIDECAR_DOWN_TEXT : "额度暂时无法获取，稍后自动重试",
            windows: [],
          };
        }
      },
    },

    provider: {
      id: COMBINED_ID,
      async models(provider, { auth, refresh } = {}) {
        const fallback = () => {
          // 未受影响的旧目录保持对象同一性；仅移除退役内置模型时才复制，绝不突变宿主输入。
          const original = provider?.models;
          let out = original;
          if (original && Object.keys(original).length) {
            for (const [id, model] of Object.entries(original)) {
              if (![id, model?.id, model?.api?.id].some((modelId) => isRetiredBuiltinModel(modelId, model))) continue;
              if (out === original) out = { ...original };
              delete out[id];
            }
            if (out === original) return original;
          } else {
            out = magpieCombinedModels();
          }
          // 复制后的目录（即使已过滤为空）仍标记为刷新失败，供宿主识别。
          Object.defineProperty(out, Symbol.for("magpie.fellBack"), { value: true });
          return out;
        };
        try {
          const sc = await getSidecar();
          await reconcileAccounts(sc).catch(() => {});
          const binding = await ensureAccount(auth).catch(() => ({ account: "", platform: "" }));
          const res = await sidecarFetch({
            baseUrl: sc.baseUrl,
            token: sc.token,
            path: refresh ? "/v1/models?refresh=1" : "/v1/models",
            account: binding.account,
            fetchImpl: options.fetchImpl,
          });
          if (!res.ok) {
            try { await res.body?.cancel?.(); } catch { /* ignore */ }
            return fallback();
          }
          const data = await res.json();
          if (!isPlainObject(data) || !Array.isArray(data.data) || data.data.some((m) =>
            !isPlainObject(m) || typeof m.id !== "string" || !m.id.trim()
          )) return fallback();
          // 只列 sidecar 真正能服务的模型（没有可用账号的平台 sidecar 不会返回；
          // 模型条数以前是「静态全量预置」，导致面板上摆着一堆选了必报错的死模型）。
          const entries = [];
          for (const m of data.data) {
            const id = m.id.trim();
            // 明确归属优先于 ID / 前缀，只收五个内置平台，别混入自定义站点。
            const platform = platformForModel(id, m);
            if (!platform || isRetiredBuiltinModel(id, m)) continue;
            // 元宝对外展示 hunyuan-4-flash / hunyuan-4 / yuanbao-deepseek，消除灰色 hy4/ds 后缀；
            // 实际发送上游仍通过 api.id 传真实 id（hy4-flash / hy4 / ds）。
            const mapped = magpieDisplayFor(id, platform);
            const displayId = mapped ? mapped.id : id;
            // 以 sidecar 元数据为准；静态定义只用来补显示名/档位。
            const known = staticModelEntry(id) || {};
            const serverName = [m.name, m.display].find((value) => typeof value === "string" && value.trim());
            const name = serverName && serverName.toLowerCase() !== id.toLowerCase()
              ? serverName
              : (mapped ? mapped.name : serverName);
            const reasoning = typeof m.capabilities?.reasoning === "boolean"
              ? m.capabilities.reasoning
              : m.capabilities?.reasoning?.supported;
            const entry = {
              name: displayId,
              limit: { context: 131072, output: 32768 },
              tool_call: true,
              ...known,
              ...(name !== undefined ? { name } : {}),
              options: {
                ...provider?.models?.[displayId]?.options,
                ...provider?.models?.[id]?.options,
                webai2apiPlatform: platform,
              },
              api: {
                id,
                npm: provider?.npm || "@ai-sdk/openai-compatible",
                ...provider?.models?.[displayId]?.api,
                ...provider?.models?.[id]?.api,
                // 宿主可能带着静态默认端口的编译 API；请求地址必须以当前 sidecar 为准。
                url: `${sc.baseUrl}/v1`,
              },
              ...(m.limit ? { limit: m.limit } : {}),
              ...(typeof reasoning === "boolean" ? { reasoning } : {}),
            };
            // 显式禁用优先于静态档位和远端 variants；缺省能力才保留旧版本兜底。
            if (entry.reasoning === false) delete entry.variants;
            // 档位/标签由 sidecar 的模型元数据驱动（data/models.json 的 meta）。
            else if (Array.isArray(m.variants) && m.variants.length) {
              entry.reasoning = true;
              entry.variants = Object.fromEntries(m.variants.map((v) => [String(v), {}]));
            }
            if (m.tag) entry.tag = String(m.tag);
            else if (m.discovery?.status === "discovered") entry.tag = "新发现";
            if (typeof m.free === "boolean") entry.free = m.free;
            if (typeof m.rate === "number") entry.rate = m.rate;
            entries.push([displayId, platform, entry]);
          }
          // 按 PLATFORM_ORDER 排序（GLM 置顶、DeepSeek 置底），同平台内保持原序。
          const rank = (p) => {
            const idx = PLATFORM_ORDER.indexOf(p);
            return idx === -1 ? PLATFORM_ORDER.length : idx;
          };
          entries.sort((a, b) => rank(a[1]) - rank(b[1]));
          const out = {};
          for (const [id, , entry] of entries) out[id] = entry;
          // 合法空清单（或仅有自定义站点模型）同样是权威成功结果，不复活旧模型。
          return out;
        } catch {
          return fallback();
        }
      },
    },
  };
}

// 单一供应商：一个 webai2api 条目，登录时选平台。
export const WebAI2API = (input, options) => makeHooks(input, options);

export const _internal = { makeHooks, makeRuntime, PLATFORMS, PLATFORM_ORDER };
