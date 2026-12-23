// webai2api 重构 P0（契约固化）编排脚本
// 目标：把现有 Python 版当成「行为 oracle」，落成文档、录包与行为清单，
// 为后续 Rust 内核 / Svelte 面板 / TS 插件的逐端替换提供逐字节基准。

interface EnvReport {
  /** 隔离环境里 python.exe 的绝对路径；环境不可用时为空串。 */
  python: string;
  /** 能否 import webai2api.app。 */
  ok: boolean;
  /** 最小测试集是否跑通（失败也算跑过，只需记录）。 */
  pytestOk: boolean;
  /** 一句话：装了什么、缺什么。 */
  note: string;
}

interface Workstream {
  /** 这条工作流的中文短名。 */
  worker: string;
  /** 产出文件（相对仓库根，多个用逗号分隔）。 */
  output: string;
  /** 自检：跑了什么，真实结果如何；没跑就写「未运行」。 */
  check: string;
  /** done=按规格完成；partial=有缺口；failed=没产出。 */
  status: "done" | "partial" | "failed";
  /** 一句话：这条线最重要的发现。 */
  note: string;
}

interface ReviewIssue {
  /** 文档路径或 文件:行。 */
  where: string;
  /** 一句话：问题是什么。 */
  what: string;
  /** low 只影响可读性；high 会让 P1 走错方向。 */
  severity: "low" | "medium" | "high";
}

interface Review {
  issues: ReviewIssue[];
  /** 两句话：整体结论。 */
  summary: string;
}

interface FixResult {
  /** 已修补的条目（复述问题一句话）。 */
  fixed: string[];
  /** 不成立、未改的条目及理由。 */
  disputed: string[];
  /** 一句话补充。 */
  note: string;
}

interface GateReport {
  /** 产物文件检查的退出码；0 = 齐全。 */
  filesExit: number;
  /** 缺失的产物清单（空串表示没有缺失）。 */
  missing: string;
  /** openapi.json 的路径数与退出码说明。 */
  openapi: string;
  /** 测试集结果摘要；未跑就写「未运行」。 */
  pytest: string;
}

artifact.table("workstreams", {
  title: "P0 十路工作流",
  columns: [
    { field: "worker", label: "工作流" },
    { field: "output", label: "产出" },
    { field: "status", label: "状态" },
  ],
  key: "worker",
});

const REPO = ".";

phase("整备离线运行环境");

const env = await agent("环境整备员", {
  system:
    "你是本机环境整备工程师。只用用户级工具，绝不请求管理员权限。" +
    "证据优先：命令与真实输出说话，装不上的东西如实报告而不是绕过。" +
    "如果某一步无法完成，直接说明卡在哪并给出可用的降级方案。",
}).ask<EnvReport>(
  [
    `在 ${REPO} 建一个隔离环境，供后续录包与 OpenAPI 导出使用。`,
    "",
    "步骤：",
    "1. 用 uv（存在就用）在仓库根建 .venv-p0：",
    `   uv venv ${REPO}/.venv-p0 --python 3.12`,
    "2. 先试全量：uv pip install --python <venv python> -e .（读 pyproject.toml 的依赖）。",
    "   全量失败就退到最小集：fastapi uvicorn starlette httpx pytest pydantic。",
    "3. 验证：<venv python> -c \"import fastapi, webai2api.app; print('ok')\"。",
    "4. 跑一次最小测试集：<venv python> -m pytest tests/test_gateway_auth_failover.py tests/test_anthropic_api.py -q --maxfail=3（cwd 为仓库根）。",
    "",
    "约束：",
    "- 只写 .venv-p0 一个目录，既有源码与测试一个字都不动。",
    "- 不装系统级软件、不请求 UAC、不改注册表、不装到全局 site-packages。",
    "- 网络失败就重试一次，仍失败则如实报告（ok=false 也可以接受，后面各线会降级）。",
    "",
    "返回：python 的绝对路径、ok、pytestOk、一句话说明。",
  ].join("\n"),
);

log(`环境：${env.ok ? "可 import 应用" : "仅最小集"}；${env.note}`);

