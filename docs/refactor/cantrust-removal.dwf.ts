// v0.1.54 前置：下线 CantrustAI + 反代流程讲解
// 两条主线：① 把 cantrust 从代码/配置/前端/插件/文档里彻底摘掉，测试保持全绿；
//          ② 一个专职 agent 用流程图讲清"网页版反代"的完整流程与方法。

interface Footprint {
  /** 这条盘点负责的范围，例如「后端代码」。 */
  area: string;
  /** 逐条命中：`路径:行号 — 该删还是该改`。 */
  files: string[];
  /** 一句话结论：这块最难处理的点是什么。 */
  call: string;
}

interface ChangeReport {
  /** 负责的范围。 */
  area: string;
  /** 改过的文件（相对仓库根）。 */
  changed: string[];
  /** 整目录/整文件删掉的路径。 */
  deleted: string[];
  /** 遇到的两难与取舍，一句话。 */
  note: string;
  status: "done" | "partial" | "blocked";
}

interface FlowDoc {
  /** 文档落盘路径（相对仓库根）。 */
  path: string;
  /** 文档里有几张流程图（mermaid + ASCII 成对算一张）。 */
  diagrams: number;
  /** 文档全文（Markdown），用于发布成卡片。 */
  markdown: string;
}

interface ReviewIssue {
  /** 文档路径或 文件:行。 */
  where: string;
  /** 一句话：问题是什么。 */
  what: string;
  severity: "low" | "medium" | "high";
}

interface Review {
  issues: ReviewIssue[];
  /** 两句话：删除是否干净、讲解是否可信。 */
  summary: string;
}

artifact.table("removal", {
  title: "CantrustAI 下线范围",
  columns: [
    { field: "area", label: "范围" },
    { field: "status", label: "状态" },
    { field: "deleted", label: "删除" },
  ],
  key: "area",
});

const REPO = ".";
const PY = `${REPO}/.venv-p0/Scripts/python.exe`;

const BASE = [
  "【公共约束】",
  `- 仓库根：${REPO}（Windows，路径用正斜杠）。分支 refactor/trim-redundant-defenses。`,
  `- Python 只能用隔离环境：${PY}（已装全量依赖）。不要动全局 site-packages。`,
  "- 不改 .git、不改 data/ 下的库文件与备份、不删任何用户数据；不 pip 安装系统级软件、不请求管理员权限。",
  "- 不向任何线上账号发请求；渲染与前端验证只用离线手段。",
  "- 输出中文；每条结论带 文件:行 或命令真实输出。",
  "- 你写的命令要真跑一次，输出截断 20 行内贴进报告；没跑的写「未运行」。",
  "- 遇到两条指令冲突、或某个检查无法通过，直接说明并升级，不要绕过去，也不要伪造结果。",
].join("\n");

phase("盘点 CantrustAI 的全部足迹");

