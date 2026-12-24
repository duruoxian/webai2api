<p align="center"><img src="assets/logo.png" width="96" alt="webai2api logo"></p>

# webai2api for Magpie

Use DeepSeek, GLM, Kimi, Qwen and Tencent Yuanbao web accounts in [Magpie](https://usemagpie.ai), under one provider: `webai2api`. No separate panel is needed.

> Community project, not affiliated with or reviewed by Magpie or the upstream websites. For personal use only.

## Install & sign in

**Published: plugin 0.5.0 / sidecar 0.3.0 / protocol 1.**
Available from [GitHub Release](https://github.com/duruoxian/webai2api/releases/tag/plugin-v0.3.0) and [npm](https://www.npmjs.com/package/magpie-webai2api/v/0.5.0). Complete sidecar downloads currently cover **Windows x64** only; macOS/Linux binaries are not validated.

1. Install [Magpie](https://usemagpie.ai), then add the plugin:
   ```bash
   magpie plugin add https://github.com/duruoxian/webai2api
   ```
   Or add `github:duruoxian/webai2api` from Magpie's Plugins page.
2. Open **Providers → webai2api → Sign in**, choose a website, and finish signing in through its embedded WebView2 window.
3. In **Agent**, select `webai2api/<model>`, for example `webai2api/GLM-5.4`, and start chatting.

The matching sidecar downloads and starts automatically. The plugin verifies its size, SHA-256 and complete runtime file set on installation and cache reuse. No Python install or manually managed proxy is needed.

**Upgrading:** back up Magpie configuration and plugin data, update the existing entry, then refresh or restart Magpie. Do not add duplicate local-path entries. Source updates, published packages and the version actually loaded in your daily Magpie are separate states.

Sign-ins survive restarts. If the waiting panel closes early, finish the login window and click **Sign in** again to claim the account without repeating the website login. An incompatible sidecar on the selected port must be stopped by its owner; the plugin never terminates an instance it does not own.

## Providers and models

The plugin registers a single provider, `webai2api`, whose model list covers all five websites:

| Website | Models |
| --- | --- |
| DeepSeek | `deepseek-v4.1-flash` (thinking + web search on by default) |
| 智谱清言 | `GLM-5.4` (platform default), `GLM-5.3-Flash` |
| Kimi | `kimi-k3`, `kimi-k2.8`, `kimi-k2.6` |
| 通义千问 | `qwen3.7-plus`, `qwen3.8-max`, `qwen3.8-omni-flash` |
| 腾讯元宝 | `ds` (DeepSeek V4.1 Flash), `hy4-flash`, `hy4` |

GLM defaults to `GLM-5.4`; only `GLM-5.4` and `GLM-5.3-Flash` remain built in. Website selectors and basic short-text requests were checked for both models; advanced reasoning, tools and images are not fully validated.

<details>
<summary>GLM selection and validation details</summary>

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

</details>

Yuanbao keeps the same `webai2api` provider: use `webai2api/ds`, `webai2api/hy4-flash`
or `webai2api/hy4`. `ds` and `hy4-flash` expose only `low` (快速会话 / 快速回答)
and `high` (思考 / 深度思考); `hy4` is the fixed expert mode. Existing `yb-hunyuan`
and `yb-deepseek-v3` request IDs and stored model records migrate compatibly, but are no longer
advertised. A custom explicitly registered ID takes priority over a compatibility alias.
Availability and limits depend on the website and account. The sidecar supplies the model catalogue; see the [project manual](https://github.com/duruoxian/webai2api/blob/main/docs/项目说明书.md) for custom entries. Adding a name alone does not implement upstream support.

<details>
<summary>Account behavior and advanced options</summary>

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

</details>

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
(Python interpreter; the plugin runs `python -m webai2api --headless`). These are trusted local development overrides, not verified release downloads.

<details>
<summary>Local host acceptance checks (developers)</summary>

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

</details>

CI produces review artifacts only; it does not publish or replace Release assets. Later source fixes are not automatically included in an existing published sidecar.

## License

MIT