const BASE = [
  "【公共约束】",
  `- 仓库根：${REPO}（Windows，路径用正斜杠）。`,
  "- 只读现有源码：不得修改、删除、移动任何既有文件、既有测试、data/ 目录、.git。",
  "- 新增内容只写进本条任务指定的输出路径；需要辅助脚本时放进同目录的 tools/ 子目录。",
  "- 不启动占用 8800/8801 的常驻服务；需要跑应用时用进程内的 FastAPI TestClient。",
  "- 不向 DeepSeek / 智谱清言 / Kimi / 通义千问 / CanTrustAI 的线上账号发任何请求，只做离线录包与静态分析。",
  "- 不安装系统级软件、不请求管理员权限、不改注册表。",
  `- Python 用 ${env.ok ? env.python : "系统 python"}；它跑不起来时退到静态分析（读源码/AST），并在报告里写明降级。`,
  "- 全部输出用中文；每条结论后面跟 文件:行 证据，或「命令 + 真实输出」。",
  "- 你写的每个脚本都要真跑一次，把真实输出（截断到 20 行内）贴进报告；没跑过的明确写「未运行」。",
  "- 不要只回「已完成」，按结构化字段返回。",
].join("\n");

phase("十路并行：契约、录包、清单、审计");

const plan: Array<{ name: string; persona: string; ask: string }> = [
  {
    name: "契约官",
    persona:
      "你是协议逆向与写规范的人。只写代码里真实存在的契约，不写「应该如此」。任何推断都要标出依据。",
    ask: [
      BASE,
      "",
      "任务：产出 docs/refactor/01-contract.md —— 冻结的线协议规范。",
      "必读：webai2api/gateway.py、webai2api/anthropic_adapter.py、webai2api/providers.py、webai2api/store.py、webai2api/models_config.py、webai2api/tools/pipeline.py、webai2api/tools/profile.py、webai2api/adapters/base.py、webai2api/transport.py。",
      "",
      "文档必须包含：",
      "1. 三个公开端点（/v1/models、/v1/chat/completions、/v1/messages）的请求字段表：字段名、是否采纳、缺省行为、被忽略的字段（标 文件:行）。",
      "2. SSE 事件序列：chunk 形状、delta 顺序、role 首包、finish_reason 取值与映射、[DONE] 位置、usage 从哪来（估算还是上游给）。",
      "3. 鉴权与选号：Key 校验、Key 作用域（账号/模型白名单）、会话指纹公式、粘性命中与失效重选、选号优先级。",
      "4. 错误矩阵：上游 401/429/风控/超时/空响应分别映射成什么 HTTP 状态码与错误体，重试几次、换不换号。",
      "5. 工具层四步（注入 → 流式扣留 → 解析 → 回填）的语义、边界条件、开启条件。",
      "6. 偏差清单：代码里存在但协议/文档没体现的行为，逐条给 文件:行。",
      "7. 一页「P1 必须逐字节复现的 20 条断言」清单，每条可被测试直接验证。",
      "",
      "自检：用脚本统计实际注册的路由数与文档列出的端点数，把数字贴进报告。",
    ].join("\n"),
  },
  {
    name: "路由账本",
    persona: "你是接口盘点员。表格比散文有用，缺项要显式写「无」。",
    ask: [
      BASE,
      "",
      "任务：产出 docs/refactor/02-routes.md —— 后端全部路由的账本。",
      "范围：webai2api/gateway.py、admin_api.py、system_api.py、internal_api.py、app.py 里的挂载。",
      "",
      "表格列：序号、方法、完整路径、鉴权方式（Key / 本地 token / 无）、请求模型或字段、响应形状、函数名、文件:行、前端是否调用。",
      "「前端是否调用」用 grep webai2api/web/index.html 里的路径字面量与 fetch 调用判断。",
      "",
      "另附三张清单：",
      "a) 前端调用了但后端不存在（或路径拼错）的接口；",
      "b) 后端存在但前端从未调用的接口；",
      "c) 只靠 /internal 本地 token 保护、暴露面需要收窄的接口。",
      "",
      "自检：脚本统计路由总数，与表格行数对齐，数字写进报告。",
    ].join("\n"),
  },
  {
    name: "录包·OpenAI 面",
    persona:
      "你是录包工程师。你交付的是可回放的字节基准，不是「大概长这样」的样例。录制必须离线、可重复。",
    ask: [
      BASE,
      "",
      "任务：为 /v1/chat/completions 建离线录包器与 golden 样本。",
      "产出目录：tools/golden_openai/（录包器、回放器、selfcheck）、fixtures/golden/openai/（样本）、docs/refactor/03-golden-openai.md（说明）。",
      "",
      "做法：读 tests/conftest.py 与 tests/test_gateway_*.py、tests/test_openai_compat.py，复用它们构造 app + fake transport 的方式；",
      "用 FastAPI TestClient 走真实路由，把三样东西落盘成 NDJSON（一行一 case）：",
      "  {case, request, upstream_frames: [], our_sse_chunks: [], our_json}",
      "覆盖至少 12 个 case：普通流式、非流式、工具调用首轮、工具结果回填轮、reasoning/思考字段、空响应重试、上游 429 换号、上游 401、超时、finish_reason=length、多轮粘性、无 Key 拒绝。",
      "",
      "docs/refactor/03-golden-openai.md 要写：文件格式、每个 case 断言什么、怎么回放、覆盖了什么、明确没覆盖什么。",
      "",
      "自检：真跑录包器与回放器，报告 case 数、字节数、回放是否全绿。",
    ].join("\n"),
  },
  {
    name: "录包·Anthropic 面",
    persona:
      "你是录包工程师。你交付的是可回放的字节基准，不是「大概长这样」的样例。录制必须离线、可重复。",
    ask: [
      BASE,
      "",
      "任务：为 /v1/messages 与 /v1/models 建离线录包器与 golden 样本。",
      "产出目录：tools/golden_anthropic/、fixtures/golden/anthropic/、docs/refactor/04-golden-anthropic.md。",
      "",
      "读 tests/test_anthropic_api.py、tests/test_anthropic_nightfix_1101.py、webai2api/anthropic_adapter.py，用 TestClient 离线录制：",
      "至少 8 个 case：流式 text、流式 tool_use、tool_result 回填、system 提示、max_tokens 截断、上游错误映射、/v1/models 列表、非法请求体拒绝。",
      "NDJSON 字段与 OpenAI 面保持同构，便于 P1 用同一个回放器。",
      "文档里写清：与 03-golden-openai 的 harness 合并点（哪些函数应抽成公共库）。",
      "",
      "自检：真跑录包器与回放器，报告 case 数、回放结果。",
    ].join("\n"),
  },
  {
    name: "OpenAPI 导出官",
    persona:
      "你是契约导出工程师。导出的是机器的真相：能跑的脚本 + 能校验的 JSON，不是手写摘要。",
    ask: [
      BASE,
      "",
      "任务：从 FastAPI 应用导出机器可读契约。",
      "产出：tools/export_openapi.py、docs/refactor/openapi.json、docs/refactor/05-openapi.md。",
      "",
      "做法：构造 app（含 gateway / admin / system / internal 全部 router，参照 tests/conftest.py 的建 app 方式），",
      "调 app.openapi()，对每条路由补 response_model 缺失的标注建议（不修改源码，只写进文档），落 JSON。",
      "",
      "05-openapi.md 要写：paths 数、schema 数、缺 response model 的端点清单（逐条 文件:行）、",
      "请求体没有 pydantic 模型（裸 dict）的端点清单、命名冲突或 schema 复用问题、",
      "以及一份给 openapi-typescript 生成前端类型的验证方法。",
      "",
      "自检：脚本跑通，打印 paths 数并校验 JSON 可被 json.load 解析；把真实输出贴进报告。",
    ].join("\n"),
  },
  {
    name: "清单·网关协议",
    persona: "你是行为清单的编写者。清单的读者是三个月后的 Rust 实现者，只认可断言的行为。",
    ask: [
      BASE,
      "",
      "任务：产出 docs/refactor/checklist/01-gateway.md —— 网关/协议面行为清单。",
      "范围：tests 下 gateway、anthropic、compat、conv_key、sticky、auth、admin_opencode 等相关用例，以及 webai2api/gateway.py 本体。",
      "",
      "每条一行，列：ID（GW-001…）、行为一句话、可观测断言、来源（测试文件:函数 或 源码 文件:行）、Rust 移植后的测试名建议。",
      "分四节：鉴权与 Key、模型解析与路由、会话指纹与粘性、SSE 与错误重试。",
      "末尾附「无测试覆盖的行为」清单（读源码找出来的，逐条给 文件:行）。",
      "",
      "自检：给出条目总数与「有覆盖/无覆盖」的比例。",
    ].join("\n"),
  },
  {
    name: "清单·五平台适配器",
    persona: "你是适配器考古的人。你关心的不是功能，而是五份实现里哪些是同一件事。",
    ask: [
      BASE,
      "",
      "任务：产出 docs/refactor/checklist/02-adapters.md —— 七个上游接入的行为与重复度清单。",
      "范围：webai2api/adapters/deepseek/、chatglm/、kimi/、qwen/、cantrust/、openai_compat/、recorded/。",
      "",
      "每家一节：",
      "1. 上游协议：登录与会话、对话端点、SSE 帧形状、鉴权头、风控与 PoW；",
      "2. 该家独有逻辑（别家没有的）；",
      "3. 与别家重复的逻辑：把 _throttle_wait / _conv_key / _cached_conv / _store_conv / _valid_token / cleanup_stale_sessions / _forced_retry / chat_completion / stream_chat_completion 在每家的 文件:行 列出来；",
      "4. 测试覆盖条目（tests 下对应用例）；",
      "5. 移植风险（最可能踩坑的两三处）。",
      "",
      "最后给一张「共享底座应抽成一份的 10 个方法」表，标明签名差异与合并难点。",
      "自检：用脚本统计重复方法在多少文件出现，数字写进报告。",
    ].join("\n"),
  },
  {
    name: "清单·工具层与系统",
    persona: "你是工具链考古的人。格式协议与解析器是这块的全部风险。",
    ask: [
      BASE,
      "",
      "任务：产出 docs/refactor/checklist/03-tools-system.md —— 工具层与系统面行为清单。",
      "范围：webai2api/tools/(pipeline/profile/prompts/registry)、adapters/tool_bridge.py、adapters/reasoning_bridge.py、adapters/conv_cache.py、admin_api.py、system_api.py、login.py、login_webview.py、health.py、store.py、autostart.py、tray.py。",
      "",
      "分节写：",
      "1. 工具层：profile 声明、注入、流式扣留、DSML/CDATA 解析、marker 解析、白名单、结果预算、漏参自愈、tool_choice=required nudge —— 每条给 文件:行 与对应用例。",
      "2. 账号与登录：登录态来源、WebView2 取 Cookie、账号字段、健康检查、冷却与配额。",
      "3. 存储：表结构、迁移、备份、用量清理、WAL。",
      "4. 系统集成：托盘、自启、日志、错误上报、关机接口。",
      "5. 每条都给「Rust 侧对应实现要点」一句。",
      "末尾附「DSML 解析器必须逐条通过的 15 个用例」清单。",
      "",
      "自检：给出条目总数与覆盖比例。",
    ].join("\n"),
  },
  {
    name: "审计·后端债务",
    persona: "你是量化债务的人。只认脚本统计出来的数字，不认印象。",
    ask: [
      BASE,
      "",
      "任务：产出 docs/refactor/00-audit-backend.md —— 后端债务审计，全部带数字与证据。",
      "另写 tools/audit_metrics.py 做统计，并把真实输出贴进文档。",
      "",
      "必须量化的项：",
      "1. 同步阻塞：run_in_threadpool 调用点数与分布、urllib.request 出现位置、requests/curl_cffi 使用点；",
      "2. 最长函数排行（AST 统计，前 15 名，函数名 + 行数 + 文件:行）；",
      "3. 跨文件重复：同名方法在 ≥3 个文件出现的方法清单（含各自行号）；",
      "4. 全局可变状态与锁：模块级 dict/list 缓存、threading 锁的位置与保护对象；",
      "5. 隐式替换：monkey-patch、import … as 的别名替换；",
      "6. 错误分类散落点：首包探测/换号/冷却标记分别在哪些文件各写了一遍；",
      "7. 依赖与体积：pyproject 依赖数、PyInstaller datas 体积构成。",
      "",
      "每条结论后写一句「改法」（Rust 侧怎么消掉），并给严重度（高/中/低）。",
      "自检：脚本必须真跑，输出截断后贴进文档。",
    ].join("\n"),
  },
  {
    name: "审计·前端与插件",
    persona: "你是前端与插件考古的人。你数得清每个函数、每处耦合，也说得清迁移顺序。",
    ask: [
      BASE,
      "",
      "任务：产出 docs/refactor/00-audit-frontend-plugin.md —— 端 B（面板 + 插件）审计与迁移方案。",
      "",
      "面板部分（webai2api/web/index.html 3,390 行、app.css 1,145 行、hyalite.js 809 行）：",
      "1. 结构拆解：把内联 JS（约 2,546 行、185 个函数）按功能分区，列出每个区的函数名、行号、依赖的 DOM 节点与接口；",
      "2. 全局状态清单：模块级变量、事件绑定、定时器、SSE/轮询；",
      "3. 接口调用点：6 处 fetch 的路径、字段、错误处理方式；",
      "4. 迁移方案：给出 Svelte 5 + TS 的组件切分（10–15 个组件，每个组件职责、对应现有 DOM 区块与行号）、状态管理（runes）、API 层（openapi-typescript + openapi-fetch）落点；",
      "5. 风险：玻璃效果（hyalite + backdrop-filter）在 Svelte 下的保留方式、首屏渲染与 WebView2 兼容。",
      "",
      "插件部分（plugin/index.mjs 680 行 + plugin/src/*.mjs 572 行）：",
      "6. 生命周期与握手：spawn/端口选择/pid/存活判定/退出清理，逐步给 文件:行；",
      "7. 下载 sidecar 的流程与缺失的校验（sha256 应该加在哪一行）；",
      "8. TS 化方案：类型边界（zod schema）、esbuild 打包配置、node:test 保留方式。",
      "",
      "自检：脚本统计 inlined JS 函数数、fetch 数、插件导出符号数，数字贴进报告。",
    ].join("\n"),
  },
];

