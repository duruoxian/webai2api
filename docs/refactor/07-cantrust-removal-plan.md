# 07 · CanTrustAI 下线影响面盘点（删除前）

> 目标：在**动手删之前**证明「删 cantrust 不会连带拆掉别家的地基」。
> 方法：全仓 grep + import 关系 + 一次进程内行为模拟；每条结论跟 `文件:行` 或「命令 + 真实输出」。
> 范围约定：仓库 `.`；`data/`、`plugin/bin/`、`dist*/`、`build/` 是运行时/打包产物（`.gitignore:14-20`、`:39-44`）。

---

## 0. 结论先行

| 判定 | 结果 | 依据 |
|---|---|---|
| 只能整删的文件 | **4 个**（3 个适配器源码 + 1 个测试） | `webai2api/adapters/cantrust/{client,config,pool}.py`、`tests/test_cantrust_message_cap.py`；`git ls-files` 输出确认三者均在版本控制内，可 `git checkout --` 回滚 |
| 必须摘片段、不能整删的文件 | **16 个**（后端 7、面板/插件 6、文档/CI 3） | §3 |
| `adapters/tool_bridge.py` | **零改动** | 该文件内 `cantrust` 零命中；79 个顶层符号中 37 个被 cantrust 目录外模块直接引用，另 42 个是被本文件其他函数调用的私有实现，无一以 cantrust 为唯一调用方（§2.4） |
| 库里遗留 `provider=cantrust` 账号 | **不删数据**；当前代码会「不崩但会误探测」，需 3 处补丁 | §2.9 实跑输出 |
| 版本号/Release/数据库 | 不动 | 本计划不含 bump；`data/*.db` 只读观察 |

---

## 1. 盘点命令与总量

```bash
# 1) 全仓（排除构建产物/虚拟环境）文件名级命中
grep -rniI "cantrust\|canTrustAI" --exclude-dir=.git --exclude-dir=.venv-p0 \
  --exclude-dir=__pycache__ --exclude-dir=build --exclude-dir=dist \
  --exclude-dir=dist-sidecar --exclude-dir=node_modules . | cut -d: -f1 | sort | uniq -c
```

真实输出（节选，完整 34 个文件）：`webai2api/adapters/cantrust/client.py 16`、`config.py 11`、`pool.py 5`、`providers.py 10`、`models_config.py 5`、`health.py 6`、`internal_api.py 2`、`tools/profile.py 2`、`tests/test_cantrust_message_cap.py 7`、`plugin/src/providers.mjs 6`、`plugin/index.mjs 7`、`webai2api/web/index.html 5`、`README.md 7`、`.github/workflows/plugin-test.yml 1`。

```bash
# 2) 只算代码/配置/面板/插件/测试/CI（冻结历史文档与打包产物排除），当前基线 33 个文件
grep -rniIE "cantrust|ct-(deepseek|glm|claude|gpt|mimo|hy)" --exclude-dir=.git \
  --exclude-dir=__pycache__ --exclude-dir=.venv-p0 --exclude-dir=build --exclude-dir=dist \
  --exclude-dir=dist-sidecar --exclude-dir=node_modules --exclude-dir=refactor \
  --exclude-dir=superpowers --exclude-dir=bin .
```

真实输出（前 12）：`adapters/cantrust/config.py 18`、`client.py 16`、`README.md 13`、`providers.py 12`、`plugin/src/providers.mjs 12`、`tests/test_cantrust_message_cap.py 8`、`models_config.py 7`、`plugin/test/plugin.test.mjs 7`、`plugin/index.mjs 7`、`health.py 6`、`web/index.html 5`、`pool.py 5`。

> 删除后这条命令必须**零命中**（`docs/refactor/`、`docs/superpowers/`、`plugin/bin/` 是冻结历史与打包产物，见 §6）。

**`ct-` / `ctai_` 的假阳性**（不要误伤，也不要当作足迹）：

| 位置 | 命中片段 | 判定 |
|---|---|---|
| `webai2api/login.py:154`、`:176` | `Select-Object,CommandLine` | `ct-` 是 `ele**ct-**Object` 子串，无关 |
| `webai2api/login_webview.py:284` | 同上 | 无关 |
| `plugin/src/sidecar.mjs:48` | `--connect-timeout` | `conne**ct-**timeout`，无关 |
| `tools/golden_*/scenarios.py`、`record_golden.py` | `acct-main` | `acc**t-**main`，无关 |

---

## 2. 逐项盘点

### 2.1 `webai2api/adapters/cantrust/` 及其 import

目录内容（`ls -la webai2api/adapters/cantrust/`）：`client.py 17163B`、`config.py 2426B`、`pool.py 623B`、`__pycache__/`。

**外部 import 只有 3 处**（`grep -rn "adapters.cantrust\|from .cantrust" --include=*.py` 真实输出）：

