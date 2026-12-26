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

Magpie saves sign-ins across restarts. If the waiting panel closes early, finish the login window and click **Sign in** again to claim the completed login. The plugin can only claim accounts that still have usable local sign-in data. An incompatible sidecar on the selected port must be stopped by its owner.

## Troubleshooting

The steps below describe the current source checkout. Check that Magpie has loaded both the updated plugin and its matching sidecar. Published packages may differ.

**ZCode reports `model-not-found`.** The current model list is missing the ID saved in the session. Keep your original session and accounts.

1. After updating, quit Magpie completely and reopen it.
2. In **Providers → webai2api**, check that the website and its account are enabled. If the site requires a fresh login, sign in to that site. Click **重新获取模型** to refresh the list.
3. Check that Magpie has selected the model for use by agents. ZCode may show only a subset of the models registered by the plugin. Under `magpie`, look for `webai2api/<model>`.
4. If the error persists, reselect the original model in that session. If the saved model was removed, choose a replacement explicitly. For example, `GLM-5.3` and `GLM-5.3-Flash` are different models. The plugin leaves saved ZCode sessions unchanged.

**A reply is blank or contains only reasoning.** Expand the error details in ZCode. Without a visible answer or usable tool call, the plugin reports `empty_response`. If the stream has already started, the error arrives in the stream. Otherwise the sidecar returns HTTP 422. A missing required tool call or missing argument produces `tool_required_error`. Check the files and tool results before repeating any work. Kimi preserves short replies and uses the history supplied in the current request after a cache miss.

**A login error appears after sign-in.** Check the reason shown with the error.

- `api_key_invalid` indicates a local authorization problem. Quit Magpie completely, reopen it and check the plugin's local sidecar settings if the error persists.
- `upstream_auth` or `account_unavailable` applies to the selected model's website. Check that account and sign in again if needed. Other websites can keep their sign-ins.
- `no_account_available` can mean the account is disabled, missing or bound to another website. Check the account and model selection first. For `pool_cooling`, wait for the indicated retry time.

## Providers and models

The plugin registers one provider, `webai2api`. These are the built-in Magpie IDs. The visible list depends on the local catalogue, enabled websites and accounts.

| Website | Models |
| --- | --- |
| DeepSeek | `deepseek-v4.1-flash` (thinking + web search on by default) |
| 智谱清言 | `GLM-5.4` (platform default), `GLM-5.3-Flash` |
| Kimi | `kimi-k3`, `kimi-k2.8`, `kimi-k2.6` |
| 通义千问 | `qwen3.7-plus`, `qwen3.8-max`, `qwen3.8-omni-flash` |
| 腾讯元宝 | `yuanbao-deepseek` (DeepSeek V4.1 Flash), `hunyuan-4-flash`, `hunyuan-4` |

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

For Yuanbao, Magpie maps `hunyuan-4-flash`, `hunyuan-4` and `yuanbao-deepseek` to the
sidecar IDs `hy4-flash`, `hy4` and `ds`, respectively. The plugin can retain older IDs such as
`yb-hunyuan` and `yb-deepseek-v3` when Magpie still supplies them and the matching Yuanbao
model remains in the catalogue. An explicitly registered ID takes priority over an alias.
Availability and limits depend on the website and account. See the [project manual](https://github.com/duruoxian/webai2api/blob/main/docs/项目说明书.md) for catalogue settings.

<details>
<summary>Account behavior and advanced options</summary>

## Behavior

- **Reasoning levels.** GLM and Qwen expose `low / medium / high`. Yuanbao `ds` and
  `hy4-flash` expose `low / high`; `hy4` stays in expert mode. Unsupported Yuanbao
  efforts return an explicit error rather than silently selecting a different mode.
- **Recovery.** A failed first sidecar start can recover on the next request without recreating
  the provider. Old account-only sign-ins resolve their platform by exact account ID; an
  unconfirmed binding fails instead of silently using another account.
- **Generation limits.** For Kimi, Qwen, GLM and Yuanbao the bundled plugin permits one
  generation per incoming request. A failed response ends the request without switching
  models or accounts, continuing an interrupted answer or retrying a missing tool call.
  The plugin adds `x-should-retry: false` to error responses. Client retries, title
  generation and later tool turns can each create a separate request.
- **Cooldown.** The account stays unavailable until the full wait expires. A local
  `pool_cooling` response includes the remaining seconds in `Retry-After`. Restarting
  the sidecar clears these in-memory timers.
- **Registration.** Once the sidecar is ready, each model refresh requests its catalogue once,
  using `GET /v1/models` with `X-WebAI-Catalog: registry`. Manual refresh adds `?refresh=1`.
  The sidecar waits up to four seconds for data-only rules, then reads the local catalogue.
  Concurrent refreshes share the running sync. It can finish in the background without probing
  website accounts or restoring omitted built-in IDs. If only
  expired accounts qualify for a website, its models remain registered with the tag
  `需重新登录`. Sending a message still requires a working account.
- **Temporary outages.** On connection failures or malformed responses, the plugin can reuse
  the last catalogue for that sidecar, platform and account. A valid empty list or a 401/403
  from the catalogue endpoint clears the previous entries for that scope.

## Accounts

Sign-ins use the website name as the label (`GLM`, `Kimi`, `Qwen`, `Yuanbao` or `DeepSeek`).
Magpie may show a preferred account when several accounts share a provider.

- **Routing.** Each generation reads the current Magpie account. By default, requests for its
  website use that account. Requests for another website use the target website's pool.
  Without a signed-in Magpie account, this mode rejects the request. With `poolMode` enabled,
  the sidecar always selects from the target website's pool.
- **Login status.** Two consecutive website authentication failures for an account cause the
  sidecar to mark it expired and disable it. Usage reports `signIn: "expired"` only for a
  bound account with an explicit `expired` status. A disabled account, lost keys, unknown
  status, pooled usage or an unreachable sidecar preserve the host's sign-in record.
  `kept` does not verify a website login.
- **Generation errors.** For `api_key_invalid`, `upstream_auth` and `account_unavailable`,
  the plugin returns a sidecar 401 to Magpie as 422 to avoid invalidating the whole provider.
  It preserves `X-WebAI-Reason` and adds `X-WebAI2API-Original-Status: 401`. Other 401s pass through.
  If ZCode suggests changing the URL or model name, expand the error details first.
  For `account_unavailable`, check the selected account for that website in Magpie,
  sign in again if needed and refresh the models. A different active account on the same
  website can keep the model listed even when the selected login has expired.
- **Removal.** Magpie may hide **Remove** for an account in use. During usage checks, at most
  once per minute, the plugin removes sidecar copies of accounts missing from Magpie. It skips
  cleanup if it cannot reliably read the host's sign-ins. Pending logins and accounts created
  within the last ten minutes are protected. Refreshing the model list does not trigger cleanup.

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
- Website credentials live in the sidecar's SQLite database. Magpie keeps the account ID, website and display label.
- The plugin never reads or forwards Magpie API keys upstream.

## Development

**R5 source builds.** The checked-in manifest verifies the published `plugin-v0.3.0` asset.
That build predates the R5 backend changes. To use those changes, build the sidecar
from this checkout and set `WEBAI2API_BIN` to its absolute path before starting Magpie.
Keep generated manifests with the corresponding local packages.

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
