# 06 · 平台层与发布骨架落地说明（P6 骨架 + P7 无凭据部分）

> 范围：设计书 §6.1 / §6.2 / §6.3、§10.2 / §10.3、§9.1 P6/P7、§9.2 D-25…D-31 / P-07 / A10 / A11。
> 骨架轮是**纯新增**（不改现有运行路径）；本轮（任务 D）按独立审计修复了 P6/P7 审计项：
> 脚本 cp1252 崩溃、spec 未绑定 `collect_all`、`gen_bundle` verify 目录项/链接条目、
> `stage_release` 的 `bundle_verified` 语义、proxy 非法 egress、`paths.log_dir` 缺失、
> CI 补 `node --test` 与 utf-8 环境、版本四轨报告/发布门策略（见 `09-errata.md`）。
> 验证状态：**三平台 runner 与代码签名凭据未验证**（见文末「未验证边界」）。

## 1. 平台模块（`webai2api/platform/` 八个新增）

统一约定：
- 平台选择 `WAPI_PLATFORM_BACKEND ∈ {win32, darwin, linux}`（测试用），域外抛 `ValueError`；
  浏览器后端 `WAPI_BROWSER_BACKEND ∈ {auto, gtk}` 是另一个变量，不得混用（§6.2）。
- 有平台差异的模块暴露 `is_available()` + `capabilities()`（能力声明字典）；
  `logging` 按 §6.2 不硬造 `is_available()`，用返回值表达可用性。
- 非对应平台一律**明确降级**（返回 False/空/`{"ok": False, "reason": "not_implemented"}`），
  不 import 失败、不抛到调用路径；Windows 路径委托既有模块（`webai2api.tray`、
  `webai2api.autostart`、`login_webview`）保持行为不变。

| 模块 | 接口 | Windows（现状可用） | macOS（骨架降级） | Linux（骨架降级） |
|---|---|---|---|---|
| `tray.py` | `is_available() capabilities() run_tray() start_tray()` | 委托 `webai2api.tray`（pystray win32） | 后端可导入判据 `pystray._darwin`；不可用→`run_tray` 返回 False，服务继续 | `pystray._appindicator/_gtk/_xorg`；同左（GNOME 无托盘区则无托盘） |
| `autostart.py` | `is_available() capabilities() enable/disable/is_enabled/toggle()` + `launch_agent_plist()` / `xdg_desktop_entry()` 纯构造器 | 委托 `webai2api.autostart`（HKCU Run） | `enable()→{"ok": False, "supported": False, "reason": "not_implemented"}`；plist 构造器已就位 | 同上；`.desktop` 构造器已就位 |
| `procs.py` | `is_available() capabilities() spawn_kwargs() popen() terminate_tree() kill_tree() is_alive() descendants()` | `taskkill /PID /T [/F]` + `CREATE_NO_WINDOW` | POSIX：`start_new_session=True` + `os.killpg`；后代用 `ps -Ao pid=,ppid=` | POSIX：`start_new_session=True` + `os.killpg`；后代读 `/proc/*/stat` |
| `proxy.py` | `is_available() capabilities() proxy_support() proxy_args() child_egress_env() system_proxy() system_proxy_enabled() detect_tun() detect_tun_interface()` + `EgressUnsupported` | winreg Internet Settings；`{direct,system,custom}`；TUN 用 `Get-NetRoute` 最低度量默认路由 + 适配器描述匹配 | `scutil --proxy`；`{system}`；custom/direct 抛 `EgressUnsupported(code=egress_unsupported_on_platform)`；**非法出口字符串同样抛 `EgressUnsupported`（§6.1.4，不静默归一 system）**；`child_egress_env()` 恒 `{}`；TUN：默认路由 `utun\d+` 且对端非系统保留地址（**不用 `is_private`**，198.18.0.1 是 Clash TUN 对端） | 环境变量 / `gsettings`；`{system}`；`child_egress_env()` 恒 `{}`；TUN 读 `/proc/net/route`；探测失败 `method='probe_failed'` 不猜 |
| `notify.py` | `is_available() capabilities() notify(title, body)` | PowerShell toast → log_only | NSUserNotification 占位 → `osascript`（argv 传参，8s 超时）→ log_only | `notify-send` → log_only |
| `browser.py` | `probe() is_available() capabilities() select_backend() open_login() read_cookies() kill_profile_processes() profile_cookie_files() proxy_support() proxy_args()` + `UnsupportedBackendError` | WebView2（委托 `login_webview`）；`probe()` 导入 `webview.platforms.edgechromium` 判定；`qwen_relay.supported=True` | pywebview cocoa；**单账号/整库隔离**（`profile_isolation="whole_store"`、`single_account=True`、`qwen_relay={supported:false, reason:"no_persistent_profile"}`）；`profile_cookie_files()` 返回 `[]` | **WebKitGTK 唯一路线**：`select_backend("auto")→"gtk"`，`WAPI_BROWSER_BACKEND=qt` 抛 `UnsupportedBackendError`；`probe()` 两级 `gi.require_version("WebKit2","4.1"/"4.0")` 包 try/except，缺 gi/缺 typelib → `reason="engine_missing"`；`qwen_relay` 在 G-L1 前恒 `supported:false, reason:"gate_gl1_pending"` |
| `logging.py` | `log_dir() log_path() LogSink open_log_handler() init_logging() capabilities()`（无 `is_available`） | 轮转 10MB×3 + `LogSink`（与 `run.py` 的 `_LogSink` 同语义，防同线程死锁） | `paths.log_dir()`（`~/Library/Logs/webai2api`，`WAPI_DATA_DIR` 优先） | 同左（`paths.log_dir()` 按 XDG 落点） |
| `capabilities.py` | `PLATFORM_CAPABILITIES` 常量 + `capability() is_supported() export_json() platform_backend() current_platform() normalize_platform()` | 见 §2 | 见 §2 | 见 §2 |

