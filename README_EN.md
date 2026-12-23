# <img src="plugin/assets/logo.png" width="34" valign="middle" alt=""> webai2api

> 中文文档见 [README.md](README.md)

Turn the web versions of DeepSeek, Zhipu (ChatGLM), Kimi and Qwen into a
unified OpenAI-compatible API. **Two ways to run it** — pick one:

- **Standalone desktop v0.2.0** (local release candidate): double-click the exe to open the admin panel. No Magpie needed.
- **Legacy Magpie plugin compatibility source** (plugin remains 0.2.11 / core 0.2.0 / protocol 1; sidecar unpublished): accounts, models, usage and sign-in live in Magpie's native UI; no separate panel.

Desktop v0.2.0 preserves the existing providers and model catalogue, restores the historical blue logo, and integrates startup/shutdown, account and admin safety, request validation and complete-runtime verification fixes. This release contains desktop ZIPs only, not this tree's legacy plugin tgz or sidecar. Before publication, historical Releases assets cannot substitute for the newly verified local bytes.

## Two ways to run it

### Option A · Standalone desktop (v0.2.0, release candidate)

For people who want a self-contained app with its own window and admin panel.

1. After publication, select desktop **v0.2.0** in [Releases](https://github.com/duruoxian/webai2api/releases). Download `webai2api-desktop-0.2.0-win64.zip` (the compatibility name `webai2api-win64.zip` has identical bytes) and check its `SHA256SUMS.txt`. Until then, use only the verified local artifacts.
2. Unzip it and double-click `webai2api.exe` (no Python install needed).
3. On the first run, if SmartScreen appears: **More info → Run anyway**. If Windows says the file came from the Internet, right-click the exe → Properties → **Unblock**.
4. A window opens on `http://127.0.0.1:8800/`. The panel is local-only with Host/Origin protection and does not require the historical default password; legacy login endpoints remain for compatibility. Never expose the panel publicly. Sign in to each platform from the home page; the address and key for ZCode / opencode are under "Connect my tools"; usage, proxy and model lists are under "Advanced".
5. Close the window or choose Quit in the tray to stop. Data lives in `data/` beside the exe.

> **v0.1.53** remains a historical desktop release and will not be overwritten. The v0.2.0 ZIP wraps the full runtime, usage instructions and per-file `bundle.json` in `webai2api/`; do not mix it with historical archives or manifests from other builds.

### Option B · Legacy Magpie plugin compatibility source (plugin 0.2.11 / core 0.2.0, unpublished)

For people already using Magpie to route models and agents.

1. Install [Magpie](https://usemagpie.ai).
2. Install the plugin (either way):
   - Command line: `magpie plugin add https://github.com/duruoxian/webai2api`
   - UI: Magpie → **Plugins** → **Discover** → **Have one in mind?** → `github:duruoxian/webai2api` → Install
3. No legacy plugin or sidecar is published with this desktop release. Its manifest remains `unpublished` with an empty asset list, so automatic download is disabled. For local compatibility development only, set `WEBAI2API_BIN` to the verified rebuilt exe; do not reuse pins from historical archives.
4. In Magpie → **Providers** → `webai2api` → **Sign in** → pick a site (DeepSeek / Zhipu / Kimi / Qwen). The login uses an embedded WebView2 window, not your daily browser; for CanTrustAI pick **API Key** and paste one.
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

- **Multi-platform**: DeepSeek web, Zhipu chatglm.cn, Kimi (kimi.com), Qwen (chat.qwen.ai) — 10 models
- **Multi-account**: independent credentials per account, pooled and rotated; does not touch your own browser sessions
- **Multi-key**: issue separate API keys per client/use case; enable, disable or delete at any time
- **Tool calling**: supported on all four platforms — opencode, Claude Code and ZCode agents can read/write files and run commands
- **Image input**: DeepSeek and GLM accept images in messages (uploaded to the platform automatically)
- **Usage stats**: input/output tokens per model, account and key
- **Admin panel** (Chinese): manage accounts, keys and usage at `/admin` in the desktop build; the plugin uses Magpie's own Providers / Agents pages
- **Anthropic-compatible**: `POST /v1/messages` (tools + streaming) for native Claude Code / ZCode access
- **Free and open source**: MIT license; no sales, no rentals, no license keys

> Disclaimer: intended for personal study and local use only. Do not
> redistribute or offer it as a public service. See [DISCLAIMER.md](DISCLAIMER.md).

## Desktop version: detailed steps and running from source

> This is Option A above. Skip it if you only want the Magpie plugin.

1. Obtain and verify desktop v0.2.0's `webai2api-desktop-0.2.0-win64.zip`
   as described in Option A, unzip, enter `webai2api/` and run
   `webai2api.exe` (no Python needed).
2. SmartScreen may warn about an unsigned binary on first run — this is the
   default Windows prompt, not a virus. Click "More info" → "Run anyway".
   If Windows flags the file as downloaded, right-click the exe → Properties
   → "Unblock".
3. The service starts and opens the admin panel
   (`http://127.0.0.1:8800/admin`), which is local-only with Host/Origin
   protection and does not require the historical default password; legacy
   login endpoints remain for compatibility. Closing the panel window stops the service.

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

Available models: `deepseek-chat` / `deepseek-reasoner` / `GLM-5.3` /
`GLM-5.3-Flash` / `kimi-k3` / `kimi-k2.8` / `kimi-k2.6` / `qwen3.7-plus` /
`qwen3.8-max` / `qwen3.8-omni-flash`.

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

Synchronize the desktop version in `pyproject.toml`, `webai2api/__init__.py`, both panel cache parameters and active documentation. The existing strict gate also requires the manifest core to match; both npm package versions remain 0.2.11 and the manifest remains unpublished with no assets.

```powershell
# 1. Source/tag contract; a wrong version tag must fail
python -B scripts/check_versions.py --strict --tag v0.2.0
# 2. Offline tests: fresh WAPI_DATA_DIR, WAPI_SECRET_BACKEND=file, audit hook blocking non-loopback connects
python -B -m pytest -p no:cacheprovider tests -q --ignore=tests/test_deepseek_pow_robust.py -k "not pow"
node --test "plugin/test/*.test.mjs"
node plugin/scripts/check-plugin.mjs
# 3. Build with python -B -m PyInstaller webai2api.spec into a new directory; never overwrite daily instances
# 4. Copy scripts/usage.txt, pin the full runtime with scripts/gen_bundle.py, verify directory and ZIP
# 5. Produce identical named/compatibility desktop ZIPs and real SHA256SUMS.txt; review before separate publication approval
```

This acceptance run excludes PoW and does not use real accounts, browsers or daily service ports. CI only checks contracts, builds and uploads review artifacts with `contents: read`; it never creates or overwrites a GitHub Release. Only the locally verified final bytes may be published.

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

**v0.2.0 (2026-12-23, release candidate):** preserves the complete desktop feature set and blue logo; integrates lifecycle, account/admin safety, stream termination and gateway validation fixes; delivers a full-runtime per-file pin, verified desktop ZIPs and real checksums. CI no longer publishes releases. Legacy plugin 0.2.11 keeps its existing scope; no tgz or sidecar is released here.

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