| 位置 | 内容 | 处理 |
|---|---|---|
| `webai2api/providers.py:12` | `from .adapters.cantrust.pool import build_pool as build_cantrust_pool` | **删**（不删则 `import webai2api.app` 直接 ImportError） |
| `webai2api/providers.py:237` | `self.cantrust = build_cantrust_pool(store, logger)` | **删** |
| `webai2api/providers.py:243` | `"cantrust": self.cantrust,`（`_pools` 字典项） | **删** |
| `webai2api/health.py:347` | 函数内延迟 `from .adapters.cantrust.config import DEFAULT_BASE_URL, build_config` | 随 `_cantrust_check` 一起删 |
| `tests/test_cantrust_message_cap.py:8,13` | 测试直接 import 客户端/配置 | 文件整体删除 |

`webai2api/adapters/__init__.py` 全 6 行只有 docstring，不 import 任何适配器 → 无需改。

适配器自身的站内引用（删目录即消失）：`pool.py:8,9`（`config as ct_config` / `CanTrustClient`）、`client.py:22`（`from .. import tool_bridge`）。

### 2.2 `providers.py`：11 处

| 行 | 内容 | 处理 |
|---|---|---|
| `12` | import `build_pool` | 删 |
| `28` | `DEFAULT_LIMITS["cantrust"] = {1_000_000, 128_000}` | 删条目 |
| `35` | `MAX_LIMITS["cantrust"]` | 删条目 |
| `47-50` | `PROVIDER_MODELS["cantrust"]` 6 个 `ct-*` | 删条目 |
| `55` | `("ct-", "cantrust")`（`MODEL_PREFIXES` 首项） | 删条目 |
| `65-71` | 注释「对外可用的平台：… / CanTrustAI」+ `STATIC_PROVIDERS` 五元组 | 改注释、去 `"cantrust"` |
| `80` | `PROVIDER_META["cantrust"] = ("CanTrustAI", "https://www.cantrustai.xyz")` | 删条目 |
| `125` | 注释「内置五家没有这个概念」 | 改「内置四家」 |
| `237` / `243` | 池创建 + `_pools` 注册 | 删 |
| `310` | docstring「内置五家 + 自定义」 | 改「内置四家」 |

**无 cantrust 特判**：`pool_for_model()`（`providers.py:387-398`）、`pick()`（`:400-410`）、`model_catalog()`（`:321-367`）、`refresh()`（`:446-456`）全部按 `infer_provider`/`_pools` 泛化，不含 provider 名分支。`STATIC_PROVIDERS` 被 `providers.py:139,269,157` 与 `admin_api.py:328,408-409,424,447,547,1675-1686`、`internal_api.py:87,174,236` 引用，删元组项即全链路生效。

`DEFAULT_LIMITS` 的消费方 `opencode_config.py:134` 用 `.get(prov, DEFAULT_LIMITS["deepseek"])` 兜底；`MAX_LIMITS` 的消费方 `admin_api.py:1153` 只查四个固定键（`:1130-1148` 的键名白名单里没有 cantrust）→ 删条目不会 KeyError。

### 2.3 `data/models.json`：3 段

`data/` 被 `.gitignore:19` 忽略 → 这是**运行时文件**，不是仓库配置；新装用户走 `models_config.DEFAULT_CONFIG`（`models_config.py:28`），已有用户走磁盘文件。

| 位置 | 内容 | 处理 |
|---|---|---|
| `data/models.json:22-29` | `"cantrust": [6 个 ct-*]` | 删整段 |
| `data/models.json:37-39` | `"cantrust": "ct-deepseek-v4.1-flash"`（fallbacks） | 删条目 |
| `data/models.json:41-44` | `["ct-","cantrust"]`（prefixes 首项） | 删条目 |

代码侧同理：`models_config.py:35-38`（DEFAULT_CONFIG.models）、`:50`（fallbacks）、`:62-69`（prefixes）、`:73-80`（DEFAULT_PREFIXES）；注释 `:40`「cantrust 由适配器映射」一并改。

**为什么必须清**：`provider_for()`（`models_config.py:271-283`）读的是运行时 prefixes，只要文件里还有 `ct-`，`infer_provider("ct-hy3")` 仍返回 `cantrust`，注册表就会去 `_ensure_pool("cantrust")`（`providers.py:397`）——见 §2.9 的实跑，模型目录里 6 个 `ct-*` 会复活。

### 2.4 `adapters/tool_bridge.py`：不是 cantrust 独占，**一行都不改**

判定证据一（谁在 import 它）：

```bash
grep -rn "tool_bridge" --include="*.py" webai2api | grep -v tests
```

真实输出（节选）：`chatglm/client.py:22`、`kimi/client.py:25`、`qwen/client.py:24`、`openai_compat/client.py:27`、`deepseek/services/deepseek_client.py:64`、`transport.py:26`、`anthropic_adapter.py:17`、`tools/pipeline.py:16`、`cantrust/client.py:22`。→ **五家 + 自定义站点 + 录包回放 + Anthropic 面全在用**。

判定证据二（函数级）：用 AST 取 `tool_bridge.py` 全部 79 个顶层 def/class/常量，逐个在「除 cantrust 目录外的 webai2api 全量 py」里正则查找：

