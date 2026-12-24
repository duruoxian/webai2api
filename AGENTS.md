# AGENTS.md — webai2api 协作入口

修改本项目前，**先阅读唯一权威说明书：[docs/项目说明书.md](docs/项目说明书.md)**。
本仓库已清理历史重构/审计文档，无需再寻找旧设计稿或避雷清单。

## 最高优先级红线

1. **零上游探测 / 防封号**：严禁对真实 AI 网页版（DeepSeek / GLM / Kimi / Qwen / Yuanbao）发起自动探测、测试或冒烟聊天请求；不要触碰用户受限的 DeepSeek 账号。
2. **零凭证泄露**：严禁输出、记录或提交 `internal-token`、`auth_token`、`cookie`、`refresh_token`、`plugin-auth.json`。
3. **双形态隔离**：Magpie 插件版（`--headless --port 18321` + `WAPI_DATA_DIR`）与独立桌面版（默认端口 `8800` + 程序同级 `data/`）端口与数据目录互不混用；保持 5 平台定义一致。
4. **提交前必跑门禁**：
   - `.venv-p0/Scripts/python.exe scripts/check_doc_refs.py`
   - `.venv-p0/Scripts/python.exe -m pytest -q --ignore=tests/test_deepseek_pow_robust.py -k "not pow"`
   - `node --test "plugin/test/*.test.mjs"`（必须用 glob，目录写法在 Node 22+ 失败）
   - `node plugin/scripts/check-plugin.mjs`
   - `.venv-p0/Scripts/python.exe tools/golden_openai/replay.py`
   - `.venv-p0/Scripts/python.exe tools/golden_anthropic/replay_golden.py`
   - `.venv-p0/Scripts/python.exe scripts/check_catalog_consistency.py --check=quality,fallback`
   - `.venv-p0/Scripts/python.exe scripts/check_versions.py --strict`
   - `.venv-p0/Scripts/python.exe scripts/export_platform_capabilities.py --check`

## 文档维护约定

- 错误矩阵表格仅保留在 `docs/项目说明书.md` 第 5 节，由 `tests/test_error_matrix.py` 逐行机器校验（**其他表格首列不得使用纯数字**）。
- `path:line` 锚点仅指向已受 Git 跟踪的文件，修改行号后跑 `scripts/check_doc_refs.py` 核对。
- 模型目录热更新只改纯数据文件 `catalog/rules.json`，不要往代码里塞硬编码探测逻辑。
