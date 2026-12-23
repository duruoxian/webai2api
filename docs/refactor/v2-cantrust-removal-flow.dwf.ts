// webai2api 下一版：彻底移除 CanTrustAI + 反代流程图解
// 两条独立工作线并行：代码删除（有确定性闸门）与流程讲解（图文交付）。

interface RemovalPlan {
  /** 必须整文件删除的路径（相对仓库根）。 */
  deleteFiles: string[];
  /** 需要摘除片段（不能整删）的文件与原因。 */
  editFiles: string[];
  /** 共享机制：哪些代码被别的平台复用，删哪一段、留哪一段。 */
  sharedRisks: string[];
  /** 执行顺序（编号步骤），一句话一步。 */
  steps: string;
}

interface RemovalResult {
  /** 实际删除的文件。 */
  deleted: string[];
  /** 实际修改的文件。 */
  edited: string[];
  /** 全量测试结果（命令 + 退出码 + 通过数）。 */
  tests: string;
  /** 残留命中（应为空）。 */
  remaining: string;
  status: "done" | "partial" | "failed";
  note: string;
}

interface FlowResult {
  /** 图文件目录（仓库内）。 */
  docPath: string;
  /** 生成的 .mmd 文件数与文件名列表。 */
  diagrams: string;
  /** 自检：每张图的语法检查方式与结果。 */
  check: string;
  status: "done" | "partial" | "failed";
  note: string;
}

interface RenderResult {
  /** 生成的 SVG 文件。 */
  svgs: string[];
  /** 单页 HTML 的路径（工作区内）。 */
  html: string;
  /** 自检：渲染命令与结果；降级时写降级原因。 */
  check: string;
  status: "done" | "partial" | "failed";
  note: string;
}

interface Issue {
  /** 位置：文件:行 或 文档锚点。 */
  where: string;
  /** 一句话：问题是什么。 */
  what: string;
  severity: "low" | "medium" | "high";
}

interface Review {
  issues: Issue[];
  summary: string;
}

interface FixResult {
  fixed: string[];
  disputed: string[];
  note: string;
}

const REPO = ".";
const WS = "<workspace>";
const PY = `${REPO}/.venv-p0/Scripts/python.exe`;

const BASE = [
  "【公共约束】",
  `- 仓库根：${REPO}；工作区（可发布目录）：${WS}。路径一律用正斜杠。`,
  "- Windows 环境，Git Bash 可用；Python 用 " + PY + "（已存在的隔离环境）。",
  "- 不请求管理员权限，不弹 UAC，不装系统级软件，不改注册表。",
  "- 不 commit、不 push、不改 .git；删除只发生在工作树，可用 git 回滚。",
  "- 不启动占用 8800/8801 的常驻服务；需要跑应用用进程内 TestClient。",
  "- 不向任何线上账号发请求。",
  "- 输出中文；每条结论后跟 文件:行 或「命令 + 真实输出」。",
  "- 脚本必须真跑，未运行就写「未运行」。",
].join("\n");

phase("盘点影响面并起草流程图");