补充：
- `proxy_args()` 在 Windows 上复刻 `login_webview._webview_proxy_args` 的语义
  （`direct` → `--proxy-server="direct://" --proxy-bypass-list=*`，`custom` → `--proxy-server="<scheme>://host:port"`）；
  **非法出口字符串（不在 direct/system/custom 内）直接抛 `EgressUnsupported`，不归一到 system**（§6.1.4）。
- `paths.py` 提供 `app_support_dir()` / `log_dir()` 平台落点：macOS
  `~/Library/Application Support/webai2api` 与 `~/Library/Logs/webai2api`，Windows
  `%LOCALAPPDATA%/webai2api`（日志在其 `logs/` 子目录），Linux XDG 数据目录；
  **`WAPI_DATA_DIR` 环境变量优先**（`log_dir()` 落 `<WAPI_DATA_DIR>/logs`）。
  `logging.log_dir()` 统一走 `paths.log_dir()`。
- `procs.terminate_tree()` 在 POSIX 上先 `SIGTERM` 进程组、超时后 `SIGKILL`；pid 非法/不存在返回
  `{"ok": False, "method": "noop"}`，不抛。
- `browser.probe()` 自身**不抛异常**：平台后端非法、gi 导入失败、typelib 缺失、依赖探测异常
  全部折算为 `available: False` + `reason`。
- `proxy.detect_tun()` 返回 `{detected, interface, keyword, method, reason}`；`detect_tun_interface()`
  仍只返回命中关键字以保留 `tun_note` 文案（与 `egress.py:233-235` 兼容）。

## 2. `PLATFORM_CAPABILITIES` 与导出脚本

- 唯一源：`webai2api/platform/capabilities.py`。结构 `{schema_version, platforms[3], capabilities[12], target{plat}{key}, current{plat}{key}}`；
  每格 `{status: "target"|"current", level: "supported"|"degraded"|"unsupported", ...}`。
- 目标态（`target`）逐格对应设计书 §6.1 矩阵；当前态（`current`）如实标 `degraded`/`unsupported`
  （非 Windows 一律 `degraded` 或 `unsupported`，不虚报 `supported`）。