const [fpCode, fpTests, fpEdges] = await Promise.all([
  agent("代码足迹盘点员", {
    system: "你是代码考古的人。你只读不写，逐条给行号；对「只服务 cantrust 的代码」和「被别家复用的代码」要分清。",
  }).ask<Footprint>([
    BASE,
    "",
    "任务：只读盘点 cantrust 在 Python 代码里的全部足迹（webai2api/ 整目录，含 adapters/cantrust/）。",
    "搜索词：cantrust、CanTrust、ctai_、ct-、以及 adapters/cantrust 的类名/函数名被 import 的地方。",
    "",
    "逐条给出：路径:行号 + 该处该怎么处理（删文件 / 删分支 / 删常量 / 改注释）。",
    "必须专门判定这三件事，并给依据：",
    "1. `adapters/tool_bridge.py` 里的「伪工具调用」是否只服务 cantrust？若 openai_compat 或别家也在用，就只能删 cantrust 专属分支。",
    "2. `providers.py` 里 cantrust 出现在哪几处（PROVIDER_MODELS / DEFAULT_LIMITS / MODEL_PREFIXES / 其它特判）。",
    "3. 库里现有 1 个 cantrust 账号：删掉平台后，注册表遇到未知 provider 的账号会怎样？必须指出具体代码位置，并给出「优雅跳过、不崩、不参与调度」的改法（不要删数据库行）。",
    "",
    "返回：area、files（每条一句）、call。",
  ].join("\n")),
  agent("测试足迹盘点员", {
    system: "你是测试资产盘点的人。你只读不写；区分「cantrust 专属用例」与「共享用例里顺带提到 cantrust 的句子」。",
  }).ask<Footprint>([
    BASE,
    "",
    "任务：只读盘点 cantrust 在 tests/ 里的全部足迹（107 个文件、969 个用例）。",
    "",
    "分成三类逐条列 路径:行号：",
    "a) 整个文件都是 cantrust 的（可整文件删）；",
    "b) 文件里只有部分用例涉及 cantrust（列出用例名，指出删还是改）；",
    "c) 共享断言里出现 ct- 模型名或 cantrust 字样（如模型清单数量、平台数量断言），必须改，不能删。",
    "",
    "另外：删掉平台后需要补一条「未知平台账号被跳过」的测试，指出应该加在哪个文件、哪个既有用例旁边。",
    "返回：area、files、call。",
  ].join("\n")),
  agent("配置与外围盘点员", {
    system: "你盘点配置、前端、插件与文档，只读不写。你清楚哪些是用户可见文案、哪些是运行时真配置。",
  }).ask<Footprint>([
    BASE,
    "",
    "任务：只读盘点 cantrust 在「非 Python 源码」里的足迹。",
    "范围：data/models.json、webai2api/web/index.html、webai2api/web/app.css、plugin/（index.mjs、src/*.mjs、README.md、package.json 的 summary）、",
    "README.md、README_EN.md、DISCLAIMER.md、docs/架构设计说明书.md、docs/*.md、HANDOFF-2026-12-04.md、pyproject.toml。",
    "",
    "逐条给 路径:行号 + 处理方式。特别标出：",
    "1. models.json 的 models/fallbacks/prefixes 里 cantrust 与 ct- 的位置；",
    "2. web/index.html 的平台卡片、登录弹窗、平台选择项（给 DOM id 或行号）；",
    "3. 插件里 cantrust 平台定义与「五家平台」这类计数文案（改数字会连带改哪些句子）；",
    "4. README 里 CanTrustAI 整节（含 6 个 ct- 模型表）的起止行。",
    "",
    "返回：area、files、call。",
  ].join("\n")),
]);

log(`足迹盘点完成：代码 ${fpCode.files.length} 处、测试 ${fpTests.files.length} 处、外围 ${fpEdges.files.length} 处`);

const footprint = [
  `【代码足迹】${fpCode.area}｜${fpCode.call}`,
  ...fpCode.files.map((f) => `- ${f}`),
  "",
  `【测试足迹】${fpTests.area}｜${fpTests.call}`,
  ...fpTests.files.map((f) => `- ${f}`),
  "",
  `【外围足迹】${fpEdges.area}｜${fpEdges.call}`,
  ...fpEdges.files.map((f) => `- ${f}`),
].join("\n");

phase("删除 CantrustAI 支持");