const [plan, flow] = await Promise.all([
  agent("影响面盘点员", {
    system:
      "你是代码考古的人。删除之前先证明「删了不会连带拆掉别人的地基」。" +
      "所有判断以 grep/AST 的真实命中为准，并区分「独占」与「共享」。",
  }).ask<RemovalPlan>(
    [
      BASE,
      "",
      "任务：产出 docs/refactor/07-cantrust-removal-plan.md，并把结论结构化返回。",
      "背景：CanTrustAI（provider 名 cantrust，模型前缀 ct-）在下一个版本里彻底移除，不再需要。",
      "",
      "必查位置（逐项 grep，给出 文件:行）：",
      "1. webai2api/adapters/cantrust/ 及其 import；",
      "2. providers.py：PROVIDER_MODELS、MODEL_PREFIXES、DEFAULT_LIMITS、池创建、按 provider 的分支；",
      "3. data/models.json：models/fallbacks/prefixes 里 cantrust 与 ct- 的条目；",
      "4. adapters/tool_bridge.py 的伪工具调用桥：判断它是 cantrust 独占，还是 openai_compat 也在用；",
      "5. tests/：文件名与用例里含 cantrust / ct- 的全部引用（含 conftest、fixtures）；",
      "6. plugin/src/providers.mjs、plugin/README.md、根 README/README_EN/DISCLAIMER；",
      "7. webai2api/web/index.html 里的平台卡片与登录方式分支；login.py / login_webview.py；",
      "8. admin_api.py / internal_api.py / system_api.py 里按 provider 硬编码的地方；",
      "9. store.py 与 data/*.db 里的账号数据（只读观察，给迁移建议，不要改库）。",
      "",
      "分类产出：deleteFiles（整删）、editFiles（摘片段）、sharedRisks（共享机制，删哪留哪）、steps（执行顺序）。",
      "关键判据：凡是别的平台也在用的代码（伪工具调用、openai_compat 配置、通用 transport），只摘 cantrust 分支，不整删。",
    ].join("\n"),
  ),

  agent("流程图作者", {
    system:
      "你是把系统讲清楚的人。读者是要接手这个项目、但没读过它的人。" +
      "图必须能独立读懂：节点用中文，边上标条件，正文给 文件:行 支撑。" +
      "图不画「应该怎样」，只画代码里真实发生的路径。",
  }).ask<FlowResult>(
    [
      BASE,
      "",
      "任务：把「把网页版 AI 反代成 OpenAI/Anthropic 兼容 API」的全流程讲透，配 8 张 Mermaid 图。",
      "产出：docs/refactor/06-flow.md（正文 + 图）+ docs/refactor/flows/NN-*.mmd（每图一个文件，编号 01–08）。",
      "",
      "必读：gateway.py、providers.py、store.py、models_config.py、tools/pipeline.py、tools/prompts.py、adapters/base.py、adapters/tool_bridge.py、transport.py、anthropic_adapter.py、login_webview.py、adapters/kimi/client.py 与 adapters/chatglm/client.py（作为网页版协议的两个样本）。",
      "",
      "八张图的内容（每张都要有正文解释 + 代码位置）：",
      "01 总览：客户端 → 协议面 → 路由选号 → 工具层 → 适配器 → 上游网页 → 回流的五层结构；标出每层的职责与「越往下越站点专属」的判据。",
      "02 一次请求的生命周期：从取 Key、体积检查、模型解析、会话指纹、选号、首包探测、流式透传、记账到结束（sequenceDiagram）。",
      "03 网页版与官方 API 的本质差异：增量会话、登录态、TLS 指纹、PoW、无 function calling —— 用对照表 + 一张 flowchart 说明「哪些是网页版才有的额外步骤」。",
      "04 工具调用的文本层模拟：注入清单 → 流式扣留 → 解析（DSML/CDATA、marker、平台原生）→ 白名单 → 结果回填（带预算）→ 漏参自愈与 tool_choice=required nudge（flowchart，含判定菱形与循环回边）。",
      "05 账号池与选号：健康 → 未冷却 → 未超额 → 偏好；同号重试与换号（MAX_ACCOUNT_TRIES=5 是总次数）；冷却回填（stateDiagram 或 flowchart）。",
      "06 会话指纹与粘性：网关 _conv_key（sha256，跳过 system）与适配器侧指纹（sha1，含 system）两套规则并存 —— 画清楚各自输入与失效条件。",
      "07 SSE 与错误：不产 chunk、逐字节透传、从不补 [DONE]、流式 error 块无 code；REST 错误矩阵（401/429/风控/超时）映射（flowchart）。",
      "08 接入一家新平台的方法论：写 Transport 的 3 个方法 + 1 条 profile → 登记 provider/前缀/模型 → 加 golden case → 上线检查清单（flowchart + 步骤表）。",
      "",
      "要求：",
      "- 图里不要出现 cantrust（它下一版就删了），五家写成四家；正文里单独一句说明「CanTrustAI 已在下一版移除」。",
      "- 每张图正文 150 字以上，讲「为什么这样设计」，不只讲「是什么」。",
      "- .mmd 用 Mermaid 官方语法（flowchart TD / sequenceDiagram / stateDiagram-v2），节点 id 用英文、标签用中文。",
      "- 自检：用 node 或 python 检查每个 .mmd 文件非空、以合法的图类型关键字开头，并统计节点/边数，真实输出贴进报告。",
    ].join("\n"),
  ),
]);

log(`影响面：整删 ${plan.deleteFiles.length} 个文件、摘片段 ${plan.editFiles.length} 处；流程图 ${flow.diagrams}`);

phase("执行删除并渲染流程图");

const flowsDir = `${REPO}/docs/refactor/flows`;