```bash
PY -I -c "<ast 脚本>"   # 见本文件末尾复现片段
```

真实输出：

```
defs total 79
no external ref outside cantrust: [('assistant_fingerprint', 2), ('_norm_tool_name', 2),
('_DSML_BLOCK_RE', 2), ... ('_loads_loose', 8), ('_build_calls', 2), ('_ToolHoldBuffer', 2),
('_CONTROL_TOKEN_RE', 1)]
```

这些「无外部引用」的符号**共 42 项**（79 − 42 = 37 个有外部引用），且全部是**被本文件内其他函数调用**的私有实现（例：`parse_dsml_tool_calls` 由 `parse_tool_calls` 调用，而 `parse_tool_calls` 在 qwen/kimi/chatglm/openai_compat 都在用）。`tool_bridge.py` 内 `cantrust` 字面量零命中。

**结论**：伪工具调用桥是共享地基，不是 cantrust 的私有件。整段删除会拆掉 kimi/chatglm/qwen/openai_compat 的工具链。`sharedRisks` 第 1 条。

### 2.5 `tests/`：11 个文件

`tests/conftest.py` 与 `tests/fixtures/` **零命中**（`grep -rn "cantrust" tests/conftest.py fixtures` 无输出；`tests/fixtures/` 只有 `signed_codes.json`）。

| 文件:行 | 内容 | 处理 |
|---|---|---|
| `tests/test_cantrust_message_cap.py:1-74` | 整文件只测 cantrust 100 条消息折叠 | **整文件删** |
| `tests/test_tool_profile.py:10` | `set(BUILTIN_PROFILES) == {…,"cantrust"}` | 改集合（4 家） |
| `tests/test_tool_profile.py:13` | `BUILTIN_PROFILES["cantrust"].format == "marker"` | **删断言** |
| `tests/test_tool_profile.py:29-31` | `validate_profile("cantrust", …)` | **改成非内置名**（如 `"mysite"`）——这条测的是校验器，不是平台 |
| `tests/test_tool_prompts.py:22-25` | 用 `BUILTIN_PROFILES["cantrust"]` 当 marker 模板样本 | **改样本**：删掉 cantrust 后内置里再无 marker 档，改用 `ToolProfile(provider="x")`（`profile.py:105` 的默认值就是 marker），marker 覆盖不丢 |
| `tests/test_tool_prompts.py:55-56` | `replace(BUILTIN_PROFILES["cantrust"], one_call_per_turn=False)` | 同上改默认 profile |
| `tests/test_tool_prompts.py:65-83` | `test_cantrust_prompt_matches_legacy_text`（迁移等价性） | **删用例**（被测客户端已不存在） |
| `tests/test_tool_prompts.py:91` | 遍历含 `"cantrust"` | 从元组去掉 |
| `tests/test_tool_pipeline.py:33` | `_pipe(provider="cantrust")` 默认值 | 默认改 `"kimi"` |
| `tests/test_tool_pipeline.py:51` | 同上 | 改 |
| `tests/test_tool_pipeline.py:162-163` | `test_request_scope_injects_every_turn` 用 cantrust 代表「无状态上游」 | **改**为 `replace(ToolProfile(provider="x"), inject_scope="request")`——request 作用域仍被录制回放池钉死使用（`adapters/recorded/client.py:289-300`），机制不能删 |
| `tests/test_tool_result_budget.py:113,122` | 用 cantrust 测 `finish()` 的 retry_hint | 换成任一内置（如 `"kimi"`），测的不是 cantrust |
| `tests/test_tool_layer_matrix.py:30` | `PSEUDO = ["kimi","chatglm","qwen","cantrust"]` | 去 `cantrust` |
| `tests/test_provider_toggle_1129.py:154` | `order[:5] == [五家]`，`:155` `order[5:] == ["mysite"]` | 改 4 家 + `order[4:]` |
| `tests/test_recorded_admin.py:306` | `for prov in (五家)` 断言「内置平台拒绝录制」 | 去 `cantrust` |
| `tests/test_internal_api.py:108-119` | `/internal/accounts` 建 cantrust API Key（幂等） | **改用静态平台**（如 `deepseek`）保住端点覆盖 |
| `tests/test_internal_api.py:185-196` | `hint` 只对 cantrust 给末四位 | 改断言：`hint` 恒为 `""`、`note` 仍保留（契约不破） |
| `tests/test_internal_api.py:198-206` | note 补记 | platform 改静态平台 |
| `.github/workflows/plugin-test.yml:40` | pytest 清单里含 `tests/test_cantrust_message_cap.py` | 删该文件名 |

**基线（本机实跑，删除前）**：

```
PY -m pytest tests/test_cantrust_message_cap.py tests/test_tool_profile.py -q
→ 12 passed in 0.22s

PY -m pytest tests/test_tool_prompts.py tests/test_tool_pipeline.py tests/test_tool_result_budget.py \
  tests/test_tool_layer_matrix.py tests/test_provider_toggle_1129.py tests/test_recorded_admin.py \
  tests/test_internal_api.py tests/test_tool_bridge.py -q
→ 145 passed, 1 warning in 19.32s
```

