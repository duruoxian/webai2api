# 00 · 端 B 审计：面板（web）+ 插件（plugin）与迁移方案

> **快照说明（2026-12-19）**：本文记录的是移除前的系统状态（五家），下一版起改为四家，差异见 `08-release-note.md`。

- 审计对象（只读，未改一行既有源码）：
  - `webai2api/web/index.html` 3,390 行、`webai2api/web/app.css` 1,145 行、`webai2api/web/hyalite.js` 809 行
  - `plugin/index.mjs` 680 行、`plugin/src/{http,providers,sidecar}.mjs` 44+210+318 = 572 行
- 行数实测：`wc -l webai2api/web/index.html webai2api/web/app.css webai2api/web/hyalite.js plugin/index.mjs plugin/src/*.mjs`
  → `3390 / 1145 / 809 / 680 / 44 / 210 / 318`，合计 `6596`。
- 方法：Node 脚本正则扫描（工具在 `docs/refactor/tools/`，见 §9）+ 逐段人工通读；未启动 8800/8801，未访问任何线上账号，未用浏览器渲染（凡"未运行"在 §10 逐条列出）。

---

## 0. 自检数字（先给结论，后面每节展开）

| 指标 | 实测值 | 证据 |
| --- | --- | --- |
| 内联 JS 行数 | **2,536 行**（`<script>` 845–3382，不含两个标签行） | `docs/refactor/tools/scan_frontend.mjs` 输出 `inline JS lines: 2536 range 845 - 3382` |
| 内联 JS 函数总数 | **237**（`function` 声明 182 + 箭头函数常量 55；唯一函数名 225；顶层声明 168） | 同脚本：`total functions: 237` / `function kw: 182 arrow: 55`；`unique names 225` |
| `fetch(` 调用点 | **6** | 同脚本：`fetch count: 6`，行号 870/889/902/908/1404/2927 |
| `api()` 调用点 | **40**（POST 26 / GET 8 / PUT 4 / DELETE 2），唯一端点字符串 **25** | `node docs/refactor/tools/scan_api2.mjs` |
| 后端 admin 路由 | **42**（`admin_api.py` 35 + `system_api.py` 7） | `grep -c "@router\.\(get\|post\|put\|delete\|patch\)"` → `35` / `7` |
| DOM `id=` 声明 | **198** | `dom_map.mjs`：`DOM ids in markup: 198` |
| 全局事件监听 | **12** 个 `document/window.addEventListener`（另有 5 个元素级，合计 17） | `dom_map.mjs`：`addEventListener 17`；逐行见 §2.2 |
| 定时器 | `setInterval` **1**（3375）、`setTimeout` **7**、`requestAnimationFrame` **5**、`EventSource/WebSocket` **0** | `dom_map.mjs` + `grep "WebSocket\|EventSource\|text/event-stream"` 无输出 |
| localStorage/sessionStorage 键 | **6**（`wapi_token`、`ui.seg.*`、`ui.seg.customRange`、`wapi_alert_gone`、`wapi_disclaimer_agreed`、`wapi_theme`） | `scan_api2.mjs` |
| `window.*` 全局写入 | **11** | `scan_api2.mjs`：`window writes: 11` |
| 插件导出符号 | **18**（`index.mjs` 2 + `providers.mjs` 12 + `sidecar.mjs` 3 + `http.mjs` 1） | `grep -rc "^export "` → `2/12/3/1` |
| 插件测试 | **68 pass / 0 fail**（必须用 glob，目录形式在 Node 24 上直接挂） | `node --test "plugin/test/*.test.mjs"` |

> 与任务书「约 2,546 行、185 个函数」的差异如实记录：行数 2,536 与「约 2,546」相差 10 行（应是含/不含空行与标签行的口径差）；函数数我用两种口径都到不了 185——`function` 关键字声明 **182** 最接近，加上箭头函数是 237。本报告以 **237（182+55）** 为准，不迁就 185。

---

## 1. 面板结构拆解

### 1.1 分区总表

`index.html` 只有两个 `<script>` 块（`scan_frontend.mjs`：`script blocks: [{"start":9,"end":26},{"start":845,"end":3382}]`）：

- **9–26 行**：主题预置 IIFE（首屏防闪白，必须保留为内联同步脚本，见 §5.2）；
- **27 行**：`<script src="/admin/static/hyalite.js?v=0.1.53.4">`（普通脚本，非 module）；
- **845–3382 行**：全部业务逻辑，尾部 `(async function init(){…})()` 是启动入口（3173–3381）。

按功能切成 **9 个区**（最后一个是横切工具区）：

| 区 | 名称 | 行号范围 | 函数数（顶层） | 主要 DOM | 主要接口 |
| --- | --- | --- | --- | --- | --- |
| 1 | 基础设施 / 登录残留 | 845–935、990、1122–1195、1410–1441、2306–2320 | 22 | `#toast`、`#loginView`、`#loginPw`、`#loginNoPw`、`#ocStatusTag` | `/admin/api/*`（经 `api()`）、`/login/mode`、`/login`、`/logout`、`/opencode/status` |
| 2 | 外壳 / 导航 / 主题 / 玻璃 | 936–974、3047–3171、3362–3371 | 12 | `.seg`、`.tabpane`、`#themeChips`、`html[data-theme]`、`.hyalite` | 无（触发下游 `loadRisk`/`loadModelsConfig`） |
| 3 | 总览（统计 / 环形 / 柱状 / 引导） | 1122–1731 | 24 | `#rangeSeg`、`#customRange`、`#datePicker`、`#ov*`、`#modelTable`、`#donut`、`#barchart`、`#guideCard` | `GET /state`、`GET /v1/models` |
| 4 | 供应商 / 账号 / 模型清单 / 风险 | 974–1121、1737–1932、2118–2210 | 33 | `#provList`、`#provDetail`、`#provDetailHead`、`#accTable`、`#provModelsBox`、`#ds/#glm/#kimi/#qwenSettings`、`#customToolSettings`、`#riskTable` | `/state`、`/models/config`(GET/POST)、`/models/discover`、`/providers/toggle`、`/providers/toolproto`、`/risk`、`/accounts/{id}/login`、`/browser/cleanup` |
| 5 | 录制式接入向导 | 1933–2117 | 15 | `#recordModal`、`#recStep1..3`、`#recSteps`、`#recCandList`、`#recTextList` | `POST /recorded/inspect`、`POST /recorded/create` |
| 6 | Key 与接入片段 | 2211–2251、2814–2917、3179–3348 | 27 | `#keyTable`、`#keyModal`…`#keyEditModal`、`#ocSnippet`、`#claudeSnippet`、`#zcodeSnippet`、`#ocKeySel`、`#guideModels`/`#wbModels` | `/keys`(POST/PUT/DELETE)、`/keys/{id}/detail`、`/keys/{id}/opencode/connect \| disconnect`、`/usage/export` |
| 7 | 用量（按 Key / 按账号 / 最近请求） | 2252–2383 | 6 | `#keyUsageTable`、`#accUsageTable`、`#recentTable`、`#recentInfo`、`#errChips`、`#recentKey`、`#recentAcc` | `GET /state`（`usage.*`、`recent*`） |
| 8 | 设置 / 系统 / 数据维护 | 2384–2542、2939–3045 | 22 | `#themeChips`、`#setRetain`、`#setTray`、`#setAutostart`、`#setDs/#setGlm/#setKimi/#setQwen*`、`#modelMapBox`、`#aboutVer` | `POST /settings`、`GET /system`、`/system/{autostart,backup,usage/clean,logs,shutdown}` |
| 9 | 弹窗 / 浮层 / 表单 / 行菜单 | 2543–2735、2736–2813、3049–3114 | 24 | `#accModal`、`#confirmModal`、`#sel-*`/`#menu-*`/`#lbl-*`、`.row-menu` | `/accounts`、`/accounts/{id}`、`/accounts/{id}/check`、`/providers/custom`、`/proxy/test` |
| — | 横切工具 + 启动 IIFE | 3173–3381 | 18（IIFE 内） | `body.loading`、`.seg`、`#ocSnippet` | `GET /state`、15s 轮询 |

### 1.2 各区明细（函数 → 行号 → DOM → 接口）

行号取自脚本计算的「声明行 ~ 下一个声明前一行」，函数名与 `docs/refactor/tools/fns.json` 一致。

**区 1 基础设施**（全部为全局可调用，靠 inline `onclick` 或下游函数引用）

| 函数 | 行号 | DOM | 接口 / 副作用 |
| --- | --- | --- | --- |
| `toast` | 849–852 | `#toast` | 清旧句柄 `_toastTimer`（851）——连续 toast 不互相掐灭 |
| `copyText` | 853–865 | 临时 `textarea` 挂 `body` | `navigator.clipboard` → 失败回落 `execCommand` |
| `api` | 866–879 | — | 唯一 admin 请求收口：`X-Admin-Token`（867）、401→`showLogin`（872）、非 JSON→`服务异常（HTTP n）`（875） |
| `apiOk` | 880–883 | — | 写操作语义收口：`{ok:false,error}` 才提示失败 |
| `showLogin` / `showMain` | 884–895 | `#loginView`、`#mainView`、`body.no-scroll` | `GET /login/mode`（889，注意：没带 token、没走 `api()`） |
| `doLogin` | 896–917 | `#loginBtn`、`#loginPw`、`#loginNoPw` | `POST /login`（902）、勾选免密时再 `POST /settings`（908） |
| `logout` | 918–921 | — | `POST /logout`，清 `wapi_token` |
| `loadOcStatus` | 922–935 | `#ocStatusTag` | `GET /opencode/status` |
| `escHtml` / `esc` / `jsq` | 990 / 1173–1176 / 1177 | — | `jsq` 专治「HTML 实体解码击穿 onclick 字符串」（1174–1176 注释） |
| `fmt` / `fmtTokHTML` / `fmtTok` | 1122–1142 | — | 中文万亿/亿/万单位 |
| `animateNumTo` / `animateNum` | 1143–1172 | `el.dataset.num`、`#ovTotal` 等 | `REDUCED`（1142）下跳过动画 |
| `fmtTime` / `relTime` | 1178–1182 | — | 本地化时间 |
| `segGet` / `segSet` + `SEG_VALID` | 1185–1206 | `localStorage ui.seg.*` | 白名单校验（1192） |
| `empty` / `keyNameHTML` / `errHint` + `ERR_HINTS` | 1410 / 1424–1428 / 2306–2320 | — | 错误码→人话映射（9 条） |

