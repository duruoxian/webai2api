## 修一个会让窗口版弹 traceback 的 bug

`plugin-v0.1.26` 发布后，直接拿 sidecar 的 exe 加 `--headless` 跑（不带 `WAPI_INTERNAL_TOKEN`）会弹一个 `Unhandled exception in script` 对话框。原因是两处：

1. `headless` 模式在缺令牌时直接 `raise ValueError`，而窗口版 exe 没有控制台，PyInstaller 会把 traceback 弹成窗口；
2. `python -m webai2api` 与打包入口 `run.py` 各写了一份取令牌的逻辑，只补一处不够。

### 这一版怎么修

| 改动 | 说明 |
|---|---|
| 新增 `webai2api/internal_token.py` | 令牌来源收敛成一处：`WAPI_INTERNAL_TOKEN` → `data/internal-token` → 新生成并写盘，**不会再返回空串** |
| 两个入口统一调用 | `run.py` 与 `webai2api/__main__.py` 都改调 `resolve()`，删掉重复实现 |
| 窗口版兜底 | `sys.excepthook` 覆盖为「写日志后 `os._exit(1)`」，不再弹 traceback 对话框 |
| 回归测试 | 新增 `tests/test_internal_token.py` 四条：环境变量优先、复用文件、缺文件生成、空白文件重建 |

插件路径不受影响：`plugin/src/sidecar.mjs` 一直会生成并传入令牌（`WAPI_INTERNAL_TOKEN`），所以这版对 Magpie 用户是无感的。

### 验证

- 全量测试：**1008 passed**（新增 4 条）
- 源码入口：`python run.py --headless --port 8893` 无令牌启动 → 自动写 `data/internal-token`，`/health` 返回 `0.1.55`
- 打包产物：不带令牌启动 → 同上，日志里只有一条 `未收到 WAPI_INTERNAL_TOKEN，已生成并写入 …`，**无对话框、无 traceback**

### 版本

- 代码 `0.1.54` → **`0.1.55`**
- 插件 `0.3.0` → **`0.3.1`**
- sidecar `0.1.26` → **`0.1.27`**（本 Release 资产）

> 上一版的破坏性变更（移除 CanTrustAI）见 [plugin-v0.1.26](https://github.com/duruoxian/webai2api/releases/tag/plugin-v0.1.26)。

### 资产

- `webai2api-sidecar-win64.zip`
- SHA-256：`147d94d43f6d6d548a28119e6804f384c5374a2dc5666f185ed5779559ce1793`（`37.0 MB（38791450 B）`）