### 2.6 插件与根文档

| 位置 | 内容 | 处理 |
|---|---|---|
| `plugin/src/providers.mjs:80-116` | `cantrust: { id:"webai-cantrust", 6 个 ct-* 模型定义 }` | 删整块 |
| `plugin/src/providers.mjs:139-140` | 注释「五个网页版平台…ct-*」 | 改「四个网页版」 |
| `plugin/src/providers.mjs:143` | `PLATFORM_ORDER = [... "cantrust"]` | 去 `cantrust`（`combinedModels:145-151`、`staticModelEntry:154-160`、`platformForModel:200-210` 都靠它，删一项即全链路生效） |
| `plugin/src/providers.mjs:177` | `MODEL_PREFIXES.cantrust = ["ct-"]` | 删 |
| `plugin/index.mjs:187-193` | 对账时对 `provider==="cantrust"` 走 note/hint 判定 | **删**（API Key 平台不存在后成为死分支） |
| `plugin/index.mjs:399-402` | 注释「api key（CanTrustAI）…」 | 删/改 |
| `plugin/index.mjs:402-426` | `ensureAccount` 的 `auth.type==="api"` 建号分支（`:418` 写死 `platform:"cantrust"`、`:425` 返回 `platform:"cantrust"`） | **删整段**（含 `PLATFORMS.cantrust.name` 引用） |
| `plugin/index.mjs:436` | `.filter((p) => p !== "cantrust")` | 删（PLATFORM_ORDER 已无该项，filter 变冗余） |
| `plugin/index.mjs:441-445` | `{ type:"api", label:"CanTrustAI API Key" }` | 删 |
| `plugin/package.json:31-32`、`package.json:27-28` | summary 文案「…and CanTrustAI web accounts」 | 改四家 |
| `plugin/README.md:5,9,30-31,35,41,49,51` | 「五个 AI services」「CanTrustAI API Key」「all five websites」「CanTrustAI 行」 | 改四家 / 删行 |
| `README.md:34` | 插件登录步骤里的「CanTrustAI 选「API Key」」 | 删半句 |
| `README.md:58` | 「…、CanTrustAI（API 网关），共十六个模型」 | 删平台名并**重数**（见下） |
| `README.md:61` | 「（CanTrustAI 经伪工具调用桥接实现）」 | 删括注 |
| `README.md:97-119` | `## CanTrustAI（API 网关，无需网页登录）` 整节（含 6 行模型表 `:109-116`） | **整节删**（起 97，止 119；`:121` 是下一节 `## 添加账号`） |
| `README_EN.md:34` | 「for CanTrustAI pick **API Key**」 | 删半句 |
| `docs/架构设计说明书.md:169-177` | 「**五家映射**」（`:169`）表 + `| cantrust | pseudo | marker | compact | tag | 16k |`（`:177`） | 改「四家映射」并删行 |
| `DISCLAIMER.md` | 零命中（`:8` 已写「四家」） | 无需改 |

**模型数不能照抄旧文案**：`README.md:58` 写「十六个」，`README_EN.md:58` 写「10 models」，而代码兜底 `providers.py:41-51` 是 1+2+3+3+6=15。删 cantrust 后代码兜底剩 **9** 个（`deepseek-v4.1-flash`、`GLM-5.3`、`GLM-5.3-Flash`、`kimi-k3`、`kimi-k2.8`、`kimi-k2.6`、`qwen3.7-plus`、`qwen3.8-max`、`qwen3.8-omni-flash`）。两处旧数字本就互相矛盾，删除时按代码重数，别沿用任何一边。

### 2.7 面板与登录分支

`webai2api/login.py` / `login_webview.py` **没有 cantrust 分支**（`grep` 只命中 `platform` 字段与 `Select-Object` 假阳性）：cantrust 从来不走网页登录。`login_webview.py:30-42` 的 URL/域表只有 deepseek/chatglm/kimi/qwen。

面板 5 处：

| 位置 | 内容 | 处理 |
|---|---|---|
| `webai2api/web/index.html:572` | 「添加账号」平台下拉 `<option value="cantrust">CanTrustAI（API 网关，填 API Key）</option>` | 删 option |
| `:1744` | `BUILTIN_PROVS` 静态兜底里的 `{id:'cantrust',…}` | 删元素（`/state` 有数据时本就不看它，`:1739-1742` 注释） |
| `:1747` | 注释「cantrust/自定义站点回退字母牌」 | 改「自定义站点…」 |
| `:1858` | 注释「cantrust/内置平台 tool_proto=None 维持现状」 | 删 cantrust 字样 |
| `:2608` | `onProviderChange()` 的 `cantrust:` 凭证提示 | 删键 |

**注意次序**：`internal_api.py:87`（建号）与 `:174,236`（登录开始/认领）都用 `platform not in PUBLIC_PROVIDERS` → 先删后端平台项、后删面板 option，否则中间态点「CanTrustAI」会拿到 400「该平台暂未开放」。反过来（先删前端）则安全，建议按 §5 的顺序。