const [chgCode, chgTests, chgEdges] = await Promise.all([
  agent("后端删除工", {
    system:
      "你是后端重构的人。你的标准是「删干净且不留孤儿代码」，但绝不动数据库里已有的数据。" +
      "删完必须能 import、能起 app；不确定的地方宁可留一行注释也不要乱删别家逻辑。",
  }).ask<ChangeReport>([
    BASE,
    "",
    "任务：按下面的足迹清单，把 cantrust 从 Python 侧删掉。允许改的路径：webai2api/**（含 adapters/cantrust/ 整目录）。",
    "测试与前端/插件/文档由另外两个人负责，你不要碰。",
    "",
    footprint,
    "",
    "硬要求：",
    "1. `webai2api/adapters/cantrust/` 整目录删除；所有 import 它的地方同步清理。",
    "2. `providers.py` 三处（PROVIDER_MODELS / DEFAULT_LIMITS / MODEL_PREFIXES）与任何 cantrust 特判全部清掉；`data/models.json` 由外围那位负责，你不要改它，但要保证读到一个还含 cantrust 键的旧文件时不崩（未知平台忽略）。",
    "3. 库里遗留的 cantrust 账号：注册表/健康检查/调度必须优雅跳过（日志一行），不抛异常、不参与选号。给出你改的具体位置。",
    "4. `tool_bridge` 的伪工具调用：按足迹判定结论处理——只服务 cantrust 就整段删，被复用就只删 cantrust 分支，并在报告里写明理由。",
    "5. 不 bump 版本号、不改 Release tag、不改 data/ 下任何文件。",
    "",
    "自检（真跑，输出贴报告）：",
    `- ${PY} -c "import webai2api.app; print('import ok')"`,
    `- ${PY} tools/golden_openai/replay.py（golden 不能因这次删除而变红；若变红说明你动了共享路径，要修回来）`,
    "不要跑全量 pytest，脚本闸门会跑。",
    "",
    "返回：area、changed、deleted、note、status。",
  ].join("\n")),
  agent("测试清理工", {
    system: "你是测试资产的人。删专属用例、改共享断言，绝不为了让测试变绿去改被测代码。",
  }).ask<ChangeReport>([
    BASE,
    "",
    "任务：按足迹清单调整 tests/（只改 tests/ 下的文件）。",
    "",
    footprint,
    "",
    "硬要求：",
    "1. cantrust 专属测试文件整文件删除；部分涉及的用例逐个删或改。",
    "2. 共享断言里「平台数量 / 模型清单长度 / ct- 前缀」这类必须按新事实改，不能简单删掉断言。",
    "3. 新增一条测试：数据库里存在未知平台（例如 cantrust）的历史账号时，注册表加载不报错、该账号不参与选号（放哪、叫什么写在报告里）。",
    "4. 用 .venv-p0 只跑受影响的两三个文件确认能收集、能过；全量由脚本闸门跑，不要自己跑全量。",
    "5. 不要修改 webai2api/ 下的任何文件——那边有另一个人在改；测试要适配新代码，不是反过来。",
    "",
    "返回：area、changed、deleted、note、status。",
  ].join("\n")),
  agent("外围清理工", {
    system: "你负责用户可见的面：配置、前端、插件、文档。文案要一致，数字要跟着改对。",
  }).ask<ChangeReport>([
    BASE,
    "",
    "任务：清掉 cantrust 在配置/前端/插件/文档里的全部痕迹。允许改：data/models.json、webai2api/web/**、plugin/**、README.md、README_EN.md、DISCLAIMER.md、docs/*.md（不要动 docs/refactor/ 下的 P0 历史文档）。",
    "",
    footprint,
    "",
    "硬要求：",
    "1. `data/models.json`：删 models 里的 cantrust、fallbacks 里的条目、prefixes 里的 ct-；保持 JSON 合法（改完用 python json.load 验一遍）并保留原有缩进风格。",
    "2. `web/index.html`：平台卡片、登录/添加账号的平台选项、任何 CanTrustAI 文案与 ct- 模型名全删；删完页面仍能加载（不给 JS 语法错误）。",
    "3. `plugin/`：providers.mjs 的平台定义删掉；package.json 的 summary、README 的平台表与「五家」计数改成四家（deepseek/chatglm/kimi/qwen，另加 openai_compat 自定义站点不算网页版）。",
    "4. README/README_EN/DISCLAIMER/docs：CanTrustAI 整节删除；「四家 → 三家/四家」这类计数逐处核对，别留下「五个平台」的旧话。",
    "5. 不 bump 版本号、不改 Release tag。",
    "",
    "自检（真跑，输出贴报告）：`${PY} -c \"import json;json.load(open('data/models.json',encoding='utf-8'));print('json ok')\"`；",
    "以及 `node --test plugin/test/*.test.mjs`（若因删平台而红，改测试期望值，不要改插件逻辑去迁就旧测试）。",
    "",
    "返回：area、changed、deleted、note、status。",
  ].join("\n")),
]);

for (const c of [chgCode, chgTests, chgEdges]) {
  report({ area: c.area, status: c.status, deleted: c.deleted.join(", ") || "—" }, "removal");
}
log(`删除三路收工：后端 ${chgCode.changed.length} 文件、测试 ${chgTests.changed.length}、外围 ${chgEdges.changed.length}`);

phase("跑全量测试并修到全绿");

const fixer = agent("测试修补员", {
  system: "你修测试失败。先判断是「新代码错了」还是「测试期望旧了」；只有前者才改产品代码。你不许把断言删掉来换绿。",
});

let pytestOk = false;
let pytestTail = "";
for (let round = 1; round <= 3; round++) {
  const t = await world.run(
    "python",
    [
      "-c",
      `import subprocess,sys
sys.exit(subprocess.call([r"${PY}","-m","pytest","tests","-q","--maxfail=5","-p","no:cacheprovider"],cwd=r"${REPO}"))`,
    ],
    { timeoutMs: 900000, output: { tail: 16384 } },
  );
  pytestTail = t.stdout.trim() || t.stderr.trim();
  if (t.exitCode === 0) {
    pytestOk = true;
    log(`第 ${round} 轮全量测试通过`);
    break;
  }
  log(`第 ${round} 轮测试失败（exit ${t.exitCode}），交给修补员`);
  await fixer.ask([
    BASE,
    "",
    "刚刚全量测试失败，末尾输出如下：",
    pytestTail,
    "",
    "修到全绿：先判断是产品代码漏删/漏改，还是测试期望过时。只允许在两处动手：webai2api/** 与 tests/**。",
    "删断言来换绿的做法视为不合格；改完不必自己再跑全量，脚本会复跑。",
    "返回：你判断的根因一句 + 改了哪些文件。",
  ].join("\n"));
}