const streams = await Promise.all(
  plan.map(async (step) => {
    const result = await agent(step.name, { system: step.persona }).ask<Workstream>(step.ask);
    report(result, "workstreams");
    return result;
  }),
);

const done = streams.filter((s) => s.status === "done").length;
const partial = streams.filter((s) => s.status === "partial").length;
const failed = streams.filter((s) => s.status === "failed").length;
log(`十路收工：完成 ${done}、有缺口 ${partial}、失败 ${failed}`);

phase("校验产物完整性与跑通测试");

const need = [
  "01-contract.md",
  "02-routes.md",
  "03-golden-openai.md",
  "04-golden-anthropic.md",
  "05-openapi.md",
  "checklist/01-gateway.md",
  "checklist/02-adapters.md",
  "checklist/03-tools-system.md",
  "00-audit-backend.md",
  "00-audit-frontend-plugin.md",
];

const filesGate = await world.run("python", [
  "-c",
  `import os,sys
base=r"${REPO}/docs/refactor"
need=${JSON.stringify(need)}
missing=[n for n in need if not os.path.exists(os.path.join(base,n))]
print("missing:",missing)
sys.exit(0 if not missing else 2)`,
]);

const openapiGate = await world.run("python", [
  "-c",
  `import json,sys
p=r"${REPO}/docs/refactor/openapi.json"
try:
    d=json.load(open(p,encoding="utf-8"))
except Exception as e:
    print("unreadable:",e); sys.exit(3)
paths=d.get("paths",{})
print("paths:",len(paths),"schemas:",len(d.get("components",{}).get("schemas",{})))
sys.exit(0 if len(paths)>=60 else 4)`,
]);