- 固定不变量（`export_platform_capabilities.py --check` 校验）：macOS/Linux `browser_egress.modes==["system"]`、
  Windows 为三模式、macOS `qwen_relay.reason=="no_persistent_profile"`、macOS `profile_isolation` 为 `degraded`、
  Linux `browser_login` 为 `supported`（WebKitGTK 唯一路线）、Linux `qwen_relay` 在 G-L1 前不得 `supported`。
- 稳定 JSON：`json.dumps(..., ensure_ascii=False, indent=2, sort_keys=True) + "\n"`；stdout 只输出 JSON，
  诊断行走 stderr（`platform_capabilities check=ok`），两次运行逐字节相同、exit 0。
  `--baseline <file>` 可比对入库基线；`--write <file>` 生成基线。
- 面板/`/state.network` 只应展示 `current`、文档展示 `target`（本轮未改面板与 admin_api，留 P6-d/后续）。

## 3. 三平台 spec（`packaging/`）

| 文件 | 状态 | 要点 |
|---|---|---|
| `packaging/win.spec` | current（根 `webai2api.spec` 仍实际执行，三处调用未动） | onedir，入口 `run.py`，`EXE(exclude_binaries=True)` + `COLLECT`；保留 WebView2/pythonnet；`WINDOWS_ASSET` 命名常量 |
| `packaging/macos.spec` | **needs-runner** | `COLLECT` + `BUNDLE`（`.app`）+ `INFO_PLIST` 占位（`LSUIElement=True`、`CFBundleIdentifier=com.webai2api.app`）；`codesign_identity=None`/`entitlements_file=None`（P7 注入）；`MACOS_ASSET` |
| `packaging/linux.spec` | **needs-runner** | onedir sidecar，**排除 `webview*`/`gi`/`clr_loader`/`pythonnet`/Qt**（不用 `collect_all("webview")`）；`collect_all` 已正确导入（wasmtime/curl_cffi 原生依赖收集不再被 `except` 吞空）；`DEB_METADATA`（`Depends: python3 (>= 3.12), python3-gi, gir1.2-webkit2-4.1`）+ `DESKTOP_ENTRY` 占位；`LINUX_ASSET`（sidecar 平铺） |

三份 spec 都**未实际执行 PyInstaller 构建**（只在 Windows 本机做了 `ast.parse` 语法检查与占位断言）。

## 4. 发布脚本（`scripts/`）

- `scripts/export_platform_capabilities.py --check`：见 §2。
- `scripts/gen_bundle.py`：为 zip（`--zip`）或目录（`--dir`）生成 `bundle.json`（`files` 列**全量**条目：
  `{relpath: {sha256, size}}`、`archive_root`、`bin_name`、`exec_relpath`、`file_count`）；
  `--verify` 逐文件比对并报告 zip 中多出的未声明文件；拒绝 `..`/绝对路径条目；
  **verify 过滤目录条目（以 `/` 结尾，不算未声明文件），并拒绝非常规文件条目**：
  类型位白名单仅常规文件（`S_IFREG`）与目录（`S_IFDIR`），符号/硬链接、FIFO/socket
  及未定义模式高位（如 `0o300000`，掩码会漏检）一律拒绝；`build_bundle_from_zip` 同拒；
  流式 sha256；纯标准库、离线。