**区 2 外壳 / 导航 / 主题 / 玻璃**

| 函数 | 行号 | DOM | 接口 |
| --- | --- | --- | --- |
| `segSlide` + 文档级监听 | 936–957 | `.seg`、`.seg-ind`、`button.active` | —（量 `offsetWidth/offsetLeft`，隐藏 tab 里直接 return，937） |
| `switchTab` | 958–974 | `.seg button[data-tab]`、`.tabpane` | 副作用调用 `loadRisk()`（963）、`loadModelsConfig()`（965） |
| `isDarkTheme`/`currentTheme`/`applyTheme`/`renderThemeChips` | 3118–3149 | `html[data-theme]`、`#themeChips` | `localStorage wapi_theme`；`applyTheme._t`（3135） |
| `glassOpts` / `tuneGlass` / `initGlass` | 3151–3171 | 全部 `.hyalite` | `Hyalite.supported()`、`Hyalite.watch`、`Hyalite.setOpts` |

**区 3 总览**

| 函数 | 行号 | DOM | 接口 |
| --- | --- | --- | --- |
| `RANGE` 初值 / `dpInit`/`openDatePicker`/`closeDatePicker`/`dpMove`/`dpRender`/`dpPick`/`dpClear`/`dpToday` | 1196–1292 | `#datePicker`、`#dpTitle`、`#dpGrid`、`#rangeStartBtn/#rangeEndBtn`、`#rangeStartText/#rangeEndText` | —（自绘日历，避开原生 date 控件，见 `app.css:417` 注释） |
| `setRange` / `cancelCustomRange` / `applyCustomRange` | 1311–1359 | `#rangeSeg`、`#customRange` | 调 `refreshData(true)`（1336/1345/1357） |
| `stateQs` | 1360–1374 | — | 拼 `range/start/end/limit/offset/key_id/account_id/status` |
| `refreshData` | 1375–1392 | `body.loading`、`#navAcc`、`#navKey` | `GET /state`（1378）；随后 `renderOverview/renderUsage/renderProviders/renderAccounts/renderKeys` |
| `refresh` | 1393–1409 | `#set*` 表单 | `GET /state` + `GET /v1/models`（1404，带 Bearer Key） |
| `renderOverview` | 1442–1520 | `#alertBar`、`#platformChips`、`#ovTotal/#ovReqs/#ov24/#ovAcc`、`#ovReqsFoot/#ovTokFoot`、`#modelTable tbody` | 纯渲染（入参 `LAST_STATE`） |
| `renderGuide` | 1521–1535 | `#guideCard`、`#guideSteps` | — |
| `setModelSort` | 1535–1547 | `#modelSortSeg` | — |
| `renderDonut` | 1548–1615 | `#donut`、`#donutTip` | 逐段 `stroke-dasharray` 动画（1578–1599） |
| `ymdLocal`/`setBarWindow`/`onBarSlide`/`renderBars`/`onDailyKeyChange`/`syncDailyKey`/`renderHeatmap` | 1616–1731 | `#barchart`、`#barSlider`、`#barRangeLabel`、`#dailyKey`、`#sel/#menu/#lbl-dailyKey` | —（`syncDailyKey` 用 `DOMParser` 比对 option 文本，1714–1717） |

**区 4 供应商 / 账号**

| 函数 | 行号 | DOM | 接口 |
| --- | --- | --- | --- |
| `provIcon`/`displayHost`/`deriveProviders`/`provMeta`/`renderProviders` | 1749–1838 | `#provList` | `s.providers` 缺失时按 `BUILTIN_PROVS`（1739–1745）+ accounts 推导（1763–1785） |
| `renderProvDetailHead` | 1839–1860 | `#provDetailHead`、`#customToolSettings` | — |
| `PROV_SET_BLOCKS`/`provCardOf`/`applyProvSettingsBlock`/`toolProtoValue`/`syncToolProto`/`onToolProtoChange` | 1860–1904 | `#dsSettings`/`#glmSettings`/`#kimiSettings`/`#qwenSettings`/`#customToolSettings`、`#toolProto`、`#sel-toolProto` | `POST /providers/toolproto`（1900） |
| `openProvDetail`/`closeProvDetail` | 1905–1932 | `#provList`、`#provDetail` | 触发 `loadModelsConfig()`（1915） |
| `toggleProv` / `jumpAccounts` | 2118–2128 | — | `POST /providers/toggle`（2120） |
| `renderAccounts` | 2129–2199 | `#accTable tbody`、`#provAccCount`、`.row-menu` | 纯渲染；重渲前 `closeRowMenus()` + 回填打开态（2190–2198） |
| `browserLogin` / `cleanupBrowserResidue` | 2200–2210 | — | `POST /accounts/{id}/login`、`POST /browser/cleanup`（先 `uiConfirm`） |
| `loadModelsConfig`/`modelCfgFail`/`renderModelMapBox`/`mchipHTML`/`renderProvModels`/`mchipSync`/`mchipEnter`/`toggleMChip`/`removeMChip`/`addMChip`/`parseKV`/`saveModelsConfig`/`discoverModels` | 974–1091、1006–1055 | `#modelMapBox`、`#provModelsBox`、`#mchipNew`、`.model-list`、`.model-fallback`、`.model-map`、`.model-alias` | `GET/POST /models/config`、`POST /models/discover` |
| `egressTag` / `loadRisk` | 1092–1121 | `#riskTable tbody` | `GET /risk`（1101，**未包 try/catch**，`api()` 抛错会成为未处理 rejection） |

**区 5 录制向导**（1933–2117）：`openRecordModal`（1933–1944）、`recSetFile`（1945–1962）、`recGoto`（1963–1969）、`recSyncChrome`（1970–1985）、`recNext`（1986–2003）、`recPrev`（2004–2008）、`recFirstTextPath`（2009–2013）、`recInspect`（2014–2030）、`recRenderCandidates`（2031–2048）、`recPickCand`（2049–2058）、`recRenderTextPaths`（2059–2079）、`recPickText`（2080–2087）、`recCreate`（2088–2117）。状态机 `REC`（1932）；DOM：`#recordModal`、`#recFile`、`#recPrompt`、`#recProvId`、`#recModels`、`#recStep1/2/3`、`#recSteps`、`#recBackBtn`、`#recNextBtn`、`#recCandList`、`#recTextList`；接口 `POST /recorded/inspect`（2017）、`POST /recorded/create`（2104）；前端先挡 ID 规则 `[a-z][a-z0-9_-]{1,23}`（2093）。

**区 6 Key 与接入**

| 函数 | 行号 | DOM | 接口 |
| --- | --- | --- | --- |
| `renderKeys` | 2211–2251 | `#keyTable tbody` | 渲染 `s.keys`、`s.key_usage`；末尾 `rebuildOcSel()`（2250） |
| `openKeyModal`/`createKey` | 2814–2837 | `#keyModal`、`#keyName`、`#keyResult`、`#keyGenBtn`、`#keyValue` | `POST /keys` |
| `toggleKey`/`openKeyView`/`openKeyEdit`/`renderKeyModelPicker`/`saveKeyEdit`/`delKey` | 2838–2889、2938 | `#keyViewModal`、`#keyEditModal`、`#editKeyName/#editKeyNote/#editKeyAcc/#editKeyModel` | `PUT /keys/{id}`、`DELETE /keys/{id}` |
| `openKeyDetail`/`showKeyDaily` | 2890–2917 | `#keyDetailModal`、`#kdTitle/#kdTotals/#kdModels/#kdMore` | `GET /keys/{id}/detail`（2896） |
| `exportCsv` | 2918–2937 | 临时 `<a download>` | `GET /usage/export`，**裸 `fetch`**（2927） |
| IIFE 内：`buildSnippet`/`__setLimits`/`getOcKeyOptions`/`maskKey`/`selectedKeyObj`/`rebuildOcSel`/`rebuildSnippet`/`buildClaudeSnippet`/`buildZCodeSnippet`/`onOcKeyChange`/`ocConnect`/`ocDisconnect`/`ocConnectCurrent`/`ocDisconnectCurrent`/`openOcResultModal` | 3182–3348 | `#ocKeySel`、`#ocSnippet`、`#claudeSnippet`、`#zcodeSnippet`、`#guideModels`、`#guideKeyHint`、`#guideBase`、`#wbBase`、`#wbKeyHint`、`#wbModels`、`#modelHint`、`#ocStatusTag` | `POST /keys/{id}/opencode/connect \| disconnect`（3313/3323） |

**区 7 用量**：`renderUsage`（2252–2302）、`toggleRecentStatus`（2321–2325）、`onRecentFilter`（2326–2331）、`syncRecentFilters`（2332–2375）、`recentPage`（2376–2383）。DOM：三张表 `#keyUsageTable/#accUsageTable/#recentTable` + `#recentInfo` + `#errChips` + `#recentKey/#recentAcc`（含 `#sel-/#menu-/#lbl-` 三件套）。所有行级重渲都用 `tb.dataset.sig` 比对（2266），这是 15s 轮询不闪的**唯一机制**，迁移时必须保留语义。

**区 8 设置 / 系统**：`renderSettings`（2384–2421，用 `document.activeElement` 跳过正在编辑的控件，2390–2392）；四组 `DEFAULTS`（2424–2443）+ `resetDeepSeek/Glm/Kimi/QwenSettings`（2444–2479）+ `saveGlm/Kimi/QwenSettings`（2481–2523）+ `saveDeepSeekSettings`（3010–3021）+ `saveGeneralSettings`（3022–3027）+ `clampLimit`/`bindLimitInputs`（3028–3045）；系统侧 `saveTray`（2939）、`loadSystem`（2944–2967）、`cleanUsageNow`（2968）、`saveAutostart`（2978）、`doBackup`（2984）、`showLogs`（2989）、`doShutdown`（2996–3009）。

**区 9 弹窗 / 浮层 / 表单**：`testProxy`（2520–2542，`testProxy._busy` 防重入）、`openAccModal`（2543–2576）、`editAcc`（2577）、`onEgressChange`（2581）、`useClash`（2594）、`onProviderChange`（2601）、`onAccToolProtoPick`（2618）、`saveAccount`（2736–2782，含 `__custom__` 专用分支 2747–2774）、`toggleAcc`（2783）、`checkAcc`（2784）、`checkAllAcc`（2791–2812，串行防并发）、`delAcc`（2813）、`uiConfirm`/`closeModal`/`openModal`/`ensureDisclaimer`（2622–2677）、`selEl/selBuild/selSync/selPick/selOpen/selToggle`（2680–2735）、`openRowMenu/closeRowMenus/toggleAccMenu`（3049–3114）。

