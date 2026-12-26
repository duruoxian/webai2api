import { sidecarFetch } from "./http.mjs";
import {
  COMBINED_ID,
  PLATFORM_ORDER,
  canonicalModelId,
  combinedConfigEntry,
  combinedModels,
  declaredPlatform,
  isRetiredBuiltinModel,
  magpieDisplayFor,
  platformForModel,
  staticModelEntry,
  withoutProviderPrefix,
} from "./providers.mjs";

const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
const validCatalog = (data) =>
  isObject(data) && Array.isArray(data.data) &&
  data.data.every((m) => isObject(m) && typeof m.id === "string" && m.id.trim());

function modalities(types) {
  const enabled = Array.isArray(types) ? types : ["text"];
  return Object.fromEntries(["text", "image", "audio", "video", "pdf"].map((type) => [type, enabled.includes(type)]));
}

function modelLimits(limit, fallback = { context: 131072, output: 32768 }) {
  const result = isObject(limit) ? { ...limit } : {};
  for (const field of ["context", "output"]) {
    if (!Number.isSafeInteger(result[field]) || result[field] <= 0) result[field] = fallback[field];
  }
  return result;
}

// 历史会话可能仍以旧名称选中模型。仅兼容宿主已有的键，不能凭别名新增授权。
function legacyTarget(key) {
  const id = key.toLowerCase();
  if (id === "yb-hunyuan") return "hy4-flash";
  if (id === "yb-deepseek-v3") return "ds";
  return canonicalModelId(id);
}

function modelEntry(row, platform, key, display, provider, url) {
  const id = row.id.trim();
  const known = staticModelEntry(id);
  const models = provider?.models || {};
  // 展示名可能碰巧占用了旧平台的自定义键，不能沿用它的 API 或选项。
  const configured = key !== id && platformForModel(key, models[key]) === platform ? models[key] : undefined;
  const original = models[id];
  const compatible = (declaredPlatform(original) ?? platform) === platform;
  const name = [row.name, row.display].find((s) => typeof s === "string" && s.trim());
  const api = {
    id,
    npm: provider?.npm || "@ai-sdk/openai-compatible",
    ...configured?.api,
    ...(compatible ? original?.api : undefined),
    // 宿主可能仍带着默认端口，刷新后必须使用本次启动的服务地址。
    url,
  };
  // 宿主编译时常把展示键写入 api.id。还原侧车 ID，同时保留显式自定义的 API ID。
  if (typeof api.id !== "string" || !api.id ||
      legacyTarget(withoutProviderPrefix(api.id)) === legacyTarget(withoutProviderPrefix(id))) {
    api.id = id;
  }

  const caps = row.capabilities;
  const reasoning = typeof caps?.reasoning === "boolean" ? caps.reasoning : caps?.reasoning?.supported;
  const input = modalities(caps?.input);
  // 同时给出 Magpie 运行时注册字段与旧版顶层的能力/档位字段。
  const entry = {
    id: key,
    providerID: COMBINED_ID,
    status: "active",
    headers: {},
    cost: { input: 0, output: 0, cache: { read: 0, write: 0 } },
    api,
    options: {
      ...configured?.options,
      ...(compatible || key === id ? original?.options : undefined),
      webai2apiPlatform: platform,
    },
    name: name && name.toLowerCase() !== id.toLowerCase() ? name : display?.name || name || known?.name || key,
    limit: modelLimits(row.limit, known?.limit),
    tool_call: typeof caps?.toolcall === "boolean" ? caps.toolcall : known?.tool_call ?? true,
  };
  if (typeof reasoning === "boolean") entry.reasoning = reasoning;
  else if (known?.reasoning !== undefined) entry.reasoning = known.reasoning;
  // 显式禁用优先于服务器档位、静态档位。
  if (entry.reasoning !== false) {
    const supplied = Array.isArray(row.variants) ? row.variants.filter((v) => typeof v === "string" && v.trim()) : [];
    const variants = supplied.length ? supplied : Object.keys(known?.variants || {});
    if (variants.length) {
      entry.reasoning = true;
      entry.variants = Object.fromEntries(variants.map((v) => [v, {}]));
    }
  }
  entry.capabilities = {
    temperature: caps?.temperature === true,
    reasoning: entry.reasoning === true,
    attachment: input.image || input.audio || input.video || input.pdf,
    toolcall: entry.tool_call,
    input,
    output: modalities(caps?.output),
    interleaved: false,
  };
  if (typeof row.tag === "string" && row.tag.trim()) entry.tag = row.tag;
  else if (row.discovery?.status === "discovered") entry.tag = "新发现";
  if (typeof row.free === "boolean") entry.free = row.free;
  if (typeof row.rate === "number") entry.rate = row.rate;
  return entry;
}

