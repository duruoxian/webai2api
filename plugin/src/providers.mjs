// 平台定义：一个 Magpie 供应商 = 一个网页版平台。
// 模型元数据来自 webai2api/providers.py 的 PROVIDER_MODELS / DEFAULT_LIMITS。
export const PLATFORMS = {
  deepseek: {
    id: "webai-deepseek",
    name: "DeepSeek",
    platform: "deepseek",
    models: {
      "deepseek-v4.1-flash": {
        name: "DeepSeek V4.1 Flash",
        limit: { context: 131072, output: 32768 },
        tool_call: true,
        reasoning: true,
      },
    },
  },
  chatglm: {
    id: "webai-glm",
    name: "GLM",
    platform: "chatglm",
    models: {
      "GLM-5.4": {
        name: "GLM-5.4",
        // 官方规格 1M 上下文 / 128K 输出（智谱开放平台 / Z.AI / Bedrock 一致）
        limit: { context: 1048576, output: 131072 },
        tool_call: true,
      },
      "GLM-5.3-Flash": {
        name: "GLM-5.3-Flash",
        limit: { context: 1048576, output: 131072 },
        tool_call: true,
      },
    },
  },
  kimi: {
    id: "webai-kimi",
    name: "Kimi",
    platform: "kimi",
    models: {
      "kimi-k3": {
        name: "Kimi K3",
        limit: { context: 262144, output: 32768 },
        tool_call: true,
      },
      "kimi-k2.8": {
        name: "Kimi K2.8",
        limit: { context: 262144, output: 32768 },
        tool_call: true,
      },
      "kimi-k2.6": {
        name: "Kimi K2.6",
        limit: { context: 262144, output: 32768 },
        tool_call: true,
      },
    },
  },
  qwen: {
    id: "webai-qwen",
    name: "Qwen",
    platform: "qwen",
    models: {
      "qwen3.7-plus": {
        name: "Qwen3.7 Plus",
        limit: { context: 262144, output: 65536 },
        tool_call: true,
      },
      "qwen3.8-max": {
        name: "Qwen3.8 Max",
        limit: { context: 262144, output: 65536 },
        tool_call: true,
      },
      "qwen3.8-omni-flash": {
        name: "Qwen3.8 Omni Flash",
        limit: { context: 262144, output: 65536 },
        tool_call: true,
      },
    },
  },
  yuanbao: {
    id: "webai-yuanbao",
    name: "Yuanbao",
    platform: "yuanbao",
    models: {
      "hy4-flash": {
        name: "hy4-flash",
        limit: { context: 131072, output: 32768 },
        tool_call: true,
        reasoning: true,
        variants: { low: {}, high: {} },
      },
      "hy4": {
        name: "hy4",
        limit: { context: 131072, output: 32768 },
        tool_call: true,
        reasoning: true,
      },
      "ds": {
        name: "ds",
        limit: { context: 131072, output: 32768 },
        tool_call: true,
        reasoning: true,
        variants: { low: {}, high: {} },
      },
    },
  },
};

// 网页版的「快速/深度」在侧车里已经映射到 reasoning_effort；
// 这里暴露成 Magpie 的推理档位（low=快速，medium=自动/深度，high=思考/极致）。
for (const platform of ["chatglm", "qwen"]) {
  for (const model of Object.values(PLATFORMS[platform].models)) {
    model.reasoning = true;
    model.variants = { low: {}, medium: {}, high: {} };
  }
}

export function providerConfigEntry(platform) {
  const def = PLATFORMS[platform];
  if (!def) throw new Error(`unknown platform: ${platform}`);
  return {
    name: def.name,
    npm: "@ai-sdk/openai-compatible",
    api: "http://127.0.0.1:18321/v1",
    models: { ...def.models },
  };
}

// 单一供应商：网页版平台合并成一个 Magpie provider。
// 登录时按平台选一个方式；ds / hy4* 属于元宝，deepseek* 属于独立 DeepSeek。
export const COMBINED_ID = "webai2api";
export const COMBINED_NAME = "webai2api";
// 与无头网关一致，仅对未命中完整注册 ID 的请求去掉一次本供应商前缀。
export function withoutProviderPrefix(id) {
  const prefix = COMBINED_ID + "/";
  return id.startsWith(prefix) ? id.slice(prefix.length) : id;
}

export const PLATFORM_ORDER = ["chatglm", "kimi", "qwen", "yuanbao", "deepseek"];

export function combinedModels() {
  const out = {};
  for (const platform of PLATFORM_ORDER) {
    Object.assign(out, PLATFORMS[platform].models);
  }
  return out;
}

// 单模型静态定义（显示名/档位兜底）；未知模型返回 null。
export function staticModelEntry(id) {
  for (const platform of PLATFORM_ORDER) {
    const entry = PLATFORMS[platform].models[id];
    if (entry) return entry;
  }
  return null;
}