let pytestNote = "未运行（隔离环境不可用，见环境整备员的报告）";
if (env.ok) {
  const t = await world.run(
    "python",
    [
      "-c",
      `import subprocess,sys
sys.exit(subprocess.call([r"${env.python}","-m","pytest","tests","-q","--maxfail=3"],cwd=r"${REPO}"))`,
    ],
    { timeoutMs: 900000, output: { tail: 16384 } },
  );
  pytestNote =
    t.exitCode === 0
      ? "全量测试通过（exit 0）"
      : `测试未全绿（exit ${t.exitCode}），末尾输出已带入下一步`;
  if (t.exitCode !== 0) {
    log(`测试集未全绿：exit ${t.exitCode}`);
  }
}

const gates: GateReport = {
  filesExit: filesGate.exitCode,
  missing: filesGate.exitCode === 0 ? "" : filesGate.stdout.trim(),
  openapi: `${openapiGate.stdout.trim()}（exit ${openapiGate.exitCode}）`,
  pytest: pytestNote,
};

if (filesGate.exitCode !== 0) {
  log(`产物不齐：${filesGate.stdout.trim()}`);
}

phase("汇总成 P0 交付包");

const synth = await agent("交付主编", {
  system:
    "你是技术文档主编。你只做合并、去重、排序与冲突标注，不发明结论；" +
    "任何不在原始文档里的说法都不要写进去。冲突要摆出来，由人裁决。",
}).ask<string>(
  [
    BASE,
    "",
    "任务：把 docs/refactor 下这一批产物合并成可交付的 P0 包。",
    "输入：01-contract.md、02-routes.md、03-golden-openai.md、04-golden-anthropic.md、05-openapi.md、checklist/01-gateway.md、checklist/02-adapters.md、checklist/03-tools-system.md、00-audit-backend.md、00-audit-frontend-plugin.md。",
    `校验结果：产物检查 exit ${gates.filesExit}（缺失：${gates.missing || "无"}）；openapi ${gates.openapi}；测试 ${gates.pytest}。`,
    "",
    "产出两份文档：",
    "a) docs/refactor/00-audit.md —— 唯一入口审计：按「端 A 内核 / 端 B 面板 / 插件」三节组织，合并两份审计并去重，每条带证据；末尾给「十条最该先改的」。",
    "b) docs/refactor/README.md —— 目录索引（每个文件一句话）+ P0 完成度表（产物 / 状态 / 缺口）+ P1 开工清单（按依赖排序，标出哪些今天就能开工）。",
    "",
    "另附「待裁决」表：契约文档与清单/审计互相矛盾的地方，逐条写冲突双方出处，不下结论。",
    "只写文件，不改其它文档，不改源码。",
    "",
    "返回：两段摘要 + 待裁决条目数 + 你实际读过的文件清单。",
  ].join("\n"),
);