- `scripts/stage_release.py`：扫描 dist（可多个 `--dist`），只收两族
  `webai2api-desktop-{version}-{platform_id}.zip` / `webai2api-sidecar-{version}-{platform_id}.zip`
  （`platform_id ∈ {win64, macos-arm64, macos-x64, linux-x64}`；未知平台抛
  `SidecarAssetError('unsupported_platform')` 不回落），生成**单份** `latest.json` + `latest.json.sha256`
  + 每个 zip 的 `.sha256`。
  - `latest.json` 字段：`schema_version / key_id / version / protocol_version / release_seq / expires_at /
    generated_at / unsigned / assets[]`；asset：`archive_name / archive_root / exec_relpath / bin_name /
    url / size / signature / sha256 / kind / platform_id / unsigned / bundle_verified`。
  - `archive_root` 由包内 `bundle.json` 声明（或 zip 同级 `<zip>.bundle.json` 侧车），**不由 kind 推断**；
    无 bundle 时回退 §6.3 默认布局（桌面包裹、sidecar 平铺）并标 `bundle_verified: false`。
  - **`bundle_verified` 语义修复**：有 bundle 时调用 `gen_bundle.verify_zip_bundle` 做**全量 hash 校验**，
    校验失败（如篡改包内 dll）`bundle_verified=false`；不再只表示「JSON 可解析」。
  - `release_seq` 严格递增：SQLite 状态（`<out>/staging.sqlite` 的 `releases` 表）+ 已有 `latest.json` 取 max+1。
  - 未配置签名（asset 无 `<archive>.sig` 或 `key_id` 空）→ `unsigned: true`（**不进自动升级**）。
  - 离线：不联网、不发 GitHub 请求；只写 out 目录与本地 SQLite。
- `scripts/check_versions.py`：四域（`python`=pyproject/`__init__`、`npm_root`=根 package.json、
  `npm_plugin`=plugin/package.json、`sidecar_pin`=sidecar.mjs 的 `SIDECAR_RELEASE` 期望 `plugin-v{版本}`）。
  默认**报告模式**：逐条 `DIFF ...`，只读、exit 0；`--strict` 有任何差异 exit 1；`--tag vX` 参与比对；
  当前仓库实测差异（2026-12-20）：pyproject `0.1.53` / `__init__` `0.1.55` / 两份 package.json `0.3.1` /
  pin `plugin-v0.1.27` → 4 条 DIFF（`python` 域内部 + npm_root + npm_plugin + sidecar_pin）。
  **脚本入口统一 `reconfigure(stdout/stderr, utf-8, errors=replace)`**：Windows 管道默认
  cp1252 下输出中文不再 `UnicodeEncodeError`（`export_platform_capabilities.py` 同款修复）。
  Q-2 未决，CI 策略与决定见 `docs/refactor/09-errata.md` E-4。

## 5. CI 与 npm 打包范围

- `.github/workflows/contract-golden.yml`（**只写 yml，未在 runner 实跑**）：
  - `contract-replay`：`ubuntu-latest` + `windows-latest` matrix → `node --test "plugin/test/*.test.mjs"` 全量、
    `pytest -q` 全量、两条 golden 回放
    （`tools/golden_openai/replay.py`、`tools/golden_anthropic/replay_golden.py`）、`scripts/check_doc_refs.py`、
    `scripts/export_platform_capabilities.py --check`、`scripts/check_versions.py`（报告模式）；
  - `contract-selfcheck`：schedule / workflow_dispatch 每日跑两条 `selfcheck.py`。
  - 所有 python 步骤环境统一 `PYTHONUTF8=1` / `PYTHONIOENCODING=utf-8`（cp1252 管道下中文输出不崩）。
  - 注：设计书 §6.3 写 `ubuntu-22.04`、§9.1 P6-d 写 `ubuntu-24.04`，本文件用 `ubuntu-latest` 避免选错；
    具体 pin 留 P6-d 统一。
- `.github/workflows/build-release.yml`：**只在 jobs 前部新增 `contract` job、给 `build` 加 `needs: contract`**；
  contract job 同样含 `node --test "plugin/test/*.test.mjs"`（**必须 glob**：目录形式
  `node --test plugin/test/` 在 Node 22+/24 上把目录当入口模块直接 MODULE_NOT_FOUND，
  见 `00-audit.md:288`、`00-audit-frontend-plugin.md:710-713` 实测）+ pytest + 两条 golden + check_doc_refs + 平台能力
  `--check` + `check_versions.py`（报告模式）；`build` job 在 **tag 发布**前加
  `check_versions.py --strict --tag <tag>` 门（Q-2 未决期间的折中，见 `09-errata.md` E-4）；
  其余步骤（Windows onedir 构建、SignPath 签名、Release 发布）逐字未改。