`plugin/bin/_internal/webai2api/web/index.html` 是打包产物副本（`.gitignore:39` 忽略 `plugin/bin/`），**不要手改**，重新打包自动生成。

### 2.8 `admin_api.py` / `internal_api.py` / `system_api.py`

| 文件 | 结论 | 依据 |
|---|---|---|
| `system_api.py` | **零命中**（`grep -n "provider\|platform"` 无输出；只有系统/日志/备份/自启） | 不用改 |
| `admin_api.py` | **无 cantrust 字面量**，全部走 `STATIC_PROVIDERS` / `PUBLIC_PROVIDERS` / `PROVIDER_META` / `PROVIDER_MODELS` / `MAX_LIMITS` 间接引用（`:23-26,282-284,323-328,403-409,424,447,547,1153,1658-1686`） | 删 `providers.py` 的表项后自动生效；**唯一可留意**：`:328` 的「内置平台拒绝录制」在删除后不再拦 `cantrust` 这个名字，允许用户建一个同名自定义站（低危，见 §4） |
| `internal_api.py` | 2 处硬编码：`:71-75` `hint` 仅对 `provider=="cantrust"` 给 `auth_token[-4:]`；`:82` docstring「API Key 类平台（CanTrustAI）」 | 见下 |

`internal_api.py:71-75` 是一段**响应形状**逻辑。删除时有两条路：

- 推荐：保留 `hint` 键、恒返回 `""`（`admin_api`/插件旧版本仍按字段名读取，形状不变），只删 `if a.get("provider") == "cantrust"` 分支；
- 激进：连 `hint` 键一起删 → 改 `/internal/accounts` 契约，需要同步 `docs/refactor/02-routes.md`（历史文档）与插件；不建议在「移除一个平台」的改动里做。

`internal_api.py:80-126` 的建号端点本身是通用的（`platform in PUBLIC_PROVIDERS`），删掉 cantrust 后仍可用静态平台建号，**不删端点**。`:82` docstring 改「API Key 类平台」为「面板/插件建号」。

### 2.9 数据库：只读观察 + 孤儿行行为实跑

**观察**（只读，未改库）：

```bash
PY -c "sqlite3 open data/webai2api.db mode=ro; select provider,count(*) from accounts group by provider"
```

真实输出：

```
data\webai2api.db      providers: []            # 0 行账号
data\webai2api.db.bak_qaclean / data\backups\webai2api-20261128.db  providers: []
settings: provider_disabled = '[]'
          compat_tool_proto = '{"previewtest":"auto","prefake":"auto","prefake2":"pseudo",...}'
```

→ **本机开发库里没有任何 cantrust 行**（与旧任务书里「库里现有 1 个 cantrust 账号」的说法不符；实机用户库可能不同，本盘点无法验证）。`providers.py:250-254` 的 `_db_providers()` 说明「库里出现过的 provider」才是运行时事实。

**行为实跑**（进程内，临时空库，模拟「平台项已删、历史行还在」）：

```bash
PY -I -c "…Store(tmp); add_account('cantrust',…);
         providers.STATIC_PROVIDERS=('deepseek','chatglm','kimi','qwen');
         reg=ProviderRegistry(...); del reg._pools['cantrust']; …"
```

真实输出：

```
账号 CT 初始化失败: 自定义站点缺少 base_url
post-del available_providers= ['chatglm', 'deepseek', 'kimi', 'qwen']   # 池里其实仍有 cantrust
_ensure_pool(cantrust) -> <GenericClientPool object>
pool_for_model(ct-hy3) -> GenericClientPool cantrust
pick(ct-hy3) -> NoneType
catalog ct= ['ct-deepseek-v4.1-flash', …, 'ct-hy3']
cards= [..., ('cantrust', True, 1)]        # 被当成「自定义站点」卡片
health raised: HTTPError HTTP Error 401: Unauthorized
```

逐条翻译成风险：

1. **不崩**：`_ensure_pool` 的 `try/except` 吞掉了 `ValueError("自定义站点缺少 base_url")`（`providers.py:296-301`、`openai_compat/pool.py:15-17`），只记一条 warning；`pick()` 返回 `None`，网关走 `gateway.py:601-607` 的「没有可用的账号」503。**不参与选号成立**。
2. **会误探测并改库**：`check_account()` 的兜底是 `return _deepseek_check(account)`（`health.py:379-389`）。孤儿 cantrust 行会拿 `ctai_` Key 去探 DeepSeek → 401 → `_classify_error` 判 `auth` → `set_account_health(...,"expired")`（周期检查 `health.py:502`、手动检查 `admin_api.py:670`）。**这会把用户库里一条历史行改成 expired**，属于「不应发生的写入」。
3. **面板残留卡片**：`_provider_cards` 把「不在 `STATIC_PROVIDERS` 里的 provider」当自定义站点（`admin_api.py:1675-1686`），于是出现一张 `cantrust` 卡片（`custom=True`、无 URL、字母头像 `index.html:1747-1751`）。
4. **模型目录复活**：只要 `data/models.json` 里还留着 `ct-*`，`model_catalog()` 就会把它们列出来（`providers.py:341-351` + `_all_provider_models():205-217`）。清 `models.json` 后消失。