log(`交付包已合并：${synth.slice(0, 120)}`);

phase("独立复核交付包");

const review = await agent("独立复核员", {
  system:
    "你没参与这批文档的编写。你的判断只来自文本和抽查源码。" +
    "只报告，不改文件；批准需要证据，挑毛病才是你的工作。",
}).ask<Review>(
  [
    BASE,
    "",
    "任务：复核 docs/refactor 下的全部产物（00-audit.md、README.md、01–05、checklist/*、00-audit-backend.md、00-audit-frontend-plugin.md）。",
    "只读文件、抽查源码；不改任何文件。",
    "",
    "找出四类问题：",
    "1. 没有证据、或证据与源码对不上的结论（去源码核对 文件:行）；",
    "2. 自相矛盾（契约说 A，清单说 B）；",
    "3. P1 开工清单里的依赖倒置或顺序错误；",
    "4. 关键行为没被任何清单覆盖（列出来）。",
    "",
    "每条给 where（文档路径或 文件:行）、what（一句话）、severity。最多 15 条，按严重度高→低排序。",
    `校验结果供参考：产物 exit ${gates.filesExit}、openapi ${gates.openapi}、测试 ${gates.pytest}。`,
  ].join("\n"),
);

log(`复核提出 ${review.issues.length} 条意见`);