// Magpie 显示名与展示 ID 对齐表：Magpie rawId() 在 idKey(name) 包含 idKey(id) 时
// 不再追加灰色原始 ID；对外展示 hunyuan-4-flash / hunyuan-4 / yuanbao-deepseek，
// 请求上游仍通过 api.id 发送 hy4-flash / hy4 / ds（后端亦有同名别名兜底）。
export const MAGPIE_MODEL_DISPLAY = {
  "hy4-flash": { id: "hunyuan-4-flash", name: "Hunyuan 4 Flash" },
  "hy4": { id: "hunyuan-4", name: "Hunyuan 4" },
  "ds": { id: "yuanbao-deepseek", name: "Yuanbao DeepSeek" },
};
export const MAGPIE_DISPLAY_TO_CANONICAL = Object.fromEntries(
  Object.entries(MAGPIE_MODEL_DISPLAY).map(([canonical, v]) => [v.id, canonical])
);
export function canonicalModelId(id) {
  const raw = String(id || "").trim();
  return MAGPIE_DISPLAY_TO_CANONICAL[raw.toLowerCase()] || raw;
}
export function magpieDisplayFor(id, platform) {
  if (platform !== "yuanbao") return null;
  const raw = String(id || "").trim();
  return MAGPIE_MODEL_DISPLAY[raw] || null;
}

export function magpieCombinedModels() {
  const out = {};
  for (const platform of PLATFORM_ORDER) {
    for (const [id, entry] of Object.entries(PLATFORMS[platform].models)) {
      const mapped = magpieDisplayFor(id, platform);
      if (mapped) {
        out[mapped.id] = {
          ...entry,
          name: mapped.name,
          api: { id },
        };
      } else {
        out[id] = entry;
      }
    }
  }
  return out;
}

export function combinedConfigEntry() {
  return {
    name: COMBINED_NAME,
    npm: "@ai-sdk/openai-compatible",
    api: "http://127.0.0.1:18321/v1",
    models: magpieCombinedModels(),
  };
}

// /v1/models 返回全平台目录时，按前缀筛出本平台的模型。
export const MODEL_PREFIXES = {
  deepseek: ["deepseek"],
  chatglm: ["glm"],
  kimi: ["kimi", "moonshot"],
  qwen: ["qwen"],
  yuanbao: ["hy4", "ds", "yb"],
};

// 平台内的模型降级链：上游 429/5xx 时按顺序换模型（同平台、同账号池）。
// 用户明确：DeepSeek / GLM 不自动降级；Kimi / Qwen 允许。
export const MODEL_FALLBACKS = {
  kimi: {
    "kimi-k3": ["kimi-k2.8", "kimi-k2.6"],
    "kimi-k2.8": ["kimi-k2.6"],
  },
  qwen: {
    "qwen3.8-max": ["qwen3.7-plus"],
    "qwen3.8-omni-flash": ["qwen3.7-plus"],
  },
};

export function combinedFallbacks() {
  const out = {};
  for (const chain of Object.values(MODEL_FALLBACKS)) Object.assign(out, chain);
  return out;
}

// 明确归属优先；只有旧目录未提供归属时才按静态 ID / 前缀兼容。
export function declaredPlatform(metadata) {
  const ownerOf = (source) => {
    const provider = typeof source?.provider === "string" ? source.provider.trim().toLowerCase() : "";
    const owner = typeof source?.owned_by === "string" ? source.owned_by.trim().toLowerCase() : "";
    return provider || (owner ? owner.replace(/-web$/, "") : undefined);
  };
  // options 是 Magpie 编译模型时保留的字段；本轮编译归属优先于继承的旧 options。
  const compiled = metadata?.options?.webai2apiPlatform;
  return ownerOf(metadata)
    ?? (typeof compiled === "string" ? compiled : undefined)
    ?? ownerOf(metadata?.options);
}

export function platformForModel(model, metadata) {
  const declared = declaredPlatform(metadata);
  if (declared !== undefined) return Object.hasOwn(PLATFORMS, declared) ? declared : "";
  const id = canonicalModelId(
    String(model || "")
      .replace(/^[^/]+\//, "")
      .replace(/^webai-[^/]+\//, "")
  ).toLowerCase();
  if (!id) return "";
  for (const platform of PLATFORM_ORDER) {
    if (Object.keys(PLATFORMS[platform].models).some((mid) => mid.toLowerCase() === id)) return platform;
  }
  for (const platform of PLATFORM_ORDER) {
    if ((MODEL_PREFIXES[platform] || []).some((p) => p === "ds" ? id === p : id.startsWith(p))) return platform;
  }
  return "";
}

// 只退役旧内置展示，不封死未知型号；显式 custom / 其他平台归属不受 GLM 名称影响。
export function isRetiredBuiltinModel(model, metadata) {
  const id = String(model || "").trim()
    .replace(/^[^/]+\//, "")
    .replace(/^webai-[^/]+\//, "");
  return id.toLowerCase() === "glm-5.3" && platformForModel(id, metadata) === "chatglm";
}