---

## 2. 全局状态清单

### 2.1 模块级变量（内联脚本顶层，`let/const`）

| 变量 | 行号 | 类型 | 写入点 | 迁移归属 |
| --- | --- | --- | --- | --- |
| `TOKEN` | 846 | string | 906（登录）、918（登出） | `auth.svelte.ts`（面板已无密码，实际恒为空串） |
| `_toastTimer` | 848 | timer | 851 | `toast.svelte.ts` |
| `MODEL_CFG` | 974 | object\|null | 979、1078 | `modelsConfig.svelte.ts` |
| `REDUCED` | 1142 | boolean（只读） | — | `motion.ts` |
| `SEG_VALID` | 1185 | map | — | `seg.ts` |
| `RANGE` / `RANGE_START` / `RANGE_END` | 1196–1201 | string | 1328/1350/1268/1274/1331/1353 | `ui.svelte.ts` |
| `LAST_STATE` | 1202 | object\|null | 1382 | `state.svelte.ts`（面板唯一数据源） |
| `DP_TARGET` / `DP_VIEW` | 1205 | string/object | 1214/1218/1237 | `DatePicker.svelte` 局部 |
| `RANGE_BEFORE_CUSTOM` | 1311 | string\|null | 1318/1327/1341 | `RangeBar` 局部 |
| `ALERT_INFO_GONE` / `ALERT_WARN_GONE` | 1430–1432 | array | 1435 | `alerts.svelte.ts`（local/session 分离） |
| `MODEL_SORT` | 1535 | string | 1537 | `ui.svelte.ts` |
| `DONUT_COLORS` | 1543 | array | — | `charts/palette.ts` |
| `BAR_DATA` / `BAR_WIN` / `BAR_OFFSET` / `DAILY_KEY` / `BAR_SCROLL_SIG` | 1621 | mixed | 1625/1628/1632/1696/1698/2913/2915 | `DailyChart` store |
| `KEY_DAILY` / `KEY_NAMES` | 1622 | object | 1708/1723 | 由 `/state.usage` 派生，建议 `$derived` |
| `DETAIL_PROV` / `LAST_PROVIDER_NAMES` | 1737–1738 | string/object | 1906, 1919（`LAST_PROVIDER_NAMES` 写入 1804） | `ui.svelte.ts` + `$derived` |
| `BUILTIN_PROVS` | 1739 | const | — | `providers/catalog.ts` |
| `PROV_ICON_SVG` | 1748 | const（~6KB SVG） | — | `providers/icons.ts`（建议按需 import，别进首屏 chunk） |
| `PROV_SET_BLOCKS` | 1860 | const | — | `providers/settingsMap.ts` |
| `REC` | 1932 | object | 1934/1953/2019… | `RecordWizard` 局部 |
| `RECENT_LIMIT/OFFSET/KEY/ACC/STATUS` | 2303–2304 | mixed | 2322–2329, 2381 | `usageFilter.svelte.ts` |
| `ERR_HINTS` | 2306 | array | — | `errors.ts` |
| `DEEPSEEK_DEFAULTS`/`GLM_DEFAULTS`/`KIMI_DEFAULTS`/`QWEN_DEFAULTS` | 2424–2443 | const | — | `settingsDefaults.ts` |
| `ACC_TOOL_DIRTY` | 2617 | boolean | 2565/2618/2758 | `AccountModal` 局部 |
| `_confirmResolve`/`_confirmYes`/`_disclaimerResolve` | 2620–2621 | promise | 2625–2649 | `ui/Confirm.svelte`（`$state` 化） |
| `CHECKING_ALL` | 2790 | boolean | 2795/2807 | `accounts.svelte.ts` |
| `KEY_CREATING` | 2819 | boolean | 2824/2829 | `KeysTab` 局部 |
| `EDIT_KEY_ID` / `EDIT_KEY_MODELS` | 2839–2840 | string/array | 2852, 2866 | `KeyEditModal` 局部 |
| `_POLL_TIMER` | 2995 | timer | 3003/3375 | `App.svelte` `$effect` |
| `_guardClick` | 3104 | boolean | 3101/3109 | `rowMenu.ts` |
| `THEMES` | 3118 | const | — | `theme.ts` |
| IIFE 闭包：`OC_SNIP`/`LIMITS`/`OC_SELECTED_KEY` | 3177–3178/3236 | mixed | 3262/3229/3253/3304 | `snippets.ts` + `integration.svelte.ts` |

函数级静态（易漏）：`testProxy._busy`（2525–2526/2540）、`applyTheme._t`（3135–3136）。

### 2.2 事件绑定（12 个全局 + 5 个元素级）

| 行号 | 目标 | 事件 | 行为 | 迁移落点 |
| --- | --- | --- | --- | --- |
| 951 | `document` | click | 委托 `.seg` → `segSlide` | `ui/Seg.svelte`（`use:` action，或全局一次） |
| 955 | `window` | resize | 全部 `.seg` 重算指示层 | `Seg` 内部 `svelte:window` |
| 956 | `document.fonts` | ready | 字体就绪后重算（首屏量不到宽度） | 同上 |
| 1294 | `document` | mousedown | 点外部关日历 | `DatePicker` |
| 1303 | `document` | keydown | Esc 关日历 | `DatePicker` |
| 1308 | `window` | scroll（passive） | 关日历 | `DatePicker` |
| 1309 | `window` | resize | 关日历 | `DatePicker` |
| 2725 | `document` | mousedown | 关 `.sel.open` | `ui/Select.svelte` |
| 2730 | `document` | keydown | Esc 关下拉 → 否则关最上层 modal | `ui/Select` + `ui/Modal` |
| 3048 | `document` | DOMContentLoaded | `renderThemeChips` | `SettingsTab` `onMount` |
| 3105 | `document` | keydown | Esc 关行菜单 | `rowMenu.ts` |
| 3108 | `document` | click | 关行菜单（`_guardClick` 保护本次） | 同上 |
| 3113 | `window` | scroll（capture） | 行菜单脱位即收 | 同上 |
| 3114 | `window` | resize | 同上 | 同上 |
| 1604/1612 | `svg .donut-seg` | mouseenter/leave | 环形提示 | `charts/Donut.svelte` |
| 3041/3042 | `#set*` 输入 | change/blur | `clampLimit` | `bind:value` + `$derived` |

内联事件属性：markup 里 **94 个 `onclick` / 11 个 `onchange` / 1 个 `oninput` / 1 个 `onkeydown`**；JS 生成的 HTML 字符串里 **29 个 `onclick` / 6 个 `onchange` / 1 个 `onkeydown`**（统计命令见 §9）。这些是迁移中最容易漏的行为面：`onclick="openKeyDetail('${jsq(id)}')"` 这类「引号 + 转义」模式（1177 的 `jsq` 就是为它写的）在 Svelte 里应变成真正的闭包回调，`jsq` 可整体删除。

### 2.3 定时器 / 轮询 / 流

- **轮询**：`_POLL_TIMER = setInterval(…, 15000)`（3375–3380），三重闸门：`document.hidden`（3376）、`#mainView` 隐藏（3377）、`body.modal-open`（3378）。退出程序时手动 `clearInterval`（3003）并盖静态遮罩（3004–3008）。
- **一次性 timeout 7 处**：852（toast 收起）、911（默认密码提示）、2575/2818（弹窗聚焦 30ms）、2662（openModal 聚焦兜底）、2934（`URL.revokeObjectURL` 3s）、3136（主题淡出 460ms）。
- **rAF 5 处**：953（seg 动画）、962（切页后重排）、1164（数字滚动）、1592（环形二次帧启动 transition）、3370（首屏 seg 初始化）。
- **无 SSE / WebSocket / ReadableStream**：`grep -n "WebSocket|EventSource|text/event-stream|ReadableStream" webai2api/web/index.html` 无输出。面板是纯轮询；只有 `/v1` 数据面在 sidecar 侧流式（不属于本端）。

### 2.4 存储键与 window 全局

- `localStorage`：`wapi_token`（846/906/918）、`ui.seg.<id>`（1192/1195）、`ui.seg.customRange`（1199/1353）、`wapi_alert_gone`（1431/1438）、`wapi_disclaimer_agreed`（2674–2675）、`wapi_theme`（14/3131）。
- `sessionStorage`：`wapi_alert_gone`（1432/1437）。
- `window.*` 写入 11 处：`__setLimits`（3228）、`__wbKey`（3277）、`onOcKeyChange`（3302）、`rebuildOcSel`（3332）、`rebuildSnippet`（3333）、`ocConnect`（3334）、`ocDisconnect`（3335）、`ocConnectCurrent`（3336）、`ocDisconnectCurrent`（3337）、`__setSnippet`（3354）、`__lastModels`（3356）。
  其中 `window.__setLimits` / `window.__setSnippet` 被 `refresh()`（1400/1403）跨区调用，`window.rebuildOcSel` 被 `renderKeys`（2250）调用——这是**内联脚本两段耦合的实证**（3473 行文件里 IIFE 内函数只能靠 window 暴露给前面的 `renderKeys`）。Svelte 化后这些全部变成模块 import，`window.` 归零。

---

## 3. 接口调用点

### 3.1 6 处 `fetch(`（任务书点名的 6 处，逐条给字段与错误处理）

| # | 行号 | 方法/路径 | 字段 | 错误处理 | 备注 |
| --- | --- | --- | --- | --- | --- |
| 1 | 870 | `GET/POST/PUT/DELETE /admin/api` + `path` | 头 `X-Admin-Token`（867）；有 body 时 `Content-Type: application/json` + `JSON.stringify`（868） | 网络异常→`toast('网络错误：…')` 且 **rethrow**（871）；`401`→`showLogin()` + throw `'未登录'`（872）；非 JSON→throw `'服务异常（HTTP n）'`（875） | **不收口 `j.ok`**——业务失败由调用方 `apiOk` 决定（880–883） |
| 2 | 889 | `GET /admin/api/login/mode` | 无鉴权头 | 整段 `try{…}catch(e){}` **静默吞**（892） | 登录页自动勾选免密用；面板已无密码（`admin_api.py:145`），属死路径 |
| 3 | 902 | `POST /admin/api/login` | `{password, no_password}` | 先 `try j=r.json()` 容错（904）；`j.ok` 才进主界面；否则 `toast(j.error \|\| '登录失败（HTTP n）')`（914）；外层 catch toast 网络错误（915） | 成功时写 `wapi_token`（906） |
| 4 | 908 | `POST /admin/api/settings` | `{no_password_login:'true'}` + `X-Admin-Token` | `try{…}catch(e){}` 完全吞（908 行末） | 免密开关落库；失败不影响登录 |
| 5 | 1404 | `GET /v1/models` | 头 `Authorization: Bearer <启用中的 Key 明文>`（1402–1404） | **不查 `r.ok`**；只 `if(j&&j.data)`（1406）；整段 `catch(e){}` 吞（1408） | 用于给接入片段填模型清单 |
| 6 | 2927 | `GET /admin/api/usage/export` + `qs` | 头 `X-Admin-Token`；qs 含 `range/start/end/status/key_id/account_id`（2919–2925） | `!r.ok`→`toast('导出失败')`（2928）；异常→`toast('导出失败')`（2936）；成功 blob→`<a download>`，3s 后 revoke（2930–2934） | 唯一「二进制响应」调用，`openapi-fetch` 需 `parseAs:'blob'` |

