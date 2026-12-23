# <img src="plugin/assets/logo.png" width="34" valign="middle" alt=""> webai2api

> 中文文档见 [README.md](README.md)

The desktop build proxies DeepSeek, Zhipu (ChatGLM), Kimi and Qwen web accounts
through one OpenAI-compatible API; the Magpie plugin also registers Tencent Yuanbao models.
**Two ways to run it** — pick one:

- **Magpie plugin 0.5.0 / core and sidecar 0.3.0**: accounts, models, usage and sign-in live in Magpie's native UI; no separate panel. The default branch provides this release line.
- **Standalone desktop 0.2.0**: runs without Magpie on its own maintenance line, retaining its original provider scope. Do not mix its runtime with the plugin sidecar.

Release targets are `plugin-v0.3.0` and `v0.2.0`; a version is published only when its actual Release assets are available. Binary delivery currently covers **Windows x64**; macOS / Linux builds are not claimed as validated.

## Two ways to run it

### Option A · Standalone desktop 0.2.0

For people who want a self-contained app with its own window and admin panel.

1. Open [desktop v0.2.0](https://github.com/duruoxian/webai2api/releases/tag/v0.2.0) and download `webai2api-desktop-0.2.0-win64.zip` (also available with the identical-byte compatibility name `webai2api-win64.zip`). The plugin's Latest release is not the desktop bundle.
2. Unzip it and double-click `webai2api.exe` (no Python install needed).
3. On the first run, if SmartScreen appears: **More info → Run anyway**. If Windows says the file came from the Internet, right-click the exe → Properties → **Unblock**.
4. A local window opens on `http://127.0.0.1:8800/` using local access protection rather than a default admin password. Sign in to each platform from the home page; the address and key for ZCode / opencode are under "Connect my tools"; usage, proxy and model lists are under "Advanced".
5. Close the window or choose Quit in the tray to stop. Data lives in `data/` beside the exe.

> Before upgrading, exit the old app and back up its `data/` directory. Extract the complete new runtime into a new location; do not replace only the exe or overwrite `_internal/`. Historical releases may behave differently from this maintenance line.

### Option B · Magpie plugin 0.5.0

> The [plugin Release](https://github.com/duruoxian/webai2api/releases/tag/plugin-v0.3.0) provides the plugin archive and matching complete sidecar. Default GitHub installation reads the default branch. For local checkout testing, see [plugin development](plugin/README.md#development).

For people already using Magpie to route models and agents.

1. Install [Magpie](https://usemagpie.ai).
2. Install the plugin (either way):
   - Command line: `magpie plugin add https://github.com/duruoxian/webai2api`
   - UI: Magpie → **Plugins** → **Discover** → **Have one in mind?** → `github:duruoxian/webai2api` → Install
3. First use downloads the manifest-pinned complete Windows x64 sidecar, verifying its size, SHA-256 and full runtime file set before caching. Cache reuse is verified too.
4. In Magpie → **Providers** → `webai2api` → **Sign in** → pick a site (DeepSeek / Zhipu / Kimi / Qwen / Tencent Yuanbao). The login uses an embedded WebView2 window, not your daily browser.
5. In Magpie → **Agent**, pick `webai2api/<model>`, e.g. `webai2api/deepseek-v4.1-flash`.

No separate panel, tray icon or standalone proxy process: accounts, models and usage are all in Magpie's UI.
See [plugin/README.md](plugin/README.md) for the provider, sign-in and model details.

## Screenshots (desktop panel)

**Overview** — account health, per-model usage and request stats at a glance:

![Login](docs/screenshots/login.png)

![Overview](docs/screenshots/overview.png)

| Accounts | API Keys |
|---|---|
| ![Accounts](docs/screenshots/accounts.png) | ![API Keys](docs/screenshots/keys.png) |

| Usage | Connect |
|---|---|
| ![Usage](docs/screenshots/usage.png) | ![Connect](docs/screenshots/connect.png) |

## Features

- **Multi-platform**: the Magpie plugin covers DeepSeek, Zhipu, Kimi, Qwen and Tencent Yuanbao. Yuanbao uses `ds` (DeepSeek V4.1 Flash, fast/thinking), `hy4-flash` (quick/deep) and `hy4` (expert), without a `yb-` prefix. Existing `yb-*` requests and model configurations remain migration-compatible. Names follow the current product requirement; upstream availability, limits and remote clean installation require version-specific validation.
- **Multi-account**: independent credentials per account, pooled and rotated; does not touch your own browser sessions
- **Multi-key**: issue separate API keys per client/use case; enable, disable or delete at any time
- **Tool calling**: supported on the four desktop platforms — opencode, Claude Code and ZCode agents can read/write files and run commands
- **Image input**: DeepSeek and GLM accept images in messages (uploaded to the platform automatically)
- **Usage stats**: input/output tokens per model, account and key
- **Admin panel** (Chinese): manage accounts, keys and usage at `/admin` in the desktop build; the plugin uses Magpie's own Providers / Agents pages
- **Anthropic-compatible**: `POST /v1/messages` (tools + streaming) for native Claude Code / ZCode access
- **Free and open source**: MIT license; no sales, no rentals, no license keys

> Disclaimer: intended for personal study and local use only. Do not
> redistribute or offer it as a public service. See [DISCLAIMER.md](DISCLAIMER.md).

## Desktop version: detailed steps and running from source

> This is Option A above. Skip it if you only want the Magpie plugin.

1. Download `webai2api-win64.zip` from
   [Releases](https://github.com/duruoxian/webai2api/releases), unzip and run
   `webai2api.exe` (no Python needed).
2. SmartScreen may warn about an unsigned binary on first run — this is the
   default Windows prompt, not a virus. Click "More info" → "Run anyway".
   If Windows flags the file as downloaded, right-click the exe → Properties
   → "Unblock".
3. The service starts and opens the admin panel
   (`http://127.0.0.1:8800/admin`, default password `admin`). Closing the
   panel window stops the service.

Source code also runs on Python 3.12+ (Windows/Linux/macOS):

```bash
git clone <this repo>
cd webai2api
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -e .
python -m webai2api            # default http://127.0.0.1:8800
```

## Add accounts

> In the desktop build this is the panel's account page; in the Magpie plugin, use the provider's Sign in menu.

Two ways, from the panel's account page:

**Built-in browser login (recommended)**

1. Create an account with a name only, leave the credential fields empty;
2. Click the account's "浏览器登录" (browser login) button — an embedded
   WebView2 window opens (not your daily browser);
3. Sign in to the platform normally (verification code / password / QR);
4. Credentials are captured and saved automatically.

Each account gets its own browser profile directory
(`data/browser_profiles/<account id>`), so accounts never interfere with
each other or with your own browser.

**Manual credentials**

Paste this in the platform page's F12 console (DeepSeek example):

```javascript
copy(JSON.stringify({
  t: localStorage.getItem('userToken'),
  d: localStorage.getItem('deepseek-device-id:chat'),
  s: localStorage.getItem('settingsJwt'),
  c: document.cookie
}));
```

| Panel field | Value |
|---|---|
| auth_token | `value` of `t` (without the `Bearer ` prefix) |
| device_id | `d` |
| settings_token | `value.jwt` of `s` |
| cookie | `c` |

## Connect clients

> Desktop: use the panel's key and `http://127.0.0.1:8800/v1`. Magpie plugin: pick `webai2api/<model>` in Magpie's Agent page.

Model catalogue: `deepseek-chat` / `deepseek-reasoner` / `GLM-5.4` /
`GLM-5.3-Flash` / `kimi-k3` / `kimi-k2.8` / `kimi-k2.6` / `qwen3.7-plus` /
`qwen3.8-max` / `qwen3.8-omni-flash`.

> GLM's catalogue default is `GLM-5.4`, alongside `GLM-5.3-Flash`; the built-in `GLM-5.3`
> entry is retired. Website version selectors for these two models remain unverified, and this
> update has no live GLM account/generation acceptance. Catalogue IDs or echoed response model
> names do not prove the upstream version. Explicit per-model website `selected_model`
> configuration is supported, but no unverified selectors are prepopulated; see the
> [model configuration guide](docs/models-config-template.md#智谱网页选模).

> `qwen3.8-max` is experimental: unstable under web proxying (occasional
> incoherent output, a model-side issue). Prefer `qwen3.7-plus` when quality
> matters.

**OpenAI-compatible clients** (opencode, Cherry Studio, ...):

- Base URL: `http://127.0.0.1:8800/v1`
- API key: a `sk-...` key generated in the panel

`127.0.0.1` means "the machine running webai2api" — everyone runs their own
instance and points their clients at their own.

**Anthropic-native clients** (Claude Code / ZCode) use `/v1/messages`:

- `ANTHROPIC_BASE_URL`: `http://127.0.0.1:8800`
- `ANTHROPIC_AUTH_TOKEN` (or `ANTHROPIC_API_KEY`): your `sk-...` key
- Example: `claude -p "hi" --model webai2api/GLM-5.3-Flash`

**opencode example** — the panel's key page can write the provider config
into opencode with one click (with backup and removal). Manual setup in
`~/.config/opencode/opencode.jsonc` (V2 format):

```jsonc
"webai2api": {
  "package": "@opencode/ai/providers/openai-compatible",
  "name": "webai2api",
  "settings": {
    "baseURL": "http://127.0.0.1:8800/v1",
    "apiKey": "sk-your-key",
    "maxRetries": 0
  },
  "compatibility": { "streamUsage": true },
  "models": {
    "deepseek-chat": { "name": "DeepSeek Chat (web)",
      "capabilities": { "input": ["image", "text"], "output": ["text"],
        "reasoning": { "supported": false } },
      "limit": { "context": 1000000, "output": 384000 } },
    "deepseek-reasoner": { "name": "DeepSeek Reasoner (web)",
      "capabilities": { "input": ["image", "text"], "output": ["text"],
        "reasoning": { "supported": true } },
      "limit": { "context": 1000000, "output": 384000 } }
  }
}
```

## Building the exe

```bash
build-exe.cmd
```

Output: `dist/webai2api/webai2api.exe` (~60 MB). Proxying itself is pure
HTTP and needs no browser at runtime; only credential login uses the
system-installed WebView2 in an embedded window.

## Maintainer guide

```powershell
# 1. Bump the version in 4 places: webai2api/__init__.py / pyproject.toml / web/index.html (?v= twice)
# 2. Full test suite (must be green)
.venv\Scripts\python.exe -m pytest tests -q
# 3. Local build (must use python -m; calling pyinstaller.exe directly fails silently)
.venv\Scripts\python.exe -m PyInstaller webai2api.spec --noconfirm --distpath dist --workpath build
# 4. Deploy to the dev instance 8800: stop the process before overwriting
# 5. Smoke test: all four platforms, minimal chat + full tool chain
.venv\Scripts\python.exe scripts\smoke_test.py
# 6. push main → tag vX.Y.Z → CI builds and creates the GitHub Release
```

## Directory layout

```
webai2api/
├── webai2api/
│   ├── app.py            # FastAPI application assembly
│   ├── gateway.py        # OpenAI-compatible gateway (auth + routing + usage)
│   ├── admin_api.py      # Panel backend API
│   ├── anthropic_adapter.py  # Anthropic Messages adapter (/v1/messages)
│   ├── login_webview.py  # Embedded WebView2 credential login
│   ├── store.py          # SQLite storage (accounts/keys/usage)
│   ├── web/index.html    # Admin panel (single file)
│   └── adapters/
│       ├── base.py          # Account client / pool / two-tier selection
│       ├── tool_bridge.py   # Tool-calling bridge (inject/parse/seam/degraded forms)
│       ├── reasoning_bridge.py  # Reasoning fallback bridge
│       ├── deepseek/     # DeepSeek core (based on deepseek2api, MIT)
│       ├── chatglm/      # Zhipu (delta+finish calibration, native tool_calls)
│       ├── kimi/         # Kimi (Connect protocol, DSML XML+CDATA)
│       └── qwen/         # Qwen (per-account hidden-browser relay)
├── data/                 # database / browser profiles (gitignored)
└── webai2api.spec        # PyInstaller spec
```

## Version history

See [GitHub Releases](https://github.com/duruoxian/webai2api/releases).
v0.1.50: four-platform parity (tool-call validation, empty-response retry,
reasoning dual-channel, required enforcement, continuation seam trimming),
multi-account auth failover + two-tier selection, unified usage accounting,
panel test grid, and removal of the legacy paid/lite editions (single free
edition since v0.1.36).

## Acknowledgements & license

The DeepSeek adapter core is based on
[deepseek2api](https://github.com/safe049/deepseek2api) /
[deepseek2api-fixed](https://github.com/duruoxian/deepseek2api-fixed)
(MIT License). The gateway, panel and multi-account layers are MIT as well —
see `LICENSE`.

Free code signing provided by [SignPath Foundation](https://signpath.org):
*Free code signing provided by SignPath.io, certificate by SignPath
Foundation.* Signing policy: [CODE_SIGNING.md](CODE_SIGNING.md).