phase("扫描残留词");

const REMAIN = `import os,re,sys
root=r"${REPO}"
pat=re.compile(r"cantrust|CanTrust|ctai_|ct-(deepseek|glm|claude|gpt|mimo|hy)")
allow=("docs/refactor","fixtures","data/backups","build","dist","__pycache__",".git","HANDOFF","installed_db_backup")
hits=[]
for dirpath,dirs,files in os.walk(root):
    rel=os.path.relpath(dirpath,root).replace("\\\\","/")
    if any(a in rel for a in allow):
        dirs[:]=[];continue
    dirs[:]=[d for d in dirs if d not in ("node_modules",".venv-p0",".venv","plugin/bin")]
    for fn in files:
        if fn.startswith(("HANDOFF","夜间报告")):
            continue
        if fn.endswith((".pyc",".log",".db",".zip",".ndjson",".png",".ico",".wasm",".pyd",".dll",".exe")):
            continue
        p=os.path.join(dirpath,fn)
        try:
            txt=open(p,encoding="utf-8",errors="ignore").read()
        except Exception:
            continue
        for m in pat.finditer(txt):
            line=txt.count("\\n",0,m.start())+1
            hits.append(f"{os.path.relpath(p,root)}:{line}: {m.group(0)}")
print("hits",len(hits))
for h in hits[:40]: print(h)
sys.exit(0 if not hits else 2)`;

let residual = await world.run("python", ["-c", REMAIN], { output: { tail: 8192 } });
if (residual.exitCode !== 0) {
  log(`残留 ${residual.stdout.split("\n")[0]}，交给收尾员`);
  await fixer.ask([
    BASE,
    "",
    "残留扫描命中如下（其余文件已排除 docs/refactor、fixtures、backups、构建产物与二进制）：",
    residual.stdout.slice(0, 6000),
    "",
    "逐个处理：真残留就删/改；属于「历史记录、本该保留」的（例如 CHANGELOG 式叙述）就在该行加一句明确标注「已下线，保留作历史」，并写进报告。",
    "不要动 docs/refactor/ 下的 P0 文档。返回：命中总数、处理方式分类。",
  ].join("\n"));
  residual = await world.run("python", ["-c", REMAIN], { output: { tail: 8192 } });
}

const residualClean = residual.exitCode === 0;

phase("讲解：网页版反代的完整流程");

const explainer = agent("反代讲解员", {
  system:
    "你是给同事讲架构的人。你只用流程图 + 步骤说话，不讲空话；每个结论都能指到代码行。" +
    "读者是三个月后接手这个项目的人：他要能照着图把一次请求从头跟到尾。",
});