function compileCatalog(rows, provider, url) {
  // 明确注册的 ID（含 custom）优先于衍生展示名和兼容别名。
  const registered = new Set(rows.map((row) => row.id.trim().toLowerCase()));
  const entries = [];
  const byId = new Map();
  for (const row of rows) {
    const id = row.id.trim();
    const platform = platformForModel(id, row);
    if (!platform || isRetiredBuiltinModel(id, row)) continue;
    const display = magpieDisplayFor(id, platform);
    const key = display && !registered.has(display.id) ? display.id : id;
    entries.push(modelEntry(row, platform, key, display, provider, url));
    byId.set(id.toLowerCase(), { row, platform, key, display });
  }
  for (const [oldKey, old] of Object.entries(provider?.models || {})) {
    const lower = oldKey.toLowerCase();
    const short = registered.has(lower) ? lower : withoutProviderPrefix(oldKey).toLowerCase();
    const target = registered.has(short) ? short : legacyTarget(short);
    const match = byId.get(target);
    if (!match || oldKey === match.key || platformForModel(oldKey, old) !== match.platform) continue;
    if (target !== short && match.platform !== "yuanbao") continue;
    entries.push(modelEntry(match.row, match.platform, oldKey, match.display, provider, url));
  }
  const rank = (m) => PLATFORM_ORDER.indexOf(m.options.webai2apiPlatform);
  entries.sort((a, b) => rank(a) - rank(b));
  return Object.fromEntries(entries.map((m) => [m.id, m]));
}

function markedFallback(models) {
  Object.defineProperty(models, Symbol.for("magpie.fellBack"), { value: true });
  return models;
}

function initialFallback(provider, url) {
  const original = provider?.models;
  if (!original || !Object.keys(original).length) {
    const rows = Object.keys(combinedModels()).map((id) => ({ id }));
    return markedFallback(compileCatalog(rows, provider, url || combinedConfigEntry().api));
  }
  // Magpie 也用原对象的同一性判断回退。只有剔除退役内置项才复制，不修改宿主输入。
  const retained = Object.entries(original).filter(([id, model]) =>
    ![id, model?.id, model?.api?.id].some((key) => isRetiredBuiltinModel(key, model))
  );
  return retained.length === Object.keys(original).length
    ? original : markedFallback(Object.fromEntries(retained));
}

export function createModelLoader({ getSidecar, ensureAccount, fetchImpl }) {
  // 只缓存侧车目录，不留宿主 options / headers。插件实例、服务进程、账号各自隔离。
  const snapshots = new WeakMap();
  let sequence = 0;
  return async function models(provider, { auth, refresh } = {}) {
    const request = ++sequence;
    let scopes, key, url, rows;
    let denied = false;
    try {
      const sc = await getSidecar();
      url = sc.baseUrl + "/v1";
      const binding = await ensureAccount(auth);
      if (!snapshots.has(sc)) snapshots.set(sc, new Map());
      scopes = snapshots.get(sc);
      key = JSON.stringify([binding.platform, binding.account]);
      const res = await sidecarFetch({
        baseUrl: sc.baseUrl,
        token: sc.token,
        path: refresh ? "/v1/models?refresh=1" : "/v1/models",
        headers: { "X-WebAI-Catalog": "registry" },
        account: binding.account,
        signal: AbortSignal.timeout(15000),
        fetchImpl,
      });
      if (!res.ok) {
        denied = res.status === 401 || res.status === 403;
        if (denied) rows = [];
        try { await res.body?.cancel?.(); } catch { /* ignore */ }
      } else {
        const data = await res.json();
        if (validCatalog(data)) rows = data.data;
      }
    } catch {
      // 断线、无效 JSON 都不能清空之前已注册的会话模型。
    }
    const latest = scopes?.get(key);
    if (rows && (!latest || latest.request < request)) {
      // 合法空清单及拒绝访问都要覆盖旧数据，避免下次断线时恢复已删除或未授权模型。
      scopes.set(key, { request, rows });
      const result = compileCatalog(rows, provider, url);
      return denied ? markedFallback(result) : result;
    }
    if (latest) return markedFallback(compileCatalog(latest.rows, provider, url));
    return initialFallback(provider, url);
  };
}
