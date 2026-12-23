# 08 · 下一版发行说明：移除 CanTrustAI（Breaking Change）

> 版本：`webai2api` 0.1.53 → **下一版（建议 0.1.54）**；Magpie 插件 0.2.11 → **下一版（建议 0.2.12）**。最终版本号以发版提交为准（当前值见 `pyproject.toml:7`、`plugin/package.json:3`）。
> 性质：**破坏性变更**。升级后 CanTrustAI 平台、6 个 `ct-` 模型、对应账号与 API Key 登录方式全部消失；其余四家（DeepSeek / 智谱清言 / Kimi / 通义千问）的线协议与行为不变。
> 依据：`docs/refactor/07-cantrust-removal-plan.md`（删除前盘点）、`docs/refactor/06-flow.md`（删除后流程）；代码事实以本文引用的 `文件:行` 为准。

---

## 1. 一句话

这一版把「第五家」整条链路拆掉：适配器目录、模型表、面板平台卡片、插件 API Key 登录分支、模型前缀与文档全部按四家收口。**没有 CanTrustAI 账号的用户无感；有账号/有 `ct-` 模型名/用 API Key 方式接入的用户必须按 §4 迁移。**

---

## 2. 破坏性变更清单

| # | 变更 | 升级前 | 升级后 | 证据 |
|---|---|---|---|---|
| 1 | 供应商数量 | 5 家（含 `cantrust`） | 4 家 | `providers.py:61-63` 的 `STATIC_PROVIDERS` 只剩 deepseek / chatglm / kimi / qwen |
| 2 | 默认模型数 | 15（1+2+3+3+6） | **9**（1+2+3+3） | `providers.py:38-44` |
| 3 | 6 个 `ct-` 模型 | `ct-deepseek-v4.1-flash`、`ct-glm-5.3-flash`、`ct-claude-haiku-5.5`、`ct-gpt-6-luna`、`ct-mimo-v2.6-flash`、`ct-hy3` | 全部从模型表、`/v1/models`、插件模型清单中消失 | 删除前清单见 `git show HEAD:webai2api/providers.py`（`:47-50`）；现表 `providers.py:38-44` |
| 4 | `ct-` 前缀 | `("ct-", "cantrust")` 位于 `MODEL_PREFIXES` 首位 | 前缀表无 `ct-`；`ct-*` 不再被路由到 CanTrustAI | `providers.py:47-53`、`models_config.py:264-276` |
| 5 | CanTrustAI 适配器 | `webai2api/adapters/cantrust/{client,config,pool}.py` | 目录整体删除（共 4 个文件：3 个适配器源码 + 1 个测试） | `git status` 显示三个 `.py` 与 `tests/test_cantrust_message_cap.py` 为 `D` |
| 6 | 插件登录方式 | 4 个网页登录 + 「CanTrustAI API Key」 | 只剩 4 个网页登录（`type: "oauth"`） | `plugin/src/providers.mjs:106` 的 `PLATFORM_ORDER`；`plugin/index.mjs:393-397` 只按 `PLATFORM_ORDER` 生成 methods |
| 7 | 面板「平台」下拉 | 含「CanTrustAI（API 网关，填 API Key）」 | 只剩四家 + 自定义站点 | `webai2api/web/index.html:572`（`grep -c cantrust` = 0） |
| 8 | `ctai_` API Key | `ctai_` 开头的 Key 可作为 CanTrustAI 凭证 | 不再有任何平台接受 `ctai_` 凭证；粘贴后无平台可选 | 登录分支已删（变更 6）；`ctai_` 提示已从面板删除（`webai2api/web/index.html` 无命中） |
| 9 | 健康检查口径 | 对 `provider=cantrust` 的孤儿行 | 仍按「未知平台 → DeepSeek 兜底」探测，`ctai_` Key 会得到 401 并写 `health=expired` | `health.py:342-350`；`07-cantrust-removal-plan.md` §7 |
| 10 | 打包产物 | `plugin/bin/_internal/webai2api/web/index.html` 仍是旧面板 | 已与源码同步（本次直接覆盖）；**下次发版必须用 `plugin/scripts/build-sidecar.sh` 重新打包**，否则旧副本会随 `files` 里的 `bin` 发布 | `plugin/package.json:8-14`；`plugin/scripts/build-sidecar.sh:21-25`（`rm -rf plugin/bin` 后从 `dist/` 复制） |

---

## 3. 账号处理（不删数据，但会变成孤儿行）

- 升级**保留** `data/webai2api.db` 里 `provider=cantrust` 的账号行；`data/*.db` 本次未改动（`07-cantrust-removal-plan.md` §7）。
- 孤儿行的实际行为：
  - 通用池仍会被建出来，但账号配置因缺 `base_url` 在 `build_config` 抛错（`adapters/openai_compat/pool.py:13-18`），`_sync` 记 warning 后跳过（`adapters/base.py:263-265`）→ 池里 0 个客户端。
  - 选号返回 `None`，网关按「没有可用的账号」回 **503**（`providers.py:384-387`、`gateway.py:604-609`）。
  - `/v1/models` 对这些账号对应的 `ct-*` 模型没有条目（模型目录只列有可用账号的平台，`providers.py:310-356`）。
- 建议：升级后在面板「账号」页按平台筛选 CanTrustAI，逐行删除；留着也只是列表里多一行死数据，其余四家照常。
- 请跳过对孤儿行的「健康检查」：它会拿 `ctai_` Key 去探 DeepSeek，401 后把该行标成 `expired`（`health.py:342-350`）。这个动作只改这一行的显示状态，其余账号照常。

