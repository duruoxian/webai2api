<p align="center"><img src="assets/logo.png" width="96" alt="webai2api logo"></p>

# webai2api for Magpie

<p align="center">Use DeepSeek, GLM, Kimi, Qwen and Tencent Yuanbao web accounts in [Magpie](https://usemagpie.ai) — one local headless sidecar, no separate panel.</p>

> Community project. Not affiliated with Magpie or the upstream AI websites, and not reviewed by Magpie. Use at your own risk and for personal use only.

This plugin turns the web versions of five AI services into one Magpie provider, `webai2api`.
Sign in to each website from the provider's **Sign in** menu; models, accounts and usage appear in
Magpie's native UI. The sidecar that speaks to each website starts automatically and listens only
on `127.0.0.1`.

## Install & sign in

Release versions are **plugin 0.5.0 / sidecar 0.3.0 / protocol 1**.
The target [GitHub Release](https://github.com/duruoxian/webai2api/releases/tag/plugin-v0.3.0)
contains `magpie-webai2api-0.5.0.tgz`, the complete Windows x64 sidecar and its pinned manifest.
A release is available only when those assets have actually been published; a prepared local
manifest alone does not prove availability. The default branch supplies this plugin line.
No npm-registry publication is implied by the package name; install through Magpie's GitHub
entry below or the verified local archive. macOS/Linux binary downloads are not yet validated.

```bash
magpie plugin add https://github.com/duruoxian/webai2api
magpie plugin                      # inspect registration; sign in below
```

The first request downloads the sidecar pinned by the plugin's packaged `release-manifest.json`.
The plugin verifies the archive's exact size and SHA-256, then checks the complete `bundle.json`
file set before atomically caching the full runtime, including `_internal/`. Cache reuse checks
all pinned files again. An unprepared manifest fails explicitly rather than using an unverified
executable. An incompatible sidecar already on the selected port must be stopped before retrying;
the plugin does not terminate an instance it does not own.

To use a local build, set `WEBAI2API_BIN` to its `webai2api.exe` (or `WEBAI2API_PYTHON`
for a source checkout). Explicit local executable/interpreter overrides are user-trusted development
paths, not authenticated release downloads.

Then, in Magpie:

1. Open the `webai2api` provider and pick **Sign in → 登录 DeepSeek / 智谱清言 / Kimi / 通义千问 / 腾讯元宝**.
   A local login window (embedded WebView2, not your daily browser) opens for that website; when
   it finishes, Magpie creates the account and refreshes the model list.
2. Call models as `webai2api/<model>`, e.g. `webai2api/deepseek-v4.1-flash`.

No separate reverse-proxy process, tray icon or admin panel is needed. The plugin starts the
sidecar on demand and reuses one instance for all five websites. A finished sign-in survives
Magpie restarts; if the wait panel closes early, finish the login window and click **Sign in**
once more — the account is claimed without signing in again.

## Providers and models

The plugin registers a single provider, `webai2api`, whose model list covers all five websites:

| Website | Models |
| --- | --- |
| DeepSeek | `deepseek-v4.1-flash` (thinking + web search on by default) |
| 智谱清言 | `GLM-5.4` (platform default), `GLM-5.3-Flash` |
| Kimi | `kimi-k3`, `kimi-k2.8`, `kimi-k2.6` |
| 通义千问 | `qwen3.7-plus`, `qwen3.8-max`, `qwen3.8-omni-flash` |
| 腾讯元宝 | `ds` (DeepSeek V4.1 Flash), `hy4-flash`, `hy4` |

GLM's catalogue default is `GLM-5.4`; the built-in `GLM-5.3` entry is retired.
The sidecar now defaults `internal.selected_model` to `glm-5.4` for `GLM-5.4` and
`glm-5.3-flash` for `GLM-5.3-Flash`. These values were observed in two user-authorized,
fresh official-website chats on **2026-12-23**, one per model in quick mode; both replied `OK`.
Both website requests used `assistant_id: "65940acff94777010aa6b796"`,
`/chatglm/agent-api/chat/stream`, `chat_mode: "main_chat"` and `reasoning_effort: "low"`.
This website evidence covers quick mode and version mapping, not adapter endpoint/mode parity.
A separate same-day check through the daily Magpie sidecar sent one fresh short-text request per
model: both returned HTTP 200, `OK`, and a normal stop. The installed executable's request builder
was also checked offline to include the corresponding `meta_data.selected_model`.
Deep/extreme reasoning, tools, images and other features are not validated by these checks;
no general `verified` or quality-pass status is set.

Loading fills only missing, null or empty selectors on existing built-in `provider: "chatglm"`
records for these two IDs. It does not restore deleted models or an empty v2 catalogue,
overwrite explicit nonempty selectors, or take over a same-named custom provider/ownership.
The adapter passes through the configured selector; other IDs are not guessed from names,
and retired GLM-5.3 selectors or verification evidence are never inherited.
Catalogue IDs and echoed response model names alone do not prove which upstream version answered.

Yuanbao keeps the same `webai2api` provider: use `webai2api/ds`, `webai2api/hy4-flash`
or `webai2api/hy4`. `ds` and `hy4-flash` expose only `low` (快速会话 / 快速回答)
and `high` (思考 / 深度思考); `hy4` is the fixed expert mode. Existing `yb-hunyuan`
and `yb-deepseek-v3` request IDs and stored model records migrate compatibly, but are no longer
advertised. A custom explicitly registered ID takes priority over a compatibility alias.
Names follow the current product requirement; registration does not prove upstream availability
or limits. A local clean-install check is distinct from a published GitHub download check.

The **Sign in** menu offers one entry per website, so one
provider row holds accounts from different websites; each account is routed to its own website.
New upstream models come from the sidecar catalogue (`data/models.json`), so adding a model does
not require a plugin change. `variants` / `tag` in that file become Magpie reasoning levels and
model tags.

## Behavior

- **Reasoning levels.** GLM and Qwen expose `low / medium / high`. Yuanbao `ds` and
  `hy4-flash` expose `low / high`; `hy4` stays in expert mode. Unsupported Yuanbao
  efforts return an explicit error rather than silently selecting a different mode.
- **Recovery.** A failed first sidecar start can recover on the next request without recreating
  the provider. Old account-only sign-ins resolve their platform by exact account ID; an
  unconfirmed binding fails instead of silently using another account.
- **Rate-limit fallback.** DeepSeek and GLM do not fall back. Kimi and Qwen retry with the next
  model in the same provider on 429/5xx; successful fallbacks carry the
  `x-webai2api-fallback` response header so the actual model is visible.
- **Account pooling.** By default one Magpie account maps to one website account. Enable the
  shared pool in the provider's Magpie options to let the sidecar rotate across all signed-in
  accounts with session stickiness, cooldown on rate limits and a daily request cap.

## Accounts

Each sign-in becomes an account named after its website plus the last four characters of the
sidecar id, for example `DeepSeek 网页版 · 3f65` or `智谱清言 · 1017`. Several websites, or several
accounts of one website, can live under the same provider row; requests are routed to the account
whose website matches the model.

- Removing an account: Magpie shows **Remove** under the `⋯` menu of accounts that are not in use.
  The account currently in use (typically the only one) has no Remove — sign in to a second account
  of the same website first, or run `magpie plugin logout webai2api` to clear every account at once.
- Removed accounts are cleaned up: the plugin compares Magpie's sign-ins with the sidecar and
  deletes the copies Magpie no longer has, on the next model/usage refresh (a 10-minute grace
  window protects a sign-in that is still being saved).
- Expired web sign-ins (DeepSeek answers `40003 Authorization Failed`) are disabled automatically
  and the request fails with "credential expired". Sign in again to replace the account.
- Without `poolMode`, requests made while no account is signed in fail instead of silently using an
  old sidecar account left over from a removed sign-in.

## Options

| Option | Where | Default | Meaning |
| --- | --- | --- | --- |
| `poolMode` | provider options (`共享账号池`) | `false` | Rotate all signed-in accounts for this website instead of pinning one. |
| `port` | plugin options | `18321` | Loopback port for the sidecar. |
| `loginTimeoutMs` | plugin options | `600000` | How long the plugin waits for a sign-in. The login window itself stays open for 30 minutes. |

## How it works

```text
Agent ─► Magpie gateway ─► webai2api plugin (Bun) ─► headless sidecar (127.0.0.1:18321) ─► website
```

The plugin only declares providers, orchestrates sign-in, forwards requests and reports usage.
Web protocols, sessions and tool calling stay in the Python sidecar.

## Security

- The sidecar binds only to `127.0.0.1` and every internal call uses a random Bearer token stored
  under the plugin data directory (`webai2api/data/internal-token`, relative to Magpie's plugin `input.directory`).
- Website credentials live in the sidecar's SQLite database; the plugin stores only the account id.
- The plugin never reads or forwards Magpie API keys upstream.

## Development

The repository does not commit sidecar binaries. Build into a **new output directory** before
installing from source; the build script preserves existing `plugin/bin` and other output:

```bash
WEBAI2API_BUILD_PYTHON=.venv-p0/Scripts/python.exe bash plugin/scripts/build-sidecar.sh
node --test "plugin/test/*.test.mjs"
.venv-p0/Scripts/python.exe -m pytest tests/test_headless_mode.py tests/test_internal_api.py
```

Use the executable path printed by the build as `WEBAI2API_BIN`. Both root and nested npm
packages run a prepack gate requiring a prepared, version-consistent release manifest. Prepare
that manifest from the actual build archive, never from placeholder hashes:

```bash
.venv-p0/Scripts/python.exe scripts/stage_release.py --dist <new-build-directory> --plugin-manifest plugin/release-manifest.json
.venv-p0/Scripts/python.exe scripts/check_versions.py --strict --require-assets
node plugin/scripts/check-plugin.mjs --require-assets --sidecar-archive <new-build-directory>/webai2api-sidecar-0.3.0-win64.zip
```

These commands prepare local artifacts only; they do not upload a release or claim its URL exists.

Then install the checkout directly:

```bash
magpie plugin add ./plugin
```

Without a bundled binary, set `WEBAI2API_BIN` (path to `webai2api.exe`) or `WEBAI2API_PYTHON`
(Python interpreter; the plugin runs `python -m webai2api --headless`).

For a clean local-host check without touching existing Magpie configuration:

- Point `USERPROFILE` (Windows), `HOME`, `XDG_CONFIG_HOME` and `XDG_CACHE_HOME` at a
  new test directory; on Windows changing `HOME` alone is not sufficient.
- Set `MAGPIE_NO_ACCOUNTS=1` and `MAGPIE_NO_KEYCHAIN=1`, use a separate gateway
  address, and supply a trusted installed Bun through `MAGPIE_BUN` if downloads
  are not part of the check.
- **Before loading the plugin**, preconfigure its `port`, `download:false` and
  local `bin` in that temporary host's plugin options. The plugin starts checking
  its sidecar at factory load, so changing the port after installation is too late.
  On Windows, use the same normalized absolute plugin path for preconfiguration,
  installation and enablement; alternate slash spellings can create duplicate entries.
- Inspect `plugin list --json`, `providers` and `models` first. In a fresh unsigned-in
  host, short-lived CLI commands may show an empty cached provider/model list even
  when the plugin module loaded correctly; this does not prove model discovery.
  Verify discovery separately through the native host's provider refresh and confirm
  that model URLs point at the test sidecar. Do not populate a fake sign-in or model cache.
  A `provider test` sends a real generation request, and `provider models` fetches
  the provider's model list; neither is an offline registration-only check.

A local install or mock test does not validate the GitHub asset URL or a signed release.

## License

MIT