### 3.2 `api()` 的 40 个调用点 → 25 个唯一端点

方法分布 **POST 26 / GET 8 / PUT 4 / DELETE 2**（`scan_api2.mjs`）。路径与后端路由对得上（`docs/refactor/openapi.json` 有 54 paths / 59 operations，其中 39 条 admin path）。前端从未调用的后端路由 **7 条**：

- `POST /admin/api/accounts/check-all`（`admin_api.py:673`）——前端自己串行循环（2791–2812）
- `GET /admin/api/providers`（`admin_api.py:397`）、`GET /admin/api/accounts/{id}/login`（`admin_api.py:773`）
- `GET /admin/api/sessions`（`admin_api.py:799`）、`POST /admin/api/sessions/purge`（`admin_api.py:840`）
- `GET /admin/api/keys/{id}/accounts-today`（`admin_api.py:991`）
- `GET /admin/api/system/errors`（`system_api.py:140`）

另：`/admin/api/login`、`/login/mode`、`/logout` 虽然有调用点，但面板启动直接 `api('/state')` 成功即进主界面（3373–3374），登录分支只在 401 时兜底。

---

## 4. 迁移方案：Svelte 5 + TypeScript

### 4.0 先纠正一个前提（否则方案会写空）

任务书建议 `openapi-typescript + openapi-fetch`。实测该契约**生成不出实体类型**：`docs/refactor/openapi.json`（OpenAPI 3.1.0，`webai2api` 0.1.53）里 `components.schemas` 只有 `HTTPValidationError`/`ValidationError` 两个壳，59 个 operations 全部缺 `response_model`，`requestBody` 为 0；`/admin/api/state`、`/admin/api/keys`、`/admin/api/settings`、`/v1/models` 的 200 schema 都是 `{}`（本次用 node 直接读该 json 验证）。`docs/refactor/05-openapi.md:24` 的原话：「只能产出 paths 的 URL/方法表，产不出任何实体类型」。

=> 落点调整为：**`openapi-typescript` 只用来锁「路径 + 方法 + query 名」；实体类型由手写 zod schema 提供，并用它做运行时校验**。这样两端各自职责清楚：路径拼错在编译期报错，字段漂移在运行时被 zod 抓住（并把错误送到控制台，而不是变成 `undefined is not a function`）。

### 4.1 目录结构（新目录，不动既有 `webai2api/web/`）

```
panel/                          # 新增：Svelte 5 + TS 工程（与 webai2api/web 并存，切换由端 A 决定）
  index.html                    # 只保留：theme bootstrap(9-26) + app.css link + hyalite.js + module entry
  vite.config.ts
  src/
    main.ts
    App.svelte
    lib/
      api/client.ts             # openapi-fetch + token + 401 中间件 + okOrThrow
      api/schema.d.ts           # openapi-typescript 生成（paths 表）
      api/zod.ts                # 手写实体 schema（State/Key/Account/Provider…）
      state/ui.svelte.ts
      state/state.svelte.ts
      state/toast.svelte.ts
      persist.ts                # segGet/segSet 等价物（ui.seg.*）
      format.ts                 # fmt/fmtTok/fmtTime/relTime（1122-1182 平移）
      errors.ts                 # ERR_HINTS/errHint（2306-2320）
      rowMenu.ts                # openRowMenu/closeRowMenus（3049-3114）
      glass.ts                  # hyalite 封装（3151-3171）
    ui/  Seg.svelte  Select.svelte  Modal.svelte  Confirm.svelte
         Toast.svelte  DatePicker.svelte  RowMenu.svelte
    tabs/OverviewTab.svelte …（见 4.2）
    charts/Donut.svelte  Bars.svelte
    providers/ProviderList.svelte …（见 4.2）
```

### 4.2 组件切分（15 个业务组件；5 个 `ui/` 原语不计入）

| # | 组件 | 职责 | 对应现有 DOM（行号） | 承接函数（行号） | 接口 |
| --- | --- | --- | --- | --- | --- |
| 1 | `App.svelte` | 外壳：登录兜底视图、tab 容器、全局 toast/confirm、**唯一轮询** | 31–39、41–70、554、747–759、829 | `showLogin/showMain`(884)、`ensureDisclaimer`(2670)、`switchTab`(958)、`uiConfirm`(2622)、`closeModal/openModal`(2636/2652) | `GET /state`，15s 轮询（3375–3380） |
| 2 | `tabs/OverviewTab.svelte` | 总览页容器（4 张卡） | 72–172 | `renderOverview`(1442)、`renderGuide`(1521)、`dismissAlert`(1434) | 消费 `/state` |
| 3 | `tabs/overview/RangeBar.svelte` | 范围胶囊 + 自定义区间 + 自绘日历 | 81–114、831–843 | `setRange`(1312)、`cancel/applyCustomRange`(1338/1347)、`dp*`(1207–1292) | 触发 `refreshData`(1375) |
| 4 | `tabs/overview/ModelUsageCard.svelte` | 环形图 + 模型表 + 排序胶囊 | 128–148 | `renderDonut`(1548)、`setModelSort`(1536)、`animateNumTo`(1143) | — |
| 5 | `tabs/overview/DailyChartCard.svelte` | 每日柱状 + Key 下拉 + 滑窗 | 149–171 | `renderBars`(1635)、`setBarWindow`(1624)、`onBarSlide`(1631)、`syncDailyKey`(1700)、`renderHeatmap`(1721) | — |
| 6 | `tabs/ProvidersTab.svelte` | 供应商页容器：列表⇄详情、风险表 | 175–367 | `renderProviders`(1799)、`loadRisk`(1098)、`jumpAccounts`(2125) | `GET /risk` |
| 7 | `tabs/providers/ProviderList.svelte` | 平台行 + 启用开关 + 录制徽标 | 184–189 | `provIcon`(1749)、`deriveProviders`(1763)、`displayHost`(1755) | — |
| 8 | `tabs/providers/ProviderDetail.svelte` | 详情头 + 账号表 + 行菜单 | 190–199 | `renderProvDetailHead`(1839)、`renderAccounts`(2129)、`openRowMenu`(3049) | — |
| 9 | `tabs/providers/ProviderSettings.svelte` | 模型 chips + 4 平台设置块 + 自定义站工具协议 | 200–354（含 207–242/244–272/274–302/304–332/335–354） | `renderProvModels`(1011)、`saveModelsConfig`(1064)、`discoverModels`(1081)、`applyProvSettingsBlock`(1866)、`onToolProtoChange`(1896) | `GET/POST /models/config`、`POST /models/discover`、`POST /providers/toolproto` |
| 10 | `tabs/KeysTab.svelte` | Key 表 + 生成/查看/编辑/详情 4 个弹窗 | 369–378、646–730 | `renderKeys`(2211)、`createKey`(2820)、`openKeyView/Edit/Detail`(2841/2849/2890)、`saveKeyEdit`(2880)、`exportCsv`(2918) | `/keys`、`/keys/{id}/detail`、`/usage/export` |
| 11 | `tabs/IntegrationCards.svelte` | OpenAI 兼容 / Anthropic 兼容 片段生成与复制 | 379–437 | IIFE `buildSnippet/buildClaudeSnippet/buildZCodeSnippet/rebuildSnippet/ocConnect/ocDisconnect`(3182–3348) | `POST /keys/{id}/opencode/connect \| disconnect`、`GET /v1/models` |
| 12 | `tabs/UsageTab.svelte` | 三张用量表 + 最近请求筛选/翻页/错误 chips | 440–481 | `renderUsage`(2252)、`syncRecentFilters`(2332)、`recentPage`(2376)、`toggleRecentStatus`(2321) | `/state.recent*` |
| 13 | `tabs/SettingsTab.svelte` | 外观/通用/模型映射/关于 + 系统维护 | 483–552 | `renderSettings`(2384)、`saveGeneralSettings`(3022)、`loadSystem`(2944)、`cleanUsageNow`(2968)、`doBackup`(2984)、`showLogs`(2989)、`doShutdown`(2996)、主题组(3118–3149) | `POST /settings`、`/system/*` |
| 14 | `modals/AccountModal.svelte` | 添加/编辑账号（含自定义站、出口代理、工具协议） | 556–644 | `openAccModal`(2543)、`saveAccount`(2736)、`onProviderChange`(2601)、`onEgressChange`(2581)、`testProxy`(2520) | `POST /accounts`、`PUT /accounts/{id}`、`POST /providers/custom`、`POST /proxy/test` |
| 15 | `modals/RecordWizard.svelte` | HAR 三步向导 | 781–827 | 1933–2117 全组 | `POST /recorded/inspect\|create` |
| — | `ui/Seg.svelte` | 胶囊段选 + 滑动指示层 | 任意 `.seg` | `segSlide`(936)、`segGet/segSet`(1191) | — |
| — | `ui/Select.svelte` | 苹果风下拉（包装原生 select） | `#sel-*`/`#menu-*`/`#lbl-*` 全组 | 2680–2735 | — |
| — | `ui/Modal.svelte` / `ui/Confirm.svelte` | 弹窗底座 + Promise 化确认 | 747–759 等 | `openModal/closeModal`(2652/2636)、`uiConfirm`(2622) | — |
| — | `ui/Toast.svelte` | 单条 toast（1800ms） | 829 | `toast`(849) | — |
| — | `ui/RowMenu.svelte`（或 `rowMenu.ts` action） | body 级浮层菜单 + 定位 | `.row-menu` | 3049–3114 | — |