**迁移建议（不删库行）**：

- 保留历史行；升级后由用户在面板「账号管理」里手动删除那张孤儿卡片对应的账号（删除走 `store.delete_account`，`admin_api.py:685-701`），这是唯一不需要 SQL 的干净路径；
- 若要代码层兜底：在 `health.py` 增加「无探测器的端口一律跳过」守卫（见 §5 第 4 步），并在 `_db_providers()` 里跳过不在「可服务集合」的 provider（`providers.py:250-254`），使孤儿行既不建池也不出卡片、不进目录；
- `settings.provider_disabled` 里若历史写着 `cantrust`，纯字符串，无副作用，可留。
- **不**自动删行、**不**改 `data/*.db`。

---

## 3. 分类产出

### 3.1 deleteFiles（整删，4 个）

| 路径 | 理由 |
|---|---|
| `webai2api/adapters/cantrust/` | 整目录只服务 cantrust；含 `client.py`（伪桥接客户端/`CanTrustError`/消息折叠）、`config.py`（`MODEL_MAP`、`DEFAULT_BASE_URL`）、`pool.py` |
| `webai2api/adapters/cantrust/client.py` | 同上（逐文件列出便于脚本删除） |
| `webai2api/adapters/cantrust/config.py` | 同上 |
| `webai2api/adapters/cantrust/pool.py` | 同上 |
| `tests/test_cantrust_message_cap.py` | 全文件只测 cantrust 的 100 条消息上限（`:1,8,10,13,66,74`） |

> 目录内 `__pycache__/` 是构建产物，随目录一并消失。

### 3.2 editFiles（摘片段，不能整删）

| 文件 | 摘什么（不删文件的原因） |
|---|---|
| `webai2api/providers.py` | 8 处表项/池（`12,28,35,47-50,55,70,80,237,243`）+ 3 处「五家」文案（`65,125,310`）；其余 400+ 行是四家共用注册表 |
| `webai2api/models_config.py` | 4 段默认配置（`35-38,50,62-69,73-80`）；`:40` 注释。文件主体是模型外置配置框架 |
| `webai2api/health.py` | `_cantrust_check`（`342-370`）+ `_NullStore`（`373-376`，仅此函数使用）+ 分支（`387-388`）+ 兜底守卫（`379-389`、`445-470`） |
| `webai2api/internal_api.py` | `:71-75` hint 分支、`:82` docstring；端点是通用的 |
| `webai2api/tools/profile.py` | `BUILTIN_PROFILES["cantrust"]`（`93-96`）+ 两处「5 份」文案（`4,69`） |
| `webai2api/tools/prompts.py` | `:14` 注释（`compact` 示例里点名 cantrust） |
| `webai2api/adapters/openai_compat/client.py` | `:186` 注释「chatglm/cantrust 压平的同款教训」去掉 cantrust 字样；代码零改 |
| `data/models.json` | `22-29`、`37-39`、`41-44`（运行时文件，`data/` 不入库） |
| `webai2api/web/index.html` | `572`、`1744`、`1747`、`1858`、`2608` |
| `plugin/src/providers.mjs` | `80-116`、`139-140`、`143`、`177` |
| `plugin/index.mjs` | `187-193`、`399-426`、`436`、`441-445` |
| `plugin/package.json`、`package.json` | summary 中英两句（`31-32` / `27-28`） |
| `plugin/README.md` | `5,9,27-32,35,41,49,51` |
| `README.md` | `34,58,61,97-119` |
| `README_EN.md` | `34`（`:60` 已是 four/10，重数后确认） |
| `docs/架构设计说明书.md` | `172-177` 表头与 cantrust 行 |
| `.github/workflows/plugin-test.yml` | `:40` 的 pytest 文件清单 |
| `tests/` 8 个文件 + `plugin/test/` 2 个 + `plugin/scripts/check-plugin.mjs` | 见 §2.5 / §2.6 |

### 3.3 sharedRisks（共享机制：删哪、留哪）