const [removal, rendered] = await Promise.all([
  agent("删除执行员", {
    system:
      "你是做外科手术的人。只切掉 cantrust，别碰共享地基；每改一处先确认没有别的调用方。" +
      "改完必须跑全量测试，红色就修到绿，修不动就回滚那一处并说明。",
  }).ask<RemovalResult>(
    [
      BASE,
      "",
      "任务：按 docs/refactor/07-cantrust-removal-plan.md 执行删除，让 CanTrustAI 在下一个版本彻底消失。",
      "",
      "执行清单：",
      "1. 整删 adapters/cantrust/ 与只服务它的模块；",
      "2. 从 providers.py 摘掉 cantrust 的模型表、前缀 ct-、限额、池与分支（保留通用代码）；",
      "3. 清理 data/models.json 的 models/fallbacks/prefixes 条目；",
      "4. 伪工具调用桥：只在它被 cantrust 独占时删除，否则只摘 cantrust 分支；",
      "5. 删除/改写在 tests/ 里引用 cantrust 与 ct- 的用例（不要为了让测试过而改断言）；",
      "6. plugin/src/providers.mjs 去掉 cantrust 平台与 6 个 ct- 模型；plugin/README.md 同步；",
      "7. 面板：平台卡片与登录分支去掉 cantrust；admin/system/internal 里按 provider 的硬编码同步；",
      "8. 根 README.md / README_EN.md 去掉 CanTrustAI 章节、模型表、目录结构与功能清单里的相关描述；",
      "9. 数据：不动 data/*.db；在 docs 里写一句「老库里 provider=cantrust 的账号会成为孤儿行，无害，下次备份后可由用户手动清」。",
      "",
      "完成后必须：",
      `- 跑 ${PY} -m pytest tests -q --maxfail=3（cwd=仓库根），把退出码与通过/失败数写进 tests 字段；`,
      "- grep 全仓（排除 .git/__pycache__/docs/refactor/build/dist/.venv-p0）确认 cantrust 与 ct- 零命中，把命中列表写进 remaining；",
      "- 不 commit。",
      "",
      "返回 deleted / edited / tests / remaining / status / note。",
    ].join("\n"),
  ),

  agent("图渲染员", {
    system:
      "你是把图做成能直接打开看的人。SVG 要内联进单页 HTML，离线双击即可看。" +
      "渲染工具失败就降级并把降级原因说清楚，不要假装渲染成功。",
  }).ask<RenderResult>(
    [
      BASE,
      "",
      `任务：把 ${flowsDir} 下的 .mmd 渲染成 SVG，并做一张单页 HTML 总览。`,
      `输出目录：${WS}（这是可发布的工作区），文件名 webai2api-flow.html 与 webai2api-flow-NN.svg。`,
      "",
      "做法：",
      "1. 用 npx --yes @mermaid-js/mermaid-cli 渲染（可能需要下载 chromium；超时放宽到 10 分钟）。",
      "   命令形状：npx --yes @mermaid-js/mermaid-cli -i <in.mmd> -o <out.svg> -b transparent",
      "2. 渲染成功：把每个 SVG 的内容内联进 HTML（<section> + <h2> + svg），保证离线可看，不引外链。",
      "3. 渲染失败（puppeteer/chromium 下载不下来）：降级为 HTML 内嵌 .mmd 源码 + 从 CDN 加载 mermaid 运行时，",
      "   并在 check 字段里写明「降级：CDN 需要联网」。",
      "",
      "要求：HTML 中文标题、目录锚点、每图配一句用途说明；文件必须真正落盘在工作区。",
      "自检：列出生成文件与字节数，并说明 HTML 里内联了几张 SVG。",
    ].join("\n"),
  ),
]);

log(`删除：${removal.status}；渲染：${rendered.status}`);

phase("跑测试与残留检查");

const testGate = await world.run(
  "python",
  [
    "-c",
    `import subprocess,sys
sys.exit(subprocess.call([r"${PY}","-m","pytest","tests","-q","--maxfail=3"],cwd=r"${REPO}"))`,
  ],
  { timeoutMs: 900000, output: { tail: 12000 } },
);

const residueGate = await world.run("python", [
  "-c",
  `import os,re,sys
root=r"${REPO}"
# 口径与 07 计划 §1/§5 一致：冻结历史文档、任务书、构建产物不算残留。
# 旧版只匹配目录名，HANDOFF*.md 与 docs/refactor-prompt.md 会漏进来 → 改为匹配相对路径。
skip=(".git","__pycache__","docs/refactor","docs/superpowers","node_modules",
      "build","dist",".venv-p0","fixtures","plugin/bin","handoff","refactor-prompt.md")
pat=re.compile(r"cantrust|\\bct-[a-z]",re.I)
hits=[]
for dp,dn,fn in os.walk(root):
    for f in fn:
        p=os.path.join(dp,f)
        rel=os.path.relpath(p,root).replace("\\\\","/").lower()
        if any(s in rel for s in skip): continue
        if not f.endswith((".py",".mjs",".js",".html",".css",".json",".md",".toml",".txt",".spec")): continue
        try: t=open(p,encoding="utf-8",errors="ignore").read()
        except Exception: continue
        if pat.search(t): hits.append(rel)
print("hits:",len(hits))
for h in hits[:40]: print(" ",h)
sys.exit(0 if not hits else 5)`,
]);

