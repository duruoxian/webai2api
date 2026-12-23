# 09 · 设计书勘误与未决项登记（v1.1）

> 本文件登记 `docs/refactor/webai2api-refactor-design-v1.1.md`（v1.1）的**内部矛盾**与
> **未决项**，供后续校准阶段统一处理。**设计书正文不改**，行号由校准阶段统一重排后
> 再回填本表。审计修复的代码侧决定也在此留痕。

## E-1 §7.8 判死顺序与结论矩阵自相矛盾（:955 vs :959）

- :955「判死顺序」：**P0-2 死 → 杀 R4 与按钮停止及 R2**（R2 依赖驱动）。
- :959「结论矩阵」：**P0-2 死 + R4 过 → R4 落地**（先满足 DOM 契约）。
- 矛盾：同一前提（P0-2 死）下，判死顺序把 R4 判死，结论矩阵却允许 R4 落地。
- 处置建议：以「判死顺序」为准（R2 依赖 P0-2 驱动，P0-2 死则 R2/R4 同灭），
  结论矩阵的「P0-2 死 + R4 过」分支删除或改写为「P0-2 死 → R4 不可落地」。
  待需求方确认后由校准阶段改正文。

## E-2 §7.12 公开 `/health` 无鉴权 vs §7.13 全端点 401

- §7.12（:996 起）`/health` 分层表：**公开层鉴权=无**，仅返回 `ok`/`active`。
- §7.13（:1011 起）鉴权矩阵：**所有端点一视同仁**——`/chat`/`/stop`/`/delete`/
  `/shutdown`/**`/health`** 全部要求 `X-Relay-Token`，缺失或不匹配一律 401，
  并点名「`do_GET` 对 `/health` 不鉴权（`:571-575`）……三处 fail-open 要根除」。
- 矛盾：`/health` 在 §7.12 是公开端点，在 §7.13 必须 401，两节不可同时成立。
- 处置建议：按 §7.13（fail-closed 安全口径）统一——`/health` 一律要求 token；
  §7.12 的「公开层」删除或改为「无鉴权仅存于进程内看护路径、不对外暴露」。
  待确认后由校准阶段改正文。

## E-3 §5.1.2 标题缺失（引用指向不存在的小节）

- 正文不存在 `### 5.1.2` 标题（§5.1 起于 :299「模块与责任」，其后直接进入
  §5.10/§5.11 等大节，无 5.1.x 子节标题）。
- 但 :651、:983、:1435 三处引用「§5.1.2」（`Client.abort` 幂等契约、
  BrowserSessionHost 阶段归属），引用目标不存在。
- 处置建议：将 `Client.abort`/BrowserSessionHost 契约在 §5.1 下补 `### 5.1.2`
  小节（或把引用改指实际所在节）。待校准阶段处理。

## E-4 版本四轨未决（Q-2）与本轮 CI 决策

- 设计书 §11.3 Q-2（:1343）「core/plugin/sidecar 三元兼容矩阵，还是统一单一版本号？」
  **未决**。现状四轨（§11 问题 8 / E-35，:115、:185、:227、:293）：
  `pyproject.toml:7`=0.1.53、`webai2api/__init__.py:8`=0.1.55、
  两份 `package.json:3`=0.3.1、sidecar pin `plugin/src/sidecar.mjs:10-11`=`plugin-v0.1.27`。
- **本轮决策（不擅自统一版本）**：`scripts/check_versions.py --strict` 当前会报 4 处
  差异，因此——
  1. `contract-golden.yml` / `build-release.yml` 的 contract job 中
     `check_versions.py` **保持报告模式**（默认 exit 0，逐条 `DIFF` 输出差异），不阻断常规门禁；
  2. `build-release.yml` 在 **tag 发布**步骤前加 `--strict --tag <tag>` 门：
     Q-2 未决期间 tag 发布会因四轨差异失败，直到版本统一（单一版本源 + 构建注入）落地。
- Q-2 拍板后：统一版本并删除 tag 门的临时折中，contract job 可升级为 `--strict`。

## E-5 P5 真实 Phase 0 未执行

- 设计书 §6.4 编号换算表（:774）把历史「Phase 0」（元宝三条采集路线验证，硬门：
  全失败则渠道 `blocked`，不转方案 C）映射为 **P5-a**。
- 本轮 P0–P7 骨架落地**未执行 P5 的真实 Phase 0 采集**（元宝 R1–R4 路线 spike、
  P0-1…P0-6 判死流程均为设计态，无实跑证据）；§7.8 的判死顺序/结论矩阵仍是
  待验证设计，不得当成已通过。后续 P5 阶段须按 §7.8 重跑并落证据。

## 附：本轮（任务 D）审计修复留痕

| 项 | 修复 | 位置 |
|---|---|---|
| cp1252 崩溃 | 脚本入口 `reconfigure(stdout/stderr, utf-8, errors=replace)`；两份 workflow python 步骤环境 `PYTHONUTF8=1`/`PYTHONIOENCODING=utf-8` | `scripts/export_platform_capabilities.py`、`scripts/check_versions.py`、`.github/workflows/*.yml` |
| spec 未绑定 `collect_all` | `packaging/linux.spec` 补 `from PyInstaller.utils.hooks import collect_all`（win/macos 已导入） | `packaging/*.spec` |
| verify 误报目录项 / 不拒链接 | `verify_zip` 过滤目录条目；非常规文件条目一律拒绝（类型位白名单：常规/目录，含符号/硬链接、FIFO/socket 与未定义模式高位——掩码 0o170000 会漏检如 0o300000）；`build_bundle_from_zip` 同拒 | `scripts/gen_bundle.py` |
| `bundle_verified` 语义 | stage 时调用 `gen_bundle.verify_zip_bundle` 全量 hash 校验，失败 `verified=false` | `scripts/stage_release.py` |
| 非法 egress 静默归一 | 非法出口字符串抛 `EgressUnsupported`（§6.1.4）；非 Windows 下 direct/custom 仍抛，仅 system 返回空 | `webai2api/platform/proxy.py` |
| `paths.log_dir` 缺失 | `platform/paths.py` 增 `log_dir()`/`app_support_dir()`（macOS Library/Logs、Application Support；`WAPI_DATA_DIR` 优先） | `webai2api/platform/paths.py`、`logging.py` |
| CI 缺 JS 测试 | contract job 与 contract-replay 加 `node --test "plugin/test/*.test.mjs"` 全量（**glob 形式**：目录形式 `node --test plugin/test/` 在 Node 22+/24 上 MODULE_NOT_FOUND，`00-audit.md:288`、`00-audit-frontend-plugin.md:710-713` 实测） | `.github/workflows/*.yml` |