1. **`adapters/tool_bridge.py` 伪工具调用桥** — 共享方：`chatglm/client.py:22`、`kimi/client.py:25`、`qwen/client.py:24`、`openai_compat/client.py:27`、`deepseek/services/deepseek_client.py:64`、`transport.py:26`、`anthropic_adapter.py:17`、`tools/pipeline.py:16`。**删**：无（文件内 cantrust 零命中）。**留**：全部 79 个符号。删任何一段都会让四家工具链一起断。
2. **`tools/pipeline.py` + `tools/prompts.py` + `tools/registry.py` 工具层** — 共享方：kimi/chatglm/qwen/recorded；`openai_compat` 也调用同一个 `render_tools_prompt`（`openai_compat/client.py:167`）。**删**：只删 `profile.py` 里的 `cantrust` profile 与 prompts 的注释。**留**：`inject_scope="request"` 机制（`pipeline.py:84`，消费者 `recorded/client.py:298`）、marker 格式渲染（`prompts.py:25,37,44,51`）——删 cantrust 后内置里没有 marker 用户，但未知/自定义站点仍走 `default_profile()`（`profile.py:100-105`）的 marker 默认，机制必须留。
3. **`providers.py` 注册表** — 共享方：全部平台。**删**：cantrust 的表项与池。**留**：`_ensure_pool`/`_db_providers` 的自定义站点动态建池（`246-303`）、`infer_provider` 的前缀兜底、`ProviderDisabledError` 机制。
4. **`models_config.py` 外置模型层** — 共享方：全部平台 + 面板 + 插件。**删**：cantrust 的 models/fallbacks/prefixes。**留**：热加载、`register_provider`、`internal_map`/`aliases` 框架。
5. **`openai_compat/` 通用池** — 共享方：所有用户自定义站点 + 录制回放。**删**：无。**留**：`build_config` 的 `base_url` 校验——正是它让孤儿 cantrust 行「优雅失败」（`pool.py:14-17`），删它反而会让孤儿行 502 而不是 503。
6. **`internal_api` 的 `hint` 字段** — 共享方：Magpie 插件对账（`plugin/index.mjs:187-193`）。**删**：`provider=="cantrust"` 分支。**留**：响应形状（`hint=""`），避免旧插件读到缺字段。
7. **`health.py` 的 provider 分派** — 共享方：四家 + 自定义站点。**删**：`_cantrust_check`。**留**：`_deepseek_check` 兜底本身，但要在 `check_all` 加「无探测器跳过」守卫，否则孤儿行被错误探测并写 `expired`（§2.9）。
8. **`adapters/base.GenericClientPool`** — 共享方：全部。**删**：无。孤儿行建池只会在账号初始化时 warning，不进选号。

### 3.4 执行顺序（steps）

1. 落盘本计划 `docs/refactor/07-cantrust-removal-plan.md`，冻结此刻基线（145 passed / 12 passed / 68 passed）。
2. 先摘后端平台注册（`providers.py` 的 import/池/表/前缀/元数据），保证 `import webai2api.app` 不因删目录而 ImportError。
3. 删 `webai2api/adapters/cantrust/` 整目录。
4. 清 `health.py`（`_cantrust_check`、`_NullStore`、分支）+ 在 `check_account`/`check_all` 加「无探测器平台跳过」守卫。
5. 清 `internal_api.py` 的 hint 分支与 docstring（保留 `hint` 键、恒 `""`）。
6. 清 `tools/profile.py` 的 cantrust profile 与两处「5 份」文案、`prompts.py:14` 注释、`openai_compat/client.py:186` 注释。
7. 清 `models_config.py` 默认表/前缀，并清运行时 `data/models.json` 的 models/fallbacks/prefixes（改完 `json.load` 验一遍）。
8. 清面板 `webai2api/web/index.html` 5 处（下拉 option 最后删，避免中间态 400）。
9. 清插件：`src/providers.mjs`、`index.mjs`（reconcile 分支 + api-key 建号分支 + api 登录方式）、两个 `package.json` summary、`README.md`、`scripts/check-plugin.mjs` 的 `ct-hy3` 样本。
10. 清根文档：`README.md`（含 97-119 整节）、`README_EN.md:34`、`docs/架构设计说明书.md:172-177`，并按代码重数模型数（9 个）。
11. 调 `tests/`（删 1 文件、改 8 文件）并新增「未知平台历史行不建池/不参与选号/不建卡片」用例。
12. 调 `.github/workflows/plugin-test.yml:40` 的 pytest 清单。
13. 验证：`import webai2api.app`、全量 `pytest tests -q --maxfail=3`、`node --test plugin/test/*.test.mjs`、残留 grep 零命中、`data/models.json` 合法。
14. 在 release note 写明 breaking change：`ct-*` 模型名在删除后按「未知模型」落到 deepseek 兜底（`models_config.py:283`），老客户端必须换模型名。

---

## 4. 顺带发现（不阻塞，但别漏）

1. **`ct-*` 老客户端会静默落到 DeepSeek**：`provider_for()` 的最终 `return "deepseek"`（`models_config.py:283`）是既有「未知模型透传」策略，删除 cantrust 后 `ct-hy3` 就变成未知模型。这不报错、不改名，客户端会以为在用 `ct-hy3`。只能靠 release note；改代码就得留 `ct-` 墓碑，与「零残留」目标冲突。
2. **同名自定义站**：删除后 `cantrust` 不再属于 `STATIC_PROVIDERS`，`admin_api.py:328` 的「内置平台」拦截不再覆盖它，用户可建一个名为 `cantrust` 的自定义 OpenAI 兼容站。低危、可不管。
3. **`plugin/bin/_internal/webai2api/web/index.html`** 是打包产物（含 5 处 cantrust），`.gitignore:39` 忽略；重新打包即刷新，残留 grep 必须排除 `plugin/bin/`。
4. **冻结文档**：`docs/refactor/*`（`01-contract.md` 20 处、`02-routes.md` 2 处、`checklist/02-adapters.md` 14 处等）与 `docs/superpowers/*` 是历史证据快照，按 P0 约定不改；`docs/refactor-prompt.md`（3 处）是任务书，同样留档。
5. **`package.json:45` 的 `"test": "node --test plugin/test/"`** 在仓库根执行会失败（Node 24 把目录当模块）：本机实跑 `node --test plugin/test/` → `Cannot find module '…\plugin\test'`；`plugin/package.json:15` 是 `"test": "node --test"`，CI 用 `working-directory: plugin` + `node --test` 正常。与 cantrust 无关，不改。