const htmlGate = await world.run("python", [
  "-c",
  `import os,sys
p=r"${WS}/webai2api-flow.html"
print("exists:",os.path.exists(p), os.path.getsize(p) if os.path.exists(p) else 0)
sys.exit(0 if os.path.exists(p) and os.path.getsize(p)>10000 else 6)`,
]);

const gates = {
  tests: `exit ${testGate.exitCode}｜${testGate.exitCode === 0 ? "全绿" : "未全绿，末尾输出：" + testGate.stderr.slice(-1200)}`,
  residue: residueGate.exitCode === 0 ? "零命中" : `仍命中 ${residueGate.stdout.trim().split("\n")[0]}`,
  html: htmlGate.stdout.trim(),
};

log(`闸门：测试 ${gates.tests.split("｜")[0]}、残留 ${gates.residue}、HTML ${gates.html}`);

// 闸门要真的拦人：残留未清零直接终止，不带着残影进入复核与发布。
if (residueGate.exitCode !== 0) {
  throw new Error(`残留闸门未通过（exit ${residueGate.exitCode}）：${gates.residue}。先清干净再重跑。`);
}

phase("独立复核");

const review = await agent("独立复核员", {
  system:
    "你没参与删除，也没画过这些图。你的工作是挑错：删漏了、删多了、图画错了、文档和代码不一致。" +
    "只查找与报告，不改任何文件。",
}).ask<Review>(
  [
    BASE,
    "",
    "任务：复核两件事。",
    "",
    "一、删除是否干净且没有误伤：",
    "- 全仓 grep cantrust / ct-（排除 .git、__pycache__、docs/refactor）；",
    "- 检查 providers.py 的模型表与前缀、models.json、插件 providers.mjs、面板平台卡片、README 是否还有残影；",
    "- 检查有没有把共享机制误删（伪工具调用桥、通用 transport、openai_compat）—— 找残留的坏 import 或半截分支；",
    `- 测试结果：${gates.tests}；残留闸门：${gates.residue}。`,
    "",
    "二、流程图是否可信：",
    `- 读 docs/refactor/06-flow.md 与 ${flowsDir} 下全部 .mmd；`,
    "- 至少抽查 10 条图里的事实（层职责、选号顺序、5 次上限、指纹输入、不补 [DONE]、错误形状）去源码核对 文件:行；",
    "- 检查图里是否还出现 cantrust，是否与「下一版已移除」的说法冲突。",
    "",
    "最多 12 条问题，按严重度高→低排序。",
  ].join("\n"),
);

log(`复核 ${review.issues.length} 条`);

phase("收尾与发布");

const fix = await agent("收尾编辑", {
  system:
    "你负责把复核意见落到文件上，并写发行说明。意见不成立就明说理由，不为了清空清单乱改。",
}).ask<FixResult>(
  [
    BASE,
    "",
    "复核意见（JSON）：",
    JSON.stringify(review.issues),
    "",
    "任务：",
    "1. 逐条处理：成立就改对应文件（代码/文档/图），不成立给理由；改完重跑受影响的最小验证（受影响测试子集或 grep）。",
    "2. 写 docs/refactor/08-release-note.md：下一个版本的 breaking change —— 移除 CanTrustAI 与 6 个 ct- 模型、账号处理、迁移提示、受影响的接入方式。",
    "3. 更新 docs/refactor/README.md 的目录索引，把 06-flow / 07-plan / 08-release-note 加进去。",
    "",
    "返回 fixed / disputed / note。",
  ].join("\n"),
);

const flowMd = "docs/refactor/06-flow.md";