- `plugin/package.json` 的 `files` 去掉 `"bin"`；根 `package.json` 的 `files: ["plugin"]` 展开为显式列表
  （`plugin/index.mjs`、`plugin/package.json`、`plugin/README.md`、`plugin/src`、`plugin/assets`、
  `plugin/scripts`、`plugin/test` + 根 `README.md`/`README_EN.md`/`LICENSE`），保留 plugin 源码、不带 `plugin/bin`。

## 6. 测试

- `tests/test_platform_layer.py`（37 条）：三后端切换降级、browser 探测（gi 缺失/缺 typelib/完整）、
  qt 拒绝与 auto→gtk、cocoa 单账号声明、proxy 支持矩阵与 TUN 纯逻辑、procs POSIX `os.killpg` 与
  Windows `taskkill`、logging 写文件与 `LogSink`、capabilities 表结构与导出脚本稳定性。
- `tests/test_release_scaffold.py`（23 条）：三 spec 解析与占位、gen_bundle（全量/篡改/路径穿越/目录模式）、
  stage_release（字段、两族资产、archive_root 由清单声明、侧车 bundle、seq 递增、版本不一致/无资产报错、
  签名与 unsigned）、check_versions（人为四轨差异 + 真实仓库报告 exit 0）、workflow yml 结构、package.json files。
- `tests/test_p6_p7_audit_fixes.py`（本轮新增）：cp1252 环境下两脚本 `--check`/报告 exit 0、
  三 spec 的 `collect_all` 绑定（AST）、gen_bundle 目录条目过滤与 symlink/hardlink 拒绝、
  stage_release 篡改资产 `bundle_verified=false`、workflow 的 `node --test`/utf-8 环境/版本门、
  proxy 非法 egress 抛错、`paths.log_dir()/app_support_dir()`（含 `WAPI_DATA_DIR` 优先）、
  `09-errata.md` 登记项齐全。

## 7. 未验证边界与遗留（不得当成已通过）

- **三平台 runner 未验证**：`contract-golden.yml` / `build-release.yml` 只在本地做了 YAML 解析；
  `ubuntu-latest`/`windows-latest`/`macos-15`/`macos-15-intel` 上的实际执行、D-1…D-9、P-07 全部未跑。
- **代码签名/公证未验证**：SignPath、Developer ID + notarytool、GPG、Ed25519 `latest.json.sig` 的密钥与
  runner 凭据均未配置；`stage_release.py` 只产出 `unsigned: true` 的清单与 `.sha256`，不生成 `.sig`。
- **spec 未实际构建**：三份 `packaging/*.spec` 只过语法检查；macOS `.app`/`.dmg`、Linux onedir/deb、
  Windows `packaging/win.spec` 均未跑 PyInstaller。
- **未实现（留 P6-b/P6-d/P7 后续）**：macOS 菜单栏与 LaunchAgent 落盘、Linux appindicator/XDG autostart 落盘、
  macOS/Linux `open_login`/`kill_profile_processes` 真实实现、WebKitGTK 登录 spike（G-L1）、`latest.json.sig`
  生成与验签、updater 与 `.prev` 回滚、`build-sidecar.sh` 调 `gen_bundle.py`、`build-release.yml` 三处
  `*-win64.zip` 通配改显式清单、两段式 aggregate job、`SIDECAR_RELEASE` 删除、面板/`/state.network` 接
  `current` 能力表、`egress_tun_detect` 设置白名单、`run.py` 的 `_open_log`/`_LogSink` 迁移到
  `platform/logging.py`、`egress.py` 的 TUN 检测改走 `platform/proxy.py`。
- 设计书 §6.3「archive_root 由清单声明」与「sidecar 一律平铺」在历史 zip 上不一致（`dist-sidecar/` 是包裹布局），
  本轮用 `bundle.json` 声明真实布局、不猜；新产物按 §6.3 生成。
