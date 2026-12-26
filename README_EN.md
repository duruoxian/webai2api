# <img src="plugin/assets/logo.png" width="34" valign="middle" alt=""> webai2api

> [中文](README.md)

Use AI website accounts in Magpie, or run a standalone desktop app with OpenAI- and Anthropic-compatible APIs.

| How you want to use it | Published version | Download |
| --- | --- | --- |
| Manage accounts and models in Magpie | Plugin **0.5.0** / sidecar **0.3.0** | [Plugin Release](https://github.com/duruoxian/webai2api/releases/tag/plugin-v0.3.0) · [npm](https://www.npmjs.com/package/magpie-webai2api/v/0.5.0) |
| Run an app without Magpie | Desktop **0.2.0** | [Desktop Release](https://github.com/duruoxian/webai2api/releases/tag/v0.2.0) |

Complete binaries currently cover **Windows x64**. The two products are maintained separately: do not mix their runtime directories. macOS / Linux binaries have not been validated.

## Magpie plugin (recommended)

1. Install [Magpie](https://usemagpie.ai), then add the plugin:
   ```bash
   magpie plugin add https://github.com/duruoxian/webai2api
   ```
   Alternatively, add `github:duruoxian/webai2api` from Magpie's Plugins page.
2. Open **Providers → webai2api → Sign in**, select a website, and finish signing in through the embedded window.
3. In **Agent**, choose `webai2api/<model>`, for example `webai2api/GLM-5.4`, and start chatting.

First use downloads and verifies the matching sidecar automatically. No Python install or separate admin panel is needed.

**Upgrading:** back up Magpie configuration and plugin data, update the existing plugin entry, then refresh or restart Magpie. Do not register the same local path twice. A published update does not mean your local installation has updated or loaded it. See the [plugin guide](plugin/README.md).

## Standalone desktop

1. Download `webai2api-desktop-0.2.0-win64.zip` from [desktop v0.2.0](https://github.com/duruoxian/webai2api/releases/tag/v0.2.0) and check its accompanying `SHA256SUMS.txt`.
2. Extract the complete archive, run `webai2api.exe`, and open the local panel at [http://127.0.0.1:8800/](http://127.0.0.1:8800/). No Python or default admin password is required.
3. Sign in from a platform card and copy your client address and API key from **Connect my tools**. Choose **Quit** in the tray to stop the service.

**Upgrading:** exit the old app, back up its adjacent `data/` directory, extract the new archive into a new location, and copy your original `data/` there. Do not replace only the exe or mix `_internal/` files. The compatibility filename `webai2api-win64.zip` contains the same bytes as the versioned ZIP.

Current Windows binaries are unsigned and may trigger SmartScreen. Verify their source and checksum first. If an organization policy blocks the app, contact the administrator rather than bypassing it. See the [signing policy](CODE_SIGNING.md).

### Standalone desktop on this branch (0.3.0 R6 local build)

- **Start**  Run `start-webai2api.cmd` with dependencies installed in a Python 3.12 environment (`.venv` takes priority over `.venv-p0`). For a packaged build, extract the entire archive and launch `webai2api.exe`. It runs without Python or Magpie.
- **Open and quit**  The panel defaults to `http://127.0.0.1:8800/admin`. Closing the browser leaves the service running. Launch the app again to reopen the panel. To stop the service, choose **Quit** in the tray or **退出程序** in Settings.
- **Background tasks**  Periodic account checks, Qwen prewarming and scheduled session cleanup are off by default. Enable each separately in Settings. Manual checks remain available. Prewarming and cleanup changes take effect on the next launch. When enabled, cleanup attempts to delete stale sessions on provider websites every 20 minutes.
- **Upgrade with an R6 bundle**  Verify the trusted desktop ZIP's SHA-256 and extract it to a new empty directory outside the old installation. Leave the new app closed. Quit the old app and back up its `data/` separately. Run the new `update-desktop.cmd`, select the old `webai2api.exe` and confirm its path. Restart from the original location. The program backup excludes user data. See [recovery instructions in Chinese](scripts/usage.txt). Keep this updater separate from the Magpie plugin.

## Models (Magpie plugin)

One provider, `webai2api`, routes each model to an account for the corresponding website:

| Website | Model IDs |
| --- | --- |
| DeepSeek | `deepseek-v4.1-flash` |
| Zhipu / GLM | `GLM-5.4` (default), `GLM-5.3-Flash` |
| Kimi | `kimi-k3`, `kimi-k2.8`, `kimi-k2.6` |
| Qwen | `qwen3.7-plus`, `qwen3.8-max`, `qwen3.8-omni-flash` |
| Tencent Yuanbao | `ds`, `hy4-flash`, `hy4` |

- Yuanbao `ds` is DeepSeek V4.1 Flash with fast / thinking modes; `hy4-flash` offers quick / deep modes; `hy4` uses fixed expert mode. Old `yb-*` IDs remain compatible but are no longer advertised.
- GLM website selectors and basic short-text requests have been checked for both models. This does not validate every reasoning level, tool call or image feature. See the [project manual](docs/项目说明书.md).
- Availability and limits depend on the actual account. Desktop maintains a separate catalogue: use its panel's model list rather than copying this table.

## Connect desktop clients

The examples use the default port. If it is busy, copy the actual address from the panel. R6 masks keys by default. Copy the key from the API key page. Configuration previews contain a placeholder.

| Client | Address | Credentials |
| --- | --- | --- |
| OpenAI-compatible | `http://127.0.0.1:8800/v1` | A `sk-...` key generated in the panel |
| Claude Code / ZCode (Anthropic) | `ANTHROPIC_BASE_URL=http://127.0.0.1:8800` | Set `ANTHROPIC_AUTH_TOKEN` to your panel-generated key |

`127.0.0.1` means the computer running this app. Keep the panel local; do not expose it publicly. Magpie users select a model in Agent instead of entering these addresses.

## More information

- **Accounts:** embedded sign-in uses a separate browser data directory and does not affect your daily browser. Sign in again if a session expires; manual credential extraction is not required.
- **Features:** multiple accounts and API keys, usage statistics, OpenAI / Anthropic streaming and tool-call adaptation. Actual support depends on the website, model and account.
- **Branches**  `release/desktop-0.2.0` corresponds to the published desktop build. This branch includes both desktop and plugin sources. Each uses its own binaries and data directory.
- **Development:** [plugin builds and local debugging](plugin/README.md#development) · [project manual](docs/项目说明书.md).
- **Publication:** CI runs gates, builds and retains review artifacts; it does not create or overwrite Releases. Source changes, published packages and the version loaded locally are separate states.
- **History:** see [GitHub Releases](https://github.com/duruoxian/webai2api/releases).

<details>
<summary>Desktop screenshots</summary>

![Overview](docs/screenshots/overview.png)

| Accounts | API keys |
| --- | --- |
| ![Accounts](docs/screenshots/accounts.png) | ![API keys](docs/screenshots/keys.png) |

| Usage | Connect |
| --- | --- |
| ![Usage](docs/screenshots/usage.png) | ![Connect](docs/screenshots/connect.png) |

</details>

## License and acknowledgements

For personal study and local use only. Follow the websites' terms; do not offer this as a public service. See [DISCLAIMER.md](DISCLAIMER.md).

The DeepSeek adapter core is based on [deepseek2api](https://github.com/safe049/deepseek2api) / [deepseek2api-fixed](https://github.com/duruoxian/deepseek2api-fixed) (MIT). This project uses the [MIT License](LICENSE).