### 4.3 状态管理（runes）

- 单例 store 用类 + `$state` 字段（Svelte 5 惯用法），导出的是对象本身，不是 `writable`：

```ts
// lib/state/ui.svelte.ts
class UiState {
  tab = $state<'overview'|'accounts'|'keys'|'usage'|'settings'>('overview');
  range = $state('today'); rangeStart = $state(''); rangeEnd = $state('');
  modelSort = $state('token'); barWin = $state(14); barOffset = $state(0); dailyKey = $state('');
  detailProv = $state('');
  recent = $state({ limit: 50, offset: 0, key: '', acc: '', status: '' });
  constructor() { const s = segGet('tabs','overview'); this.tab = s; }  // 等价 segGet(3365)
}
export const ui = new UiState();
```

- 派生量全部 `$derived`，不要再用「渲染函数里顺手算」：`navAcc`/`navKey`（1383–1386）、`RANGE_LABEL`（1412–1423）、`visibleAccounts`（2134 的过滤 + 2139–2146 的 rank 排序）、`colorMap`（1498–1503）、`providerRows`（1806–1830 的 `__sig` + HTML 拼接）。
- `tb.dataset.sig` 那套「签名比对防闪」在 Svelte 里**自动消失**（keyed `{#each}` 只 patch 变化行）；但要注意它顺带解决的「悬停态每轮闪掉」（2264–2265 注释）与 `no-anim` 首轮动画抑制（1834、2193）——迁移时用 `{#key sig}` 或 CSS `@starting-style` 重新表达，不能什么都不做。
- 轮询放进 `App.svelte` 的 `$effect`，返回清理函数：

```ts
$effect(() => {
  const t = setInterval(() => {
    if (document.hidden) return;                       // 3376
    if (document.body.classList.contains('modal-open')) return; // 3378
    void refreshData();
  }, 15000);
  return () => clearInterval(t);                        // 等价 3003
});
```

- 持久化用 `$effect` 写 `ui.seg.*`（替换 1195 的 `segSet`），读取仍在构造时做一次（1191–1206 语义），白名单 `SEG_VALID` 保留。

### 4.4 API 层落点

```ts
// lib/api/client.ts
import createClient from 'openapi-fetch';
import type { paths } from './schema';           // openapi-typescript 产出
import { stateSchema } from './zod';             // 手写实体 schema（见下）

export const raw = createClient<paths>({ baseUrl: '' });

raw.use({
  onRequest({ request }) {
    const t = localStorage.getItem('wapi_token') || '';
    if (t) request.headers.set('X-Admin-Token', t);   // 866-868
    return request;
  },
  onResponse({ response }) {
    if (response.status === 401) { showLogin(); }     // 872
    return response;
  },
});

// 业务级 ok 收口，替代 apiOk(880-883)
export function okOrThrow<T extends { ok?: boolean; error?: string }>(j: T): T {
  if (j && (j.ok === undefined || j.ok)) return j;
  throw new Error(j?.error || '操作失败');
}
```

- 生成命令（离线，用已导出的契约，不启服务）：
  `npx openapi-typescript docs/refactor/openapi.json -o panel/src/lib/api/schema.d.ts`
  若要拿最新契约：`.venv-p0/Scripts/python.exe tools/export_openapi.py --json …`（同 `05-openapi.md` 的生成方式）。
- 因为 200 schema 是 `{}`，`openapi-fetch` 的返回体类型是 `unknown`；**每个端点配一个 zod schema 并 `parse`**：

```ts
// lib/api/zod.ts（字段来自 /state 的真实消费点，逐条有出处）
export const accountSchema = z.object({
  id: z.string(), name: z.string(), provider: z.string(),
  enabled: z.boolean(), health: z.enum(['ok','expired','error','']).catch(''),
  has_token: z.boolean().default(false), has_device: z.boolean().default(false),
  has_settings: z.boolean().default(false), has_cookie: z.boolean().default(false),
  egress: z.string().default('system'), profile: z.record(z.any()).default({}),
});
export const stateSchema = z.object({
  ok: z.boolean().optional(),
  accounts: z.array(accountSchema),
  keys: z.array(z.object({ id: z.string(), name: z.string(), key: z.string(),
    enabled: z.boolean(), accounts: z.array(z.string()).default([]),
    models: z.array(z.string()).default([]), created_at: z.number().optional(),
    last_used_at: z.number().optional() })),
  usage: z.object({ total: z.record(z.number()).default({}),
    last24h: z.record(z.number()).default({}),
    by_model: z.array(z.record(z.any())).default([]),
    by_key: z.array(z.record(z.any())).default([]),
    by_account: z.array(z.record(z.any())).default([]),
    daily: z.array(z.record(z.any())).default([]),
    daily_by_key: z.array(z.record(z.any())).default([]),
    errors: z.array(z.record(z.any())).default([]) }),
  providers: z.array(z.record(z.any())).optional(),
  recent: z.array(z.record(z.any())).default([]),
  recent_total: z.number().default(0), recent_limit: z.number().default(50),
  recent_offset: z.number().default(0),
  settings: z.record(z.string()).default({}),
  cooldowns: z.record(z.number()).default({}),
  key_usage: z.record(z.any()).default({}),
  account_recent_errors: z.record(z.any()).default({}),
  version: z.string().optional(),
}).passthrough();
```
  字段依据：`accounts[].profile.email/phone/nickname`（2149）、`health`（2151–2154）、`has_*`（2147）、`cooldowns`（2131/2155）、`login[id].status`（2157–2162）、`account_recent_errors`（2167）、`key_usage[id].today`（2217）、`usage.errors`（2256）、`recent_total/limit/offset`（2294–2296）、`model_providers`（2870）、`settings.*`（2394–2420）。
- 兜底策略：`stateSchema.safeParse` 失败时**保留上一份 state**并 toast 一次（等价于 `if(!s||!s.ok) return`，1381），避免整页白屏。

### 4.5 迁移顺序（每步都能单独验收）

1. **冻结契约**：把 §9 三个扫描脚本接进 CI（`node docs/refactor/tools/scan_frontend.mjs` 等），任何 DOM id / 端点 / 函数数漂移都报 diff。产出基线：198 id、25 端点、6 fetch。
2. **API 层 + zod**：新目录先只做 `client.ts`/`zod.ts`，用录制的 `/state` 样本（从 `data/` 只读复制一份到 `panel/fixtures/`，脱敏）跑单测；不改 `index.html`。
3. **原语**：`Seg`/`Select`/`Modal`/`Toast`/`DatePicker`/`RowMenu`。验收：键盘 Esc 层级（2730–2734 顺序：下拉 → modal）、点外关闭、`segSlide` 隐藏 tab 不量尺寸（937）。
4. **总览页**：RangeBar → ModelUsageCard → DailyChartCard → OverviewTab。验收：15s 轮询下悬停不闪、数字滚动动画、环形首帧动画、`prefers-reduced-motion` 全静音（CSS `app.css:897–900` + `REDUCED` `index.html:1142`）。
5. **供应商/账号页**：列表 → 详情 → 设置块 → 行菜单。验收：轮询重渲时打开中的 `⋯` 菜单不丢（2190–2198）、`provList` 首轮动画只播一次（1834）。
6. **Key/接入、用量、设置**：片段生成改为纯函数 + `$derived`（去掉 `window.__lastModels/__setSnippet` 双向依赖）。
7. **切换挂载**：`index.html` 只留 9–26 行主题脚本 + 27 行 hyalite + `<script type="module" src="/admin/static/panel.js">`，删除 845–3382；由端 A 改 `app.py:222-233` 的 `panel` 文件名（该文件不在本端改动范围）。

---

## 5. 风险：玻璃效果、首屏、WebView2

### 5.1 玻璃（hyalite + backdrop-filter）在 Svelte 下怎么保

现状机制（三条，缺一不可）：

- CSS 侧：`backdrop-filter: var(--hyalite, blur(var(--glass-blur)) saturate(180%))` + `box-shadow: var(--hyalite-edge, none)`——`.tabs-bar`（`app.css:149–152`）、`.card`（`app.css:227–230`）、`.sel-menu`（`app.css:682–684`）、`.row-menu`（`app.css:859–860`）。未注入 `--hyalite` 时自动退化成普通磨砂。
- JS 侧：`initGlass()` 立刻 `Hyalite.watch(document.body,'.hyalite',… )`（`index.html:3166–3171`），主题切换时 `Hyalite.setOpts(glassOpts(dark))`（`index.html:3160–3165`）。
- 引擎能力门：`supported()` 要求「CSS 支持 `url(#…)` 的 backdrop-filter」**且**「Chromium 引擎」（`hyalite.js:790–803`）。不支持时**什么都不写**，CSS 兜底生效（`hyalite.js:674` 注释、`hyalite.js:589`）。

Svelte 下的保留方式（三选一，推荐 A）：

- **A. `use:glass` action（推荐）**：每个玻璃元素 `use:glass={{dark}}`，action 里 `Hyalite.attach(node, glassOpts(dark))`，`destroy` 时 `Hyalite.detach(node)`（`hyalite.js:673/682`）。好处：生命周期与组件严格对齐，tab 切换时该销毁就销毁，不会在 `body` 上挂一个常驻 `MutationObserver` 反复 reconcile；`setOpts` 仍可全局调（`hyalite.js:764`）。
- **B. 全局 `watch`**：在 `App.svelte` 的 `onMount` 里 `const w = Hyalite.watch(document.body,'.hyalite',glassOpts(dark)); return () => w.stop()`。可行——`watch` 会吃到新增节点、移除节点、`class` 变化（`hyalite.js:739–748`，`attributeFilter:['class']`），Svelte 换 DOM 也能自动 attach/detach。代价：每次 tab 切换都触发 `buildMap`（`hyalite.js:258`）+ `buildFilter`（`:393`），元素多时首帧抖。
- **C. 静态元素 watch + 动态元素 action**：常驻的 `.tabs-bar`/`.card` 用 B，弹窗/行菜单用 A。折中但要多维护一条规则。

必须避开的坑：