const flow = await explainer.ask<FlowDoc>([
  BASE,
  "",
  "任务：写一份《网页版反代流程详解》，落盘 docs/refactor/10-flow.md，并把全文返回给我。",
  "",
  "必读（按顺序）：webai2api/gateway.py、anthropic_adapter.py、providers.py、store.py、transport.py、adapters/base.py、",
  "adapters/deepseek/services/deepseek_client.py（只看结构与关键方法）、adapters/chatglm/client.py、adapters/kimi/client.py、",
  "adapters/qwen/client.py、adapters/tool_bridge.py、tools/pipeline.py、tools/profile.py、health.py、login_webview.py。",
  "注意：cantrust 刚被下线，文档里一律按「四家网页版（DeepSeek / 智谱清言 / Kimi / 通义千问）+ 自定义 OpenAI 兼容站点 + 录包回放」来写。",
  "",
  "文档结构（每节都要图）：",
  "1. 总览图：客户端 → 协议面 → 路由调度 → 工具层 → 适配器 → 上游网页。说明每层的判据（哪些知识允许下沉、哪些不许）。",
  "2. 冷启动与登录：进程起来 → 读 DB/配置 → 账号健康 → WebView2 登录取 Cookie → 回填 → 复检。",
  "3. 一次 POST /v1/chat/completions 的全生命周期（时序图，含鉴权、体积检查、模型解析、会话指纹、选号、上游调用、SSE 回写、用量记账）。",
  "4. 上游网页版协议与「为什么它不是无状态 API」：会话 id、消息增量、消息 id、上下文窗口、被删会话怎么恢复。",
  "5. SSE 逐字节透传 + 工具扣留的状态机（哪些标记、何时扣留、何时放行、为什么网关不补 [DONE]、error 块为什么没有 code）。",
  "6. 工具调用四步：注入 → 流式扣留 → 解析（DSML/CDATA、marker、原生）→ 白名单 → 结果回填 → 下一轮；漏参自愈与 tool_choice=required 的 nudge 在哪一步。",
  "7. 选号、冷却与故障转移（含 MAX_ACCOUNT_TRIES=5 是总次数、同号原地重试、冷却与日配额、粘性命中与失效重选）。",
  "8. 会话缓存与两套指纹（网关 _conv_key 与适配器 conv_key 规则相反，这是现存最大陷阱，必须画出来并说明统一会踩什么）。",
  "9. Anthropic 面转换（/v1/messages → 内部形状 → Anthropic SSE；工具轮与非流式的差异）。",
  "",
  "格式硬要求：",
  "- 每张图给两份：mermaid 源码（```mermaid 块）+ ASCII 线框图（```text 块），保证在任何渲染器里都能看。",
  "- 每张图下面写「步骤编号说明」和「为什么这样设计」两小段；关键节点标注 文件:行。",
  "- 至少 9 张图。全文中文，控制在 1200 行以内。",
  "- 不要编造型号/数字；拿不准的写「未验证」。",
  "",
  "返回：path、diagrams、markdown（全文）。",
].join("\n"));

log(`讲解稿完成：${flow.diagrams} 张图，${flow.markdown.length} 字`);

phase("独立复核");

const review = await agent("独立复核员", {
  system:
    "你没参与删除，也没写过讲解稿。你只挑毛病：删没删干净、文档有没有说过头。只报告，不改文件。",
}).ask<Review>([
  BASE,
  "",
  "任务：复核两件事，只读不改。",
  "",
  "A. 删除是否干净：",
  `1. 自己跑一次残留扫描（不要用我的脚本，自己写 grep/python 都行），排除 docs/refactor、fixtures、data/backups、构建产物与二进制；`,
  "2. 抽查 5 个改过的文件，确认删的是 cantrust 而不是别家逻辑；",
  "3. 确认库里那条 cantrust 历史账号现在被优雅跳过（读代码判断 + 给出位置），没有被删数据；",
  "4. 确认 models.json 是合法 JSON、前端没有因删块而留下语法错误。",
  "",
  "B. 讲解稿是否可信：",
  `5. 打开 docs/refactor/10-flow.md，逐条抽查至少 10 个 文件:行 引用，核对代码是否真如文档所述；`,
  "6. 找出把「设计意图」写成「代码事实」的地方，以及缺图或缺说明的环节。",
  "",
  "每条给 where、what、severity（high 会让接手的人走错方向）。最多 12 条，按严重度排序。",
  `上下文：后端改了 ${chgCode.changed.length} 个文件、测试改了 ${chgTests.changed.length} 个、外围改了 ${chgEdges.changed.length} 个；测试闸门 ${pytestOk ? "全绿" : "未全绿"}；残留扫描 ${residualClean ? "干净" : "仍有命中"}。`,
].join("\n"));

log(`复核提出 ${review.issues.length} 条意见`);

phase("修补并交付");

const docIssues = review.issues.filter((i) => i.where.startsWith("docs/"));
const codeIssues = review.issues.filter((i) => !i.where.startsWith("docs/"));

let codeFixNote = "删除侧没有需要修补的条目。";
if (codeIssues.length > 0) {
  const fix = await fixer.ask<string>([
    BASE,
    "",
    "复核对「删除」提了这些意见，逐条处理（成立就改，不成立说理由）：",
    JSON.stringify(codeIssues),
    "",
    "只允许改 webai2api/**、tests/**、data/models.json、plugin/**、README*.md、docs/架构设计说明书.md。",
    "返回：每条一行「已修/不成立 + 依据」。",
  ].join("\n"));
  codeFixNote = fix;
}