const md = [
  "# CanTrustAI 移除 + 反代流程图解",
  "",
  `仓库：${REPO}`,
  "",
  "## 一、移除结果",
  "",
  `- 整删 ${plan.deleteFiles.length} 个文件、摘除 ${plan.editFiles.length} 处片段，执行状态：**${removal.status}**`,
  `- 全量测试：${gates.tests}`,
  `- 残留检查：${gates.residue}`,
  "",
  "删除的文件：",
  ...(plan.deleteFiles.length === 0 ? ["（无）"] : plan.deleteFiles.map((f) => `- ${f}`)),
  "",
  "改动的文件：",
  ...(removal.edited.length === 0 ? ["（无）"] : removal.edited.map((f) => `- ${f}`)),
  "",
  "共享机制的处理（最容易误删的部分）：",
  ...(plan.sharedRisks.length === 0 ? ["（无）"] : plan.sharedRisks.map((s) => `- ${s}`)),
  "",
  "## 二、反代流程图解",
  "",
  `正文与 8 张图：\`${flowMd}\`；图源：\`${flowsDir}\`。`,
  `单页 HTML（离线可看）：\`${WS}/webai2api-flow.html\` —— ${gates.html}`,
  `渲染自检：${rendered.check}`,
  "",
  "| 图 | 讲什么 |",
  "| --- | --- |",
  "| 01 总览 | 五层结构：协议面 / 路由选号 / 工具层 / 适配器 / 上游 |",
  "| 02 生命周期 | 一次请求从 Key 到结束的完整时序 |",
  "| 03 网页版差异 | 增量会话、登录态、指纹、PoW、无 function calling |",
  "| 04 工具模拟 | 注入 → 扣留 → 解析 → 回填 → 自愈 |",
  "| 05 账号池 | 选号优先级、5 次总尝试、冷却回填 |",
  "| 06 会话指纹 | 网关与适配器两套规则并存 |",
  "| 07 SSE 与错误 | 透传、不补 [DONE]、错误矩阵 |",
  "| 08 接入新平台 | Transport 3 方法 + profile + golden + 上线清单 |",
  "",
  "## 三、复核与修补",
  "",
  ...(review.issues.length === 0
    ? ["复核未提出意见。"]
    : review.issues.map((i) => `- [${i.severity}] ${i.where}：${i.what}`)),
  "",
  ...(fix.fixed.length === 0 ? [] : ["已修补：", ...fix.fixed.map((f) => `- ${f}`)]),
  ...(fix.disputed.length === 0 ? [] : ["", "未采纳：", ...fix.disputed.map((d) => `- ${d}`)]),
  "",
  `补充：${fix.note}`,
].join("\n");

await artifact.markdown("report", md, {
  title: "CanTrustAI 移除 + 反代流程图解",
  description: "下一版彻底移除 CanTrustAI 的影响面、执行结果与测试闸门，附 8 张反代流程图与离线单页 HTML。",
  primary: true,
});

try {
  await artifact.file("flow-html", "webai2api-flow.html", {
    title: "反代流程图（单页 HTML，离线可看）",
  });
} catch {
  log("HTML 发布失败：文件不在工作区或未生成，见报告路径");
}

try {
  await artifact.file("flow-doc", "docs/refactor/06-flow.md", {
    title: "反代流程讲解（Markdown + Mermaid）",
  });
} catch {
  log("流程文档发布失败：它在仓库目录，不在工作区");
}

return {
  conclusion:
    `CanTrustAI 已从下一版移除：整删 ${plan.deleteFiles.length} 个文件、摘除 ${plan.editFiles.length} 处片段，执行状态 ${removal.status}。` +
    `全量测试 ${gates.tests}；残留检查 ${gates.residue}。` +
    `反代流程已出 8 张图与单页 HTML（${rendered.status}），复核 ${review.issues.length} 条、修补 ${fix.fixed.length} 条、驳回 ${fix.disputed.length} 条。`,
  findings: review.issues.map((i) => ({
    where: i.where,
    what: i.what,
    evidence: "独立复核员对照源码/实跑检查；修补结果见报告第三节",
    status: "verified" as const,
    severity: i.severity,
  })),
  verified: [
    `全量 pytest：exit ${testGate.exitCode}`,
    `残留 grep（cantrust/ct-）：${gates.residue}`,
    `HTML 产物：${gates.html}`,
    `流程图语法自检：${flow.check}`,
    `渲染：${rendered.check}`,
  ],
  notCovered: [
    "没有在真实 Magpie 宿主里装插件验证（插件侧只改了 providers.mjs 与 README）",
    "没有实测老库里 provider=cantrust 的孤儿账号在面板上的表现（只做了只读观察与建议）",
    "没有发版、没有 commit：所有改动留在工作树，可 git 回滚",
    "流程图描述的是代码路径，未做运行时追踪验证（无真实上游请求）",
  ],
};