- **别把 `app.css` 改成 Svelte scoped style**。这 1,145 行里有大量 id/后代选择器（`#accTable tbody tr` 动画 `app.css:876–886`、`html[data-theme=dark] .tabs-bar` `app.css:157`、`.row-menu` 定位 `app.css:852–871`），scoped 化会给选择器加属性哈希，直接失效。做法：`app.css` 原样全局引入，新组件只写自己的局部 class。
- **`--hyalite` 是内联样式**（`hyalite.js` 用 `el.style.setProperty(VAR,…)`，见 `:589`）。Svelte 的 `style:` 指令不会覆盖它（都写同一个 style 属性），但如果给同一元素写 `style="..."` 静态串，可能被 Svelte 的 style 更新覆盖——玻璃元素不要手写 `style` 属性。
- **`setOpts` 是异步批处理**（每帧 ≤8ms，`hyalite.js:764–780`），主题切换时别立刻读 `info()` 判断完成。
- **玻璃层数**：`MAX_MAP_PX = 320000`、`MAX_IDLE_MAPS = 24`（`hyalite.js:169/172`）——大卡片会被降采样，视觉上比小卡「薄」，这是既有观感，不要试图通过放大 bevel 修。

### 5.2 首屏渲染

- **主题闪白**：9–26 行的同步 IIFE 必须在 CSS **之前或同时**执行完（它只改 `document.documentElement` 的 `data-theme`）。Vite 的 `index.html` 里把它原样放在 `<head>` 最前，且**不要**改成 `type="module"`（module 是 defer，会晚于首次绘制）。现存实现已经是这个顺序（9–26 在 8 行的 css link 之后、27 行 hyalite 之前——严格说 css 先到，但 `data-theme` 只影响变量取值，首帧仍是同一帧解析，不闪）。
- **CSS 顺序**：`app.css` 必须在 body 渲染前到（`app.py:241` 的 `_NoCacheStatic` 已加 `no-cache`，`app.py:232` 的 HTML 是 `no-store`）。SPA 版应让 Vite 产出 `assets/app-[hash].css` 并在 `<head>` 里 `<link rel="stylesheet">`，**不要**用 JS 动态注入。
- **字体**：`segSlide` 依赖字体就绪后重量（956 行 `document.fonts.ready`）。Svelte 里在 `App` 的 `onMount` 保留这一句，否则首屏胶囊指示层宽度是错的。
- **首屏数据**：现状是 `body.loading`（3374）+ 骨架（`#provList` 的 `.prov-sk`，185–188）+ 数字 shimmer（`app.css:888–891`）。迁移保留「先 `/state` 再一次 `refresh()`」的两段式（3374），不要合并成一个大 await，否则首屏多等一个 `/system` + `/v1/models`。
- **代码分割**：`PROV_ICON_SVG`（1748，单行约 6KB SVG path）与 hyalite 的 SVG 滤镜都是首屏负担。前者按平台懒加载（详情页才需要全部图标），后者本来就是外部脚本、可缓存（现在带 `?v=0.1.53.4`，8/27 行两处硬编码，构建时应由 hash 取代）。

### 5.3 WebView2 兼容

先校准事实：**面板当前不由 WebView2 承载**——`run.py:364–367` 用 `webbrowser.open(admin_url)` 交给系统默认浏览器；WebView2 只用于登录窗（`login_webview.py:485/674`）和千问中继（`qwen_relay.py:710/834`）。但面板 UI 的历史约束是照 WebView2 写的，两条注释是硬证据：`app.css:417`「自绘日历（避免原生 date 控件在 WebView2 里卡顿）」、`app.css:617`「原生 select 在 WebView2 里是系统控件，无法美化」。所以「WebView2 兼容」= 不得把这些替换回原生控件，且要假定嵌入方可能是旧版 WebView2 Runtime。

具体风险与处置：

1. **`hyalite.supported()` 的引擎嗅探可能把 WebView2 判成不支持**。判定二选一（`hyalite.js:797–799`）：`navigator.userAgentData.brands` 含 `Chromium`，否则回落到 `UA 含 Chrome/\d+` **且** `navigator.vendor` 含 `Google Inc`。WebView2 的 UA 通常含 `Edg/…` 与 `Chrome/…`，但 `vendor` 在部分嵌入场景是空串 → 判定为不支持 → 玻璃静默降级为 CSS 磨砂（功能不坏，但「液玻璃」观感丢失，且**没有任何报错**）。
   **处置**：在 SPA 的 `index.html` 上加 `<html data-hyalite="force">`（`hyalite.js:794–795` 明确支持该开关），或首屏后 `Hyalite.force(true)`（`:804`）。代价是不支持时也不会退化——所以只在确认目标运行时是 Chromium ≥ 某版本时开。
2. **`backdrop-filter` 成本**：`.modal` 用了 `blur(40px)`（`app.css:537–538`），而 `.modal-bg` 刻意不加模糊（`app.css:526` 注释：「全屏 backdrop-filter 是点『添加账号』卡顿的元凶」）。迁移后**不要**给遮罩加毛玻璃，也不要给 `.modal-bg` 套 `hyalite`。
3. **`position:sticky` + 玻璃**：`.tabs-bar` 是 `sticky top:10px`（`app.css:143–144`）。Svelte 组件化后如果给外层加 `overflow:hidden` 或 `transform`，sticky 会失效、且 `backdrop-filter` 会改变包含块导致定位漂移。外壳容器不许加 `overflow` 裁剪。
4. **原生控件**：`<input type="range" id="barSlider">`（169）与 `<select class="sel-native">`（152 等）在 WebView2 上是系统控件样式。前者现状直接暴露（未美化），后者已用 `ui/Select` 包装（2680–2735）。迁移时保持「原生 select + 自绘菜单」结构，别换成 `<div role="listbox">`（会丢 `dispatchEvent(new Event('change'))`（2713）这条与既有 `onchange` 的契约）。
5. **`AbortSignal.timeout` / `userAgentData` 的可用性**：面板自己没用 `AbortSignal.timeout`（只有插件 sidecar 用，`sidecar.mjs:190`），但 hyalite 用了 `userAgentData`（`:797`）——旧内核走 else 分支，不会抛。保持 `try/catch` 包裹（现状 `supported()` 整段有 try，`:793–801`）。

---

## 6. 插件：生命周期与握手（逐步 `文件:行`）

### 6.1 从宿主到 sidecar 的完整链路

1. **入口导出**：`WebAI2API = (input, options) => makeHooks(input, options)`（`plugin/index.mjs:678`），`_internal` 暴露 `makeHooks/makeRuntime/PLATFORMS/PLATFORM_ORDER`（`:680`）——测试靠它注入假实现（`test/runtime.test.mjs` 等）。
2. **选项合并优先级**：`input.magpie.option(COMBINED_ID,key)` → `options[key]` → `input.magpie.options[key]` → 默认值（`index.mjs:44–49`）。
3. **实例键（去重）**：`[input.directory || process.cwd(), options.baseUrl||'', port||18321].join('|')`（`index.mjs:70–74`）；`sharedSidecars` 是模块级 `Map`（`:31`），并发只起一个（`:33–41`，失败即删键，下次可重试）。
4. **固定外部实例**：若同时给了 `baseUrl` 与 `token`，直接返回 `{baseUrl, token}`，**不 spawn**（`index.mjs:77–84`）。
5. **热启动**：`getSidecar().catch(()=>{})`（`:95`）——宿主一加载插件就开始拉 sidecar，失败静默，等第一次请求再暴露。
6. **掉线重置**：`resetSidecar()` 只在**非固定 baseUrl** 时删缓存并重新 `ensureSidecar`（`:98–101`）。
7. **端口选择**：**没有端口扫描**。默认 `18321`（`sidecar.mjs:223`、`:311`），只做范围校验 `1..65535`（`:224–226`）；`baseUrl = http://127.0.0.1:${port}`（`:227`）。端口被别的进程占用时，靠 `/health`+token 判定（见 9），判不过就一路等到超时并给出「端口可能被其它实例占用」（`:305–307`）。
8. **数据目录**：`directory||cwd` + `webai2api`（`:228`），`mkdir -p`（`:229`）；token 文件 `internal-token`（`:230`）、pid 文件 `sidecar.pid`（`:231`）。
9. **token 生命周期**：显式 `options.token` → 读文件 → 都没有则 `randomUUID()` 并 `writeFileSync(..., {mode:0o600})`（`:233–242`）。注意 `mode` 在 Windows 上不生效（NTFS ACL 不变），实际保护只靠用户目录权限。
10. **存活判定（复用/新建的分水岭）**：`isUsableSidecar`（`:194–211`）= `GET /health` 200 且 `version` 是字符串（`:197–199`）**且** `GET /internal/accounts` 带 `Bearer token` 返回 `ok===true`（`:201–207`）。注释点明了原因：只看 `/health` 会把「别的实例占了端口但 token 不同」误判成可复用（`:186–187`）。探测超时 4s（`:188–192`）。
11. **可复用直接返回**：`:243`，不写 pid、不登记 owned。
12. **启动命令解析**：`options.command` → `options.bin` → `WEBAI2API_BIN` → `WEBAI2API_PYTHON -m webai2api` → 内置 `bin/webai2api.exe` → 下载（`sidecar.mjs:136–155`，见 §7）。参数固定 `--headless --port <port>`（`:136`）。
13. **环境隔离**：`WAPI_INTERNAL_TOKEN=token`、`WAPI_DATA_DIR=<dataDir>/data`（`:246–251`）——注释说明是为了不跟用户手动跑的实例抢单实例锁（`:249`）。
14. **spawn 三分支**：
    - 注入的 `spawnImpl(cmd, env)`（测试用，`:256–257`）；
    - Bun：`Bun.spawn(cmd,{env,stdio:['ignore','ignore','pipe'],onExit})`，并把 stderr 收尾 2000 字符（`:258–267`）；
    - Node：`spawn(cmd[0], cmd.slice(1), {env, stdio:['ignore','ignore','pipe'], detached:true})`，stderr 也收 2000 字符，`stderr.unref()` + `child.unref()`（`:269–281`）。**detached + unref = 宿主退出后 sidecar 继续活**，这是「孤儿进程可被下次启动复用」的设计前提。