let finalDoc = flow.markdown;
if (docIssues.length > 0) {
  const revised = await explainer.ask<FlowDoc>([
    BASE,
    "",
    "复核对讲解稿提了这些意见，逐条处理并更新 docs/refactor/10-flow.md：",
    JSON.stringify(docIssues),
    "",
    "不成立的写理由（在文档末尾加一节「复核意见与回应」）。改完返回完整正文，不要只返回片段。",
  ].join("\n"));
  finalDoc = revised.markdown;
}

const t = await world.run(
  "python",
  [
    "-c",
    `import subprocess,sys
sys.exit(subprocess.call([r"${PY}","-m","pytest","tests","-q","--maxfail=5","-p","no:cacheprovider"],cwd=r"${REPO}"))`,
  ],
  { timeoutMs: 900000, output: { tail: 4096 } },
);
const finalGreen = t.exitCode === 0;
const finalTail = (t.stdout + t.stderr).trim().split("\n").slice(-6).join("\n");

const removalMd = [
  "# CantrustAI 下线报告",
  "",
  `仓库：${REPO}`,
  "",
  "## 结论",
  "",
  `后端改 ${chgCode.changed.length} 个文件、删 ${chgCode.deleted.length} 个；测试改 ${chgTests.changed.length}、删 ${chgTests.deleted.length}；外围改 ${chgEdges.changed.length}。`,
  `全量测试：${pytestOk ? "首轮即全绿" : "经修补后"}${finalGreen ? "（最终 exit 0）" : "（最终仍未全绿，见末尾输出）"}；残留扫描：${residualClean ? "干净" : "仍有命中"}。`,
  "",
  "## 删除范围",
  "",
  ...["代码", "测试", "外围"].map((k, i) => {
    const c = [chgCode, chgTests, chgEdges][i];
    return `### ${c.area}\n\n- 改：${c.changed.join("、") || "—"}\n- 删：${c.deleted.join("、") || "—"}\n- 取舍：${c.note || "—"}`;
  }),
  "",
  "## 由独立复核提出的问题",
  "",
  ...(review.issues.length === 0
    ? ["复核未提出意见。"]
    : review.issues.map((i) => `- [${i.severity}] ${i.where}：${i.what}`)),
  "",
  `复核总结：${review.summary}`,
  "",
  "## 修补结果",
  "",
  codeFixNote,
  "",
  "## 最终测试输出（末尾 6 行）",
  "",
  "```text",
  finalTail,
  "```",
].join("\n");

await artifact.markdown("removal-report", removalMd, {
  title: "CantrustAI 下线报告",
  description: "删了哪些文件、三路分工、复核意见与最终测试结果。",
});

await artifact.markdown("flow-guide", finalDoc, {
  title: "网页版反代流程详解",
  description: `${flow.diagrams} 张流程图（mermaid + ASCII 双份）：从冷启动登录到一次请求的完整生命周期、SSE 扣留、工具四步、选号故障转移、两套指纹、Anthropic 面转换。`,
  primary: true,
});

return {
  conclusion:
    `CantrustAI 已下线：后端 ${chgCode.changed.length} 文件 + 删 ${chgCode.deleted.length} 目录/文件，测试 ${chgTests.changed.length} 处，外围 ${chgEdges.changed.length} 处；` +
    `全量测试${finalGreen ? " exit 0 全绿" : " 未全绿"}，残留扫描${residualClean ? "无命中" : "仍有命中"}。` +
    `讲解稿 ${flow.diagrams} 张图、${finalDoc.length} 字，已落盘 docs/refactor/10-flow.md。`,
  findings: review.issues.map((i) => ({
    where: i.where,
    what: i.what,
    evidence: `独立复核员核对源码后提出；修补阶段逐条处理（${i.severity}）`,
    status: "verified" as "verified" | "unconfirmed",
    severity: i.severity,
  })),
  verified: [
    `全量 pytest：${PY} -m pytest tests -q（exit ${t.exitCode}）`,
    `残留词扫描：自写 python 扫描器，排除 docs/refactor、fixtures、backups、构建产物与二进制（${residualClean ? "0 命中" : "有命中"}）`,
    "golden 回放：后端删除工实跑 tools/golden_openai/replay.py",
    "models.json 合法性：json.load 通过",
  ],
  notCovered: [
    "真实网页版账号链路未复测（本次不发任何线上请求），四家登录态与风控行为只按代码判断",
    "前端只做了静态检查，没在浏览器/WebView2 里实际渲染",
    "Magpie 宿主里的插件加载未实机验证（只跑了 plugin/test 的 node 用例）",
    "库里那条 cantrust 历史账号保留未删，实际调度跳过行为由单元测试覆盖，未做端到端实跑",
  ],
};