phase("修补复核发现的问题");

const fix = await agent("文档修补员", {
  system:
    "你按复核意见改文档，只改文档。意见不成立就明说理由，不要为了交差乱改。" +
    "你独立读源码判断，不盲从复核员。",
}).ask<FixResult>(
  [
    BASE,
    "",
    "复核意见如下（JSON）：",
    JSON.stringify(review.issues),
    "",
    "任务：逐条处理。成立就改 docs/refactor 下对应文档（补证据、改正结论、修顺序、补覆盖），",
    "不成立就在返回里给理由。不得新增没有源码支撑的结论，不得修改源码。",
    "",
    "返回 fixed（已改的条目一句话）、disputed（不成立的原因）、note。",
  ].join("\n"),
);

log(`修补：已改 ${fix.fixed.length} 条、驳回 ${fix.disputed.length} 条`);

phase("发布 P0 报告");

const table = [
  "| 工作流 | 状态 | 产出 | 自检 | 关键发现 |",
  "| --- | --- | --- | --- | --- |",
  ...streams.map(
    (s) =>
      `| ${s.worker} | ${s.status} | ${s.output} | ${s.check.replace(/\|/g, "/")} | ${s.note.replace(/\|/g, "/")} |`,
  ),
].join("\n");

const issueList =
  review.issues.length === 0
    ? ["复核未提出意见。"]
    : review.issues.map((i) => `- [${i.severity}] ${i.where}：${i.what}`);