15. **pid 落盘与登记**：`child.pid` 存在时写 `sidecar.pid`、`owned.set(port, child)`、`installExitHooks()`（`:287–291`）。
16. **健康等待**：`deadline = now+15000`，每 250ms 探一次（`:220–221`、`:293–297`）。成功即返回 `{baseUrl, token}`。
17. **失败回收**：超时后 `child.kill()`、`owned.delete(port)`，错误串拼 stderr 尾巴（`:299–307`）。
18. **退出清理**：`installExitHooks` 只装一次（`:162–166`）；`cleanup()` 遍历 `owned` 逐个 `kill()` 再 `clear()`（`:167–176`）；`exit` 用 `once`（`:177`）；`SIGINT`/`SIGTERM` 清理后 **`process.exit(0)`**（`:178–183`）。
19. **握手（宿主 ↔ 插件）**：`config` 注入 `cfg.provider[COMBINED_ID]`（`:449–452`）；`auth.provider/options/methods`（`:454–465`，4 个 oauth + 1 个 api）；`auth.loader(getAuth)` 返回 `{baseURL, fetch}`（`:466–567`），`fetch` 内部解析 `model` 判平台（`:503–513`）、决定是否固定账号（`:510–513`）、重试一次连接拒绝（`:529–539`）、Kimi/Qwen 的 429/5xx 降级链（`:541–564`）；`auth.usage`（`:569–603`）；`provider.models`（`:606–673`，失败时用 `Symbol.for('magpie.fellBack')` 标记回退，`:609–614`）。
20. **登录握手**：`startLogin`（`:339–394`）`POST /internal/login/start` → 返回 `{url, instructions, method:'auto', opened:true, callback}`（`:383–393`）；`callback → pollLogin`（`:211–336`）轮询 `/internal/login/status/{session}`，成功再 `POST /internal/login/claim/{account}`（`:285–302`）；**重启检测**：`started_at` 变化即转「认领模式」`/internal/login/pending/{platform}`（`:274–283`、`:236–246`）；连续 3 次连不上即失败（`:316–319`）；超时也**不杀登录窗**（`:326–333`）。
21. **请求期掉线**：`isConnectionRefused`（`:26–28`）只在连接**明确未建立**时重试一次（`:531–539`）——注释写明「模糊断线可能已触发生成，不能重放」（`:532`）。`usage` 失败时顺手 `resetSidecar()`（`:597`）。
22. **账号对账**：每 60s 最多一轮（`:128`、`:164–169`），读 `directory/plugin-auth.json`（`:133–162`），删 sidecar 里宿主已不存在的账号，`10 分钟内新建`的跳过（`:185–186`），cantrust 用 `note/key 末四位` 兜底（`:187–193`），读不到文件整轮跳过（`:172`）。

### 6.2 生命周期上的 6 个缺口（按严重度）

| # | 缺口 | 证据 | 后果 | 修法 |
| --- | --- | --- | --- | --- |
| L1 | pid 文件**生产代码只写不读** | 写 `sidecar.mjs:288`；读取只出现在测试清理兜底 `plugin/test/sidecar.test.mjs:397–400`（`grep -rn "sidecar.pid" plugin/` 仅这两处命中） | 崩溃后留下陈旧 pid；运行时无法据此探活/清理 | 进程启动前读 pid → `process.kill(pid,0)` 探活；退出时删 pid |
| L2 | 退出只 `kill()`，无 SIGKILL 升级、不 `waitpid` | `:169–175`、`:300–302` | Windows 上 `kill` 是 TerminateProcess，基本够；但 `child.kill()` 抛错被吞（`:170–174`），失败无感知 | kill 后 `setTimeout` 复查，必要时 `taskkill /T /F` |
| L3 | SIGINT/SIGTERM 处理器直接 `process.exit(0)` | `:178–183` | 宿主希望自己决定退出码/继续跑时被强行终止 | 改成 `process.once` 里只清理不 exit，交还宿主 |
| L4 | `owned` 以 **port 为键** | `:161`、`:289` | 同端口重复 spawn 会覆盖句柄，旧子进程失去追踪（当前靠 `starting` 去重避免，`:310–318`，但 `resetSidecar` 后并发请求可绕过） | 键改成 `pid` 或 `child` 对象，Set 存 |
| L5 | 固定 `baseUrl+token` 模式下 `resetSidecar` 永远返回同一死实例 | `index.mjs:77–84` + `:99` | 外部实例崩了，重试仍打同一个 URL，只是多失败一次 | 保留但显式注释；或加 `/health` 探测失败即抛「外部实例不可用」 |
| L6 | 无端口占用扫描/无自动换端口 | `sidecar.mjs:223–227`、`:305–307` | 18321 被占时只能报错，用户需手动改 port 选项 | 失败后 `port+1..+10` 重试（需同步写回 `sidecarKey`，`index.mjs:70–74`） |

另：token 文件 `mode:0o600`（`:239/241`）在 Windows 上不生效，属于「写了但没用」的代码，应改注释或改用 ACL。

---

## 7. sidecar 下载流程与缺失的校验（含 sha256 落点）

### 7.1 流程（`plugin/src/sidecar.mjs:80–126`）

| 步 | 行号 | 动作 |
| --- | --- | --- |
| 1 | 81–83 | `cacheDir = <dataDir>/sidecar/<SIDECAR_RELEASE>`；`exe = cacheDir/webai2api.exe`；**存在即返回，不再校验** |
| 2 | 85–87 | URL = `WEBAI2API_SIDECAR_URL` 或 `https://github.com/<REPO>/releases/download/<tag>/webai2api-sidecar-win64.zip` |
| 3 | 88–91 | `mkdir cacheDir`；`zipPath=…/sidecar.zip`；`partPath=…zip.part`；`stagingDir=mkdtemp(cacheDir+'.tmp-')` |
| 4 | 95–97 | 删旧 `.part` → 日志 → `downloadTo(url, partPath, fetchImpl)` |
| 5 | 98–101 | **唯一完整性检查**：`readFileSync(partPath).subarray(0,2)` 必须是 `PK`（注意：为取 2 字节把整个包读进内存） |
| 6 | 102 | `rename(part → zip)`（原子发布，避免半包被当成品） |
| 7 | 106 | `tar -xf zip -C staging`（`tarBin()`：Windows 用 `System32\tar.exe`，`:72–78`） |
| 8 | 112–114 | 解压后必须存在 `webai2api.exe` |
| 9 | 116–117 | `rm cacheDir` → `rename(staging → cacheDir)`（整目录发布） |
| 10 | 120–125 | `finally` 里删 staging/zip/part |

`downloadTo`（`:41–69`）：优先系统 `curl.exe -L --fail --retry 2 --max-time 600`（`:43–60`）；失败回落到 `fetchImpl`（`:62–67`），**一次性把整个 zip 读进 Buffer 再写盘**（`:67`，82MB 级内存峰值）。

### 7.2 缺失的校验（全部实测确认不存在）

1. **无 SHA-256**：全文件没有 `createHash`/`sha256`/`digest`（`grep -n "sha256\|createHash\|digest" plugin/src/sidecar.mjs` 无输出）。
2. **无长度/大小校验**：不比对 `Content-Length`，也不检查 `statSync(zipPath).size`。
3. **无签名校验**：Windows 侧 `webai2api.exe` 没有 Authenticode 验证（仓库根有 `CODE_SIGNING.md`，但下载路径不用它）。
4. **无版本自检**：不跑 `webai2api.exe --version` 确认拿到的确实是 `SIDECAR_RELEASE`。
5. **缓存信任**：`:83` 的 `existsSync(exe)` 直接复用，本地被替换/半截文件也会被当真。
6. **zip 路径未过滤**：`:106` 直接把压缩包交给 `tar`，没有「条目不得含 `..`/绝对路径」检查；虽然解到 `mkdtemp` 目录（`:91`）且失败会整目录删（`:120`），但 `../` 条目可写出 staging 之外。
7. **重定向未限制主机**：`curl -L` 跟随任意重定向（`:44`），未锁 `github.com`/`objects.githubusercontent.com`。

### 7.3 sha256 应该加在哪一行（精确落点）

**主校验点：`plugin/src/sidecar.mjs:97` 与 `:98` 之间**（`downloadTo` 返回之后、`PK` 魔数检查之前）。此时包里内容还没被解压，是唯一「可疑字节都在 `.part` 里、尚未发布」的时刻：

```js
// sidecar.mjs:97
await downloadTo(url, partPath, fetchImpl);

// ── 新增：完整性校验（在 PK 魔数检查之前）──────────────────────────
const expected = String(
  process.env.WEBAI2API_SIDECAR_SHA256 || RELEASE_SHA256[SIDECAR_RELEASE] || ""
).trim().toLowerCase();
if (expected) {
  const actual = await sha256File(partPath);           // node:crypto createHash('sha256') + createReadStream
  if (actual !== expected) {
    throw new Error(`sidecar 校验失败：sha256 ${actual.slice(0,12)}… ≠ ${expected.slice(0,12)}…（${SIDECAR_RELEASE}）`);
  }
} else {
  log("[webai2api] 警告：未配置 sidecar sha256，仅做 zip 魔数检查");
}

// sidecar.mjs:98 原有的 PK 检查保持不变
const head = readFileSync(partPath).subarray(0, 2).toString("latin1");
```

配套三处：

- **常量表**：放在 `SIDECAR_RELEASE`（`:10–11`）旁边，键是 release tag、值是 64 位 hex；release 发布脚本（`scripts/build-sidecar.sh`）产出 `.sha256` 并作为附件一起上传，插件可选在首次校验时拉 `.sha256`（但**不要**在同一连接里信任它，最好编译进常量）。
- **缓存复用点也要校验**：`:83` 之前加「读 `<cacheDir>/.sha256` 标记与常量比对；不一致则删目录重下」。标记文件在 `:117` 发布前写入（`renameSync(stagingDir, cacheDir)` 之后立刻 `writeFileSync(path.join(cacheDir,'.sha256'), expected)`）。
- **下载兜底路径**（`:62–67`）改流式落盘（`Readable.fromWeb(res.body).pipe(createWriteStream(partPath))`），既避免 82MB 内存峰值，也让 sha256 可以随流计算（`createHash` 在 `data` 事件里 `update`）。

---

## 8. 插件 TS 化方案

### 8.1 类型边界（zod schema）

只在**进程序的字节**上设边界，内部对象不校验（避免热路径开销）。5 个边界：

| 边界 | 位置 | schema 要点 |
| --- | --- | --- |
| 插件选项 | `index.mjs:44–49` | `{ port?: number, baseUrl?: string, token?: string, command?: string, bin?: string, download?: boolean, pollIntervalMs?: number, loginTimeoutMs?: number, poolMode?: boolean }`，`port` 用 `z.coerce.number().int().min(1).max(65535)`（对齐 `sidecar.mjs:224`） |
| `plugin-auth.json` | `index.mjs:140–143` | `z.record(z.object({ type: z.string().optional(), key: z.string().optional(), metadata: z.object({ account: z.string().optional() }).partial().optional() }))`，`safeParse` 失败即 `return null`（保持 `:141–143` 的「读不到就跳过」语义） |
| `/health` | `sidecar.mjs:197–199` | `z.object({ status: z.string().optional(), version: z.string(), started_at: z.number().optional() })`——`version` 必须是字符串这条判定要保留 |
| `/internal/accounts` | `sidecar.mjs:206–207`、`index.mjs:180` | `z.object({ ok: z.boolean(), accounts: z.array(accountSchema).default([]) })` |
| `/internal/login/status`、`/internal/usage`、`/v1/models` | `index.mjs:273`、`:586`、`:631` | 分别 `{ started_at?:number, state?:{status?:string,message?:string}, account?:{id?:string} }`、`{ ok:boolean, usage:{ windows: array } }`、`{ data: array<{id:string, limit?:…, variants?:string[], capabilities?:{reasoning?:boolean}}> }` |

