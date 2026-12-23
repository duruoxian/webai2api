<p align="center"><img src="assets/logo.png" width="96" alt="webai2api logo"></p>

# webai2api for Magpie

<p align="center">Use DeepSeek, GLM, Kimi, Qwen and CanTrustAI web accounts in [Magpie](https://usemagpie.ai) — one local headless sidecar, no separate panel.</p>

> Community project. Not affiliated with Magpie or the upstream AI websites, and not reviewed by Magpie. Use at your own risk and for personal use only.

This plugin turns the web versions of five AI services into one Magpie provider, `webai2api`.
Sign in to each website from the provider's **Sign in** menu; models, accounts and usage appear in
Magpie's native UI. The sidecar that speaks to each website starts automatically and listens only
on `127.0.0.1`.

## Install & sign in

```bash
magpie plugin add https://github.com/duruoxian/webai2api
magpie plugin                      # checks installation; does not imply signed in
```

This desktop branch retains **legacy plugin 0.2.11 / core 0.2.0 / protocol 1** for local
compatibility development. The desktop v0.2.0 release does not publish a legacy plugin tgz or
sidecar. Its manifest is explicitly `unpublished` with no assets: the core pin is synchronized
for the source contract, not a claim that `plugin-v0.2.0` or its downloads exist.
Automatic installation is unavailable. Set `WEBAI2API_BIN` to the verified rebuilt
`webai2api.exe` (`WEBAI2API_PYTHON` selects a source checkout); never reuse historical archive pins.

The sidecar cache verifies archive size/SHA-256, the complete runtime file set and `bundle.json`
before installation and on reuse. It never treats an old executable with the same version as
interchangeable with a newly pinned archive.

Then, in Magpie:

1. Open the `webai2api` provider and pick **Sign in → 登录 DeepSeek / 智谱清言 / Kimi / 通义千问**.
   A local login window (embedded WebView2, not your daily browser) opens for that website; when
   it finishes, Magpie creates the account and refreshes the model list.
2. For CanTrustAI, pick **Sign in → CanTrustAI API Key** and paste a key — the plugin creates the
   matching sidecar account.
3. Call models as `webai2api/<model>`, e.g. `webai2api/deepseek-v4.1-flash`.

No separate reverse-proxy process, tray icon or admin panel is needed. The plugin starts the
sidecar on demand and reuses one instance for all five websites. A finished sign-in survives
Magpie restarts; if the wait panel closes early, finish the login window and click **Sign in**
once more — the account is claimed without signing in again.

## Providers and models

The plugin registers a single provider, `webai2api`, whose model list covers all five websites:

| Website | Models |
| --- | --- |
| DeepSeek | `deepseek-v4.1-flash` (thinking + web search on by default) |
| 智谱清言 | `GLM-5.3`, `GLM-5.3-Flash` |
| Kimi | `kimi-k3`, `kimi-k2.8`, `kimi-k2.6` |
| 通义千问 | `qwen3.7-plus`, `qwen3.8-max`, `qwen3.8-omni-flash` |
| CanTrustAI | `ct-deepseek-v4.1-flash` and five more |

The **Sign in** menu offers one entry per website (plus an API-key entry for CanTrustAI), so one
provider row holds accounts from different websites; each account is routed to its own website.
New upstream models come from the sidecar catalogue (`data/models.json`), so adding a model does
not require a plugin change. `variants` / `tag` in that file become Magpie reasoning levels and
model tags.

## Behavior

- **Reasoning levels.** GLM and Qwen models expose `low / medium / high` variants, mapped to the
  upstream fast / deep / thinking modes.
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

The repository does not ship the 80 MB sidecar binary. Build it locally before installing from source:

```bash
bash plugin/scripts/build-sidecar.sh      # creates a new private artifact directory; no publication
node --test "plugin/test/*.test.mjs"      # plugin unit tests
python -m pytest tests/test_headless_mode.py tests/test_internal_api.py
```

Package a release only after putting the newly verified `release-manifest.json` in `plugin/`;
root and nested `npm pack` both require real asset pins. On Windows, use the same normalized
absolute plugin path for installation, configuration and enabling to avoid duplicate entries.
A short-lived, signed-out CLI can report an empty cached model list; actual host initialization
and a provider refresh are the discovery check, not a fabricated login or cache.

For local development, install the checkout directly:

```bash
magpie plugin add ./plugin
```

Without a bundled binary, set `WEBAI2API_BIN` (path to `webai2api.exe`) or `WEBAI2API_PYTHON`
(Python interpreter; the plugin runs `python -m webai2api --headless`).

Sandbox test without touching your real Magpie config:

```bash
sb=$(mktemp -d)
m() { env HOME=$sb XDG_CONFIG_HOME=$sb/.config XDG_CACHE_HOME=$sb/.cache MAGPIE_ADDR=127.0.0.1:3499 magpie "$@"; }
m plugin add ./plugin </dev/null
m plugin
m provider test webai2api deepseek-v4.1-flash
```

## License

MIT