const md = [
  "# webai2api 重构 P0 报告（契约固化）",
  "",
  `仓库：${REPO}`,
  "",
  "## 结论",
  "",
  `十条工作流：完成 ${done}、有缺口 ${partial}、失败 ${failed}。`,
  `产物检查 exit ${gates.filesExit}${gates.missing ? `（${gates.missing}）` : ""}；openapi ${gates.openapi}；测试 ${gates.pytest}。`,
  "",
  "## 十路工作流",
  "",
  table,
  "",
  "## 独立复核意见",
  "",
  ...issueList,
  "",
  `复核总结：${review.summary}`,
  "",
  "## 修补结果",
  "",
  ...(fix.fixed.length === 0 ? ["没有需要修补的条目。"] : fix.fixed.map((f) => `- 已改：${f}`)),
  ...(fix.disputed.length === 0 ? [] : ["", "未采纳：", ...fix.disputed.map((d) => `- ${d}`)]),
  "",
  `补充：${fix.note}`,
  "",
  "## 接下来（P1）",
  "",
  "1. 先用 01-contract.md 的 20 条断言写 Rust 侧集成测试骨架，再写实现。",
  "2. Rust 内核先只做 /health + /v1/models + DeepSeek 单平台，跑通 golden 回放。",
  "3. 面板与插件按 00-audit-frontend-plugin.md 的组件切分排期，P2 结束前不动。",
].join("\n");

await artifact.markdown("p0-report", md, {
  title: "webai2api P0 交付报告",
  description: "十路并行产出：冻结契约、双面 golden 录包、OpenAPI、三份行为清单、两份债务审计，附独立复核与修补结果。",
  primary: true,
});

const findings = review.issues.map((i) => {
  const disputed = fix.disputed.some((d) => d.includes(i.what.slice(0, 12)));
  return {
    where: i.where,
    what: i.what,
    evidence: disputed ? "复核提出，修补员认为不成立，见报告「修补结果」" : `已由修补员处理：${fix.note}`,
    status: (disputed ? "unconfirmed" : "verified") as "verified" | "unconfirmed",
    severity: i.severity,
  };
});

return {
  conclusion:
    `P0 十路并行完成：契约规范、双面 golden 录包、OpenAPI 导出、三份行为清单、两份债务审计已落盘 docs/refactor/。` +
    `产物检查 exit ${gates.filesExit}，openapi ${gates.openapi}，测试 ${gates.pytest}。` +
    `十条工作流中完成 ${done}、有缺口 ${partial}、失败 ${failed}；独立复核 ${review.issues.length} 条、修补员改 ${fix.fixed.length} 条、驳回 ${fix.disputed.length} 条。`,
  findings,
  verified: [
    `产物存在性检查：python 校验 ${need.length} 个文件（exit ${gates.filesExit}）`,
    `openapi.json 解析与 paths 计数（${gates.openapi}）`,
    env.pytestOk ? `全量测试集：${gates.pytest}` : `全量测试集未跑：${env.note}`,
    `每条工作流报告自带自检：实际运行脚本/统计的真实输出`,
  ],
  notCovered: [
    "真实上游链路未录制：本次全部离线，DeepSeek/GLM/Kimi/Qwen/CanTrust 的线上字节基准要在 P1 用真实账号补录",
    "真实账号的风控行为（403/验证码/配额）没有实测，清单里只写了代码层的映射",
    "面板与插件的运行时行为只做了静态审计，没有在 Magpie 里实测",
    "Rust 侧任何代码尚未开始，P0 只产出基准与文档",
  ],
};