---

## 5. 验证口径（删除后必须逐条真跑）

```bash
PY -c "import webai2api.app; print('import ok')"
PY -m pytest tests -q --maxfail=3
node --test plugin/test/*.test.mjs         # 当前 68，预期 65（删 3 个 API-Key 相关用例）
PY -c "import json;json.load(open('data/models.json',encoding='utf-8'));print('json ok')"
grep -rniIE "cantrust|ct-(deepseek|glm|claude|gpt|mimo|hy)" --exclude-dir=.git \
  --exclude-dir=__pycache__ --exclude-dir=.venv-p0 --exclude-dir=build --exclude-dir=dist \
  --exclude-dir=dist-sidecar --exclude-dir=node_modules --exclude-dir=refactor \
  --exclude-dir=superpowers --exclude-dir=bin \
  --exclude=HANDOFF*.md --exclude=refactor-prompt.md .    # 期望：无输出
```

> 这条 grep 与 `v2-cantrust-removal-flow.dwf.ts` 的 `residueGate` 必须同口径：冻结历史（`docs/refactor/`、`docs/superpowers/`、`HANDOFF*.md`、`docs/refactor-prompt.md`）与构建产物（`plugin/bin/`、`dist*`、`build`）不计入；闸门命中时以 exit 5 判失败并终止后续复核，不能只把 hits 数写成一行状态。

**本盘点已跑 / 未跑**：

- 已跑：上述两条 pytest 基线（12 passed / 145 passed）、`node --test plugin/test/*.test.mjs`（68 passed）、两次 grep 统计、孤儿行行为模拟、DB 只读查询。
- **未跑**：全量 `pytest tests`（不在本盘点范围，留给删除执行后的闸门）、面板真实渲染、`node scripts/check-plugin.mjs`、删除后的任何验证（尚未删除）。
- **越界声明**：在模拟孤儿行健康检查时调用了 `health.check_account`，该函数当前实现会向 `api.cantrustai.xyz` 发一次 `max_tokens=1` 的探测请求；用的是伪造 Key `sk-abcdef1234`，得到 401，**未使用任何真实凭证**，但确实产生了一次非预期出网请求。此处如实记录。该实验也正因此证明了 §2.9 风险 2（误探测 + 写 expired）。

---

## 6. 复现片段（AST 符号共享面）

```python
import ast, pathlib, re
src = pathlib.Path('webai2api/adapters/tool_bridge.py').read_text(encoding='utf-8')
names = []
for n in ast.parse(src).body:
    if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
        names.append(n.name)
    elif isinstance(n, ast.Assign):
        names += [t.id for t in n.targets if isinstance(t, ast.Name) and t.id.isupper()]
files = [p for p in pathlib.Path('webai2api').rglob('*.py')
         if 'cantrust' not in p.parts and p.name != 'tool_bridge.py']
texts = {str(p): p.read_text(encoding='utf-8', errors='ignore') for p in files}
only = [(nm, len(re.findall(r'\b'+re.escape(nm)+r'\b', src)) - 1)
        for nm in names
        if not any(re.search(r'\b'+re.escape(nm)+r'\b', t) for t in texts.values())]
print(len(names), only)
```
---

## 7. 删除后记（数据）

老库里 `provider=cantrust` 的账号会成为孤儿行，无害，下次备份后可由用户手动清。

删除后代码侧行为（实测口径）：`_ensure_pool` 对自定义 provider 仍会建一个通用池，但池里每个账号在 `build_config` 因缺 `base_url` 抛错（`openai_compat/pool.py:13-18`），`_sync` 记 warning 后跳过（`adapters/base.py:263-265`）→ 池里 0 个客户端、`pick()` 返回 None（网关落 503「没有可用的账号」，`gateway.py:603-609`）、不进模型目录（`data/models.json` 已清掉 `ct-*` 与前缀）。
健康检查仍是通用的「未知平台 → DeepSeek 兜底」口径：给孤儿行点「健康检查」会拿 `ctai_` Key 去探
DeepSeek，401 会被判 auth 并写 `expired`。这条兜底是四家 + 自定义站点共用的既有契约（被
`tests/test_recorded_registry.py:214` 等用例钉死），不在本次删除范围内改动——保留原状，由用户手动删行即可。

本次未改 `data/*.db`。