---

## 4. 迁移步骤

### 4.1 服务端（自建/桌面版）

1. 备份 `data/`（至少 `webai2api.db` 与 `models.json`）。
2. 升级程序到下一版（替换 `webai2api.exe` / `_internal/`，或 `pip install -e .` 后重启）。
3. 打开 `data/models.json`，删掉三段 CanTrustAI 配置（如果存在）：
   - `models.cantrust`（6 个 `ct-*`）；
   - `fallbacks.cantrust`；
   - `prefixes` 里的 `["ct-", "cantrust"]`。
   新装用户无需处理：默认配置已只有四家（`models_config.py:28-80`）；本机现有 `data/models.json` 已无 `cantrust`/`ct-` 命中（`grep -n "cantrust\|ct-" data/models.json` 无输出）。
4. 重启服务，确认 `GET /v1/models` 只剩 9 个模型、无 `ct-` 前缀。
5. 面板「账号」页删除 `provider=cantrust` 的行（可选，见 §3）。

### 4.2 客户端（OpenAI / Anthropic SDK、Claude Code、ZCode、opencode、curl）

1. `base_url` / `x-api-key` / `Authorization` 保持不变，协议照旧。
2. **把所有写死 `ct-*` 的模型名换掉**：
   - `ct-deepseek-v4.1-flash` → `deepseek-v4.1-flash`
   - `ct-glm-5.3-flash` → `GLM-5.3-Flash`
   - 其余 4 个（`ct-claude-haiku-5.5` / `ct-gpt-6-luna` / `ct-mimo-v2.6-flash` / `ct-hy3`）没有同族替代，请改选四家里的对应模型（Claude/GPT/MiMo/HY 是 CanTrustAI 网关转卖的第三方模型，本项目不再提供）。
3. 检查 API Key 的**模型白名单/账号白名单**：如果 Key 绑定过 `ct-*` 或 CanTrustAI 账号，升级后这些条目不再匹配，请到面板重新编辑 Key。
4. 仍发送 `ct-*` 的旧客户端会失败：模型目录里已无该名字，前缀表也不再把它路由到 CanTrustAI（`providers.py:47-53`）。若 `models.json` 里 `ct-` 前缀也删了，`infer_provider` 会落到默认 `deepseek`（`models_config.py:274-276`），请求会按 DeepSeek 模型名发出并在上游失败——**这里没有 404 兜底，请直接改配置**。

### 4.3 Magpie 插件

1. 升级插件到下一版，重装/重启 Magpie。
2. 供应商配置里如果还留着 CanTrustAI 的账号/绑定，删除它们；登录弹窗现在只有 4 个「登录 <平台>」按钮（`plugin/index.mjs:393-397`）。
3. 「共享账号池 / Shared account pool」开关与其余四家的用法不变。
4. 插件包会带 `bin/` 里的 sidecar 副本（`plugin/package.json:8-14`）。**发版前必须重新跑** `plugin/scripts/build-sidecar.sh`，它会 `rm -rf plugin/bin` 再从新构建的 `dist/` 复制（`build-sidecar.sh:20-23`）；本次已把旧副本的面板文件覆盖成与源码一致（`grep -c cantrust` = 0），但 Python 侧仍应重新打包。

---

## 5. 不受影响的部分（可以放心不动的）

- 四个端点的线协议：`POST /v1/chat/completions`、`POST /v1/messages`、`GET /v1/models`、`/health`（`01-contract.md`）。
- 其余四家的模型 ID、上下文/输出上限、工具调用、SSE 透传、错误形状、不补 `[DONE]` 的约定（`06-flow.md` §7）。
- 工具层共享机制：`tool_bridge.py` 一行未改；智谱/Kimi/千问继续走 `tools/pipeline.py`，DeepSeek 继续走自研 `deepseek/services/tool_calling.py`（`06-flow.md:101`）。
- 本地存储格式、备份文件、自定义 OpenAI 兼容站点（`openai_compat`）与录制回放（`recorded`）两条接入路径。

---

## 6. 回滚

- 代码回滚：`git checkout <上一版 tag> -- .`（三个适配器文件与测试均在版本控制内，`07-cantrust-removal-plan.md` §0）。
- 数据回滚：孤儿账号行从未被删除，旧版代码可直接继续使用；`data/models.json` 若已手工清理，需从备份恢复 `models.cantrust` / `fallbacks.cantrust` / `["ct-","cantrust"]` 三段。
- 插件回滚：装回旧版插件并重新下载/使用旧 sidecar；旧版仍带 API Key 登录分支。

---

## 7. 发版前验证（本次已跑 / 未跑）

| 检查 | 命令 | 结果 |
|---|---|---|
| 代码残留 | 与 `07` §5 同口径的 grep（排除冻结文档与构建产物） | 无输出，`exit 1`（grep 的「无匹配」） |
| 闸门口径 | `v2-cantrust-removal-flow.dwf.ts` 的 `residueGate` 等价脚本 | `hits: 0`、`exit 0` |
| 面板副本 | `diff webai2api/web/index.html plugin/bin/_internal/webai2api/web/index.html` | 无差异；`grep -c cantrust` = 0 |
| JSON 元数据 | `python -c "json.load(open('package.json')); json.load(open('plugin/package.json'))"` | `json ok` |
| 全量 pytest / 插件测试 / 真实面板渲染 / 重新 PyInstaller 打包 | — | **未运行**（本次只改文档、两份 `package.json` 与打包副本；代码与测试未动） |