实现方式：`sidecarFetch` 保持「返回原始 `Response`」（`http.mjs:38–43` 的语义不能变，因为 `:546`/`:628` 还要 `res.body.cancel()`），另加一个 `jsonAs(response, schema)` helper 只在需要字段的地方调用；`_internal` 导出保持（`:680`），测试仍能注入 `fetchImpl`/`spawnImpl`。

### 8.2 esbuild 打包配置

```js
// plugin/build.mjs
import { build } from 'esbuild';
await build({
  entryPoints: ['src/index.ts'],
  outfile: 'dist/index.mjs',
  bundle: true,
  platform: 'node',
  format: 'esm',
  target: 'node18',
  sourcemap: true,
  external: ['node:*'],          // 保持 node:child_process 动态 import(270 行) 可解析
  banner: { js: '// magpie-webai2api — bundled, do not edit' },
  logLevel: 'info',
});
```

- `zod` 走 bundle（`dependencies` 里装，`files` 只发 `dist` + `bin` + `assets` + `README.md`）。
- **必须验证的坑**：`sidecar.mjs:13–14` 用 `fileURLToPath(import.meta.url)` + `..` 推 `bin/`。当前 `src/sidecar.mjs`（`plugin/src` → `..` = `plugin/`）与 bundle 后 `dist/index.mjs`（`plugin/dist` → `..` = `plugin/`）**恰好都对**；一旦输出改成 `dist/cjs/index.js` 或 `lib/index.mjs` 就会指向错目录。建议显式算包根：`const pkgRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')` 并加一条单测断言 `existsSync(path.join(pkgRoot,'bin')) || 允许下载`（现有 `test/sidecar.test.mjs` 的「内置 bin 优先于下载」用例可复用）。
- 另一处会被 bundle 影响的：`process.platform` 判断（`sidecar.mjs:14`、`:43`、`:73`）是运行时读取，bundle 不会内联，安全。

### 8.3 `node:test` 保留方式

- 现状：6 个测试文件、**68 个用例**；`node --test "plugin/test/*.test.mjs"` 全绿（本次实跑，§9）。
- **坑（实测）**：`node --test plugin/test/`（根 `package.json` 的 `"test"` 脚本，`package.json` 末段）在 Node 24.19.0 上直接失败：`MODULE_NOT_FOUND … requireStack: []`，`tests 1 / pass 0 / fail 1`——它把目录当成入口模块。迁移时**顺手改成 glob**：`node --test "plugin/test/*.test.{mjs,ts}"`。
- TS 测试两种走法：
  - **A（推荐，已验证）**：Node 24 原生类型剥离。本次跑 `node ts_strip_probe.ts` 输出 `ts-strip ok: 18321`（`v24.19.0`），说明 `node --test "test/*.test.ts"` 可直接跑 TS 测试，无需 ts-node/tsx。前提是把 `plugin/package.json` 的 `engines.node` 从 `>=18` 提到 `>=22.18`（或 `>=24`）——**这是唯一的破坏性变更**，需要与宿主 Magpie 的 Node 版本对齐后再定。
  - **B（保守）**：测试仍写 `.mjs`，`import { WebAI2API, _internal } from '../dist/index.mjs'`，即测构建产物。缺点是调试要重新 build，但能保证「发布的字节就是被测的字节」。
- 断言面：现有测试覆盖 `WEBAI2API_BIN 决定启动命令`、`内置 bin 优先于下载`、`CRC 损坏的 zip 不留缓存`、`stderr 管道不阻止退出且回收子进程`、`host checker 拒绝已退役的 per-platform hook` 等（本次实跑输出的用例名）。TS 化后这些用例**一条都不删**，只把 `index.mjs` 的导入路径改成 `dist/index.mjs` 或 `.ts` 源。

---

## 9. 自检：跑过的命令与真实输出

### 9.1 结构扫描

```
$ node docs/refactor/tools/scan_frontend.mjs
script blocks: [{"start":9,"end":26},{"start":845,"end":3382}]
inline JS lines: 2536 range 845 - 3382
total functions: 237
function kw: 182 arrow: 55
fetch count: 6
  fetch 870 '/admin/api'
  fetch 889 '/admin/api/login/mode'
  fetch 902 '/admin/api/login'
  fetch 908 '/admin/api/settings'
  fetch 1404 '/v1/models'
  fetch 2927 '/admin/api/usage/export'
```

```
$ node -e "…fns.json 统计…"
total decls 237 unique names 225
function kw 182 arrow 55
top-level function kw 125
nested/indented function kw 57
```

### 9.2 DOM / 事件 / 定时器

```
$ node docs/refactor/tools/dom_map.mjs
DOM ids in markup: 198
accessed ids: 150
declared-but-never-accessed: 56 …（多为用 querySelector 或 openModal('id') 字符串访问，非死代码）
accessed-but-not-in-markup (dynamic): 8 mchipNew,accEgressHint,sel-,menu-,lbl-,ocResultModal,ocResultPre,ocResultTitle
setInterval 1 3375
setTimeout 7 852,911,2575,2662,2818,2934,3136
requestAnimationFrame 5 953,962,1164,1592,3370
EventSource 0
addEventListener 17 951,955,1294,1303,1308,1309,1604,1612,2725,2730,3041,3042,3048,3105,3108,3113,3114
onclick-inline 29 …
```

### 9.3 接口与全局

```
$ node docs/refactor/tools/scan_api2.mjs
api() sites (excl. definition): 40
{"POST":26,"GET":8,"PUT":4,"DELETE":2}
（逐行清单略，见 §3.2；唯一端点字符串 25）
window writes: 11 3228:__setLimits 3277:__wbKey 3302:onOcKeyChange 3332:rebuildOcSel 3333:rebuildSnippet 3334:ocConnect 3335:ocDisconnect 3336:ocConnectCurrent 3337:ocDisconnectCurrent 3354:__setSnippet 3356:__lastModels
```

### 9.4 插件导出与测试

```
$ grep -rc "^export " plugin/index.mjs plugin/src/*.mjs
plugin/index.mjs:2
plugin/src/http.mjs:1
plugin/src/providers.mjs:12
plugin/src/sidecar.mjs:3
→ 合计 18
```

```
$ node --test "plugin/test/*.test.mjs"      # 全绿
✔ WEBAI2API_BIN 决定启动命令 (1.4714ms)
✔ 内置 bin 缺失且禁止下载时给出明确错误 (0.5062ms)
✔ 内置 bin 优先于下载 (0.4101ms)
✔ CRC 损坏的 zip 留下 exe 后失败，不得污染就绪缓存 (111.1091ms)
✔ 已有有效缓存 exe 时直接复用，不解压或下载 (1.6605ms)
✔ Node fallback 的 stderr 管道不阻止宿主自然退出，且回收自有子进程 (135.0367ms)
✔ 坏 zip 解压失败后会被删掉，下次重新下载 (32.5082ms)
✔ host checker works from repository and nested plugin directories (145.2625ms)
✔ host checker awaits and reports delayed config failures (69.276ms)
✔ host checker rejects a retired per-platform provider hook (47.3091ms)
ℹ tests 68  ℹ pass 68  ℹ fail 0
```

```
$ node --test plugin/test/                   # 目录形式，Node 24 上挂
MODULE_NOT_FOUND … requireStack: []
✖ plugin\test (58.5517ms)
ℹ tests 1  ℹ pass 0  ℹ fail 1
```

### 9.5 TS 原生剥离探针

```
$ node ts_strip_probe.ts
ts-strip ok: 18321
$ node --version
v24.19.0
```

### 9.6 工具清单（`docs/refactor/tools/`，本任务新增）

- `scan_frontend.mjs`：script 块、内联函数、`fetch(` 计数
- `dom_map.mjs`：id 声明 vs 访问点、定时器、监听器
- `scan_api2.mjs`：`api()` 调用点、方法分布、`window` 写入、存储键
- `fns.json`：函数名/行号/类型（上两者的输入）
- `acc.json`：id → 访问行号映射
- `ts_strip_probe.ts`：Node 24 类型剥离探针
- `check_tables.mjs`：本报告 markdown 表格列数自检（忽略 `\|` 转义）
- `fix_pipes.mjs`：一次性转义表格单元格内的裸 `|`

同目录另有其他子任务生成的文件（`audit_metrics.*`、`inventory_routes.py`、`probe_contract.py` 等），本任务未改动。

---

## 10. 未运行 / 未验证（如实列出）

| 项 | 状态 | 原因 |
| --- | --- | --- |
| 面板在真实浏览器/WebView2 中渲染验收 | **未运行** | 本任务为静态审计；未启 8800/8801，也无浏览器会话 |
| `hyalite.supported()` 在 WebView2 的真实返回值 | **未验证** | 需目标运行时实测；本报告只给判定逻辑与 `data-hyalite="force"` 兜底（`hyalite.js:790–804`） |
| Svelte 5 工程搭建 / `openapi-typescript` 实跑 | **未运行** | 仓库无 `node_modules`（`ls node_modules` 为空）；本端只出方案，装依赖属迁移执行阶段 |
| esbuild 打包验证 | **未运行** | 同上，未安装 esbuild |
| zod 校验实跑 | **未运行** | 未安装 zod；schema 字段依据是 `index.html` 消费点逐条反推（§4.4 已标出处） |
| Python venv 侧验证 | **未运行** | 本端为纯前端/Node 审计，不需要跑 Python；契约直接复用已导出的 `docs/refactor/openapi.json` |
| `/state` 真实响应样本 | **未采集** | 需起服务；建议迁移第一步用 `api('/state')` 在用户本机手抓一份脱敏样本做 fixture |
| 插件 sidecar 实际 spawn（起真进程） | **未运行** | 属运行时行为；本报告依据 `test/sidecar.test.mjs` 的 68 用例与源码逐行确认 |