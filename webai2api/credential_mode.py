"""凭据模式判定（设计书 §5.10.2 / §7.5）。

`credential_mode` 是平台能力（`platform_caps.py`），但每个账号可以在
`accounts.profile["credential_mode"]` 里显式覆盖。两种模式：

- `credentials`：账号行有 auth_token 或 cookie 才算就绪（现状，四家网页 provider）。
- `profile`：**不抽取凭证**，判据是「`browser_profiles/<acc_id>` 目录存在
  且 `profile.login.ok` 为真」——元宝 state-only 登录。

`adapters.base.account_ready()` 是这里的薄包装，所以 6 处调用点自动继承，
不需要在各处再判断 provider。

身份锚（§5.10.2）：`identity.digest` 只允许加盐 HMAC 前 32 位十六进制，
原始昵称/邮箱/手机号一律不落库、不进日志；`src ∈ {attr,text,avatar,none}`。
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

from .paths import user_data_dir
from .platform_caps import LOGIN_CREDENTIALS, LOGIN_STATE_ONLY, effective_caps

MODE_CREDENTIALS = LOGIN_CREDENTIALS
MODE_PROFILE = "profile"
IDENTITY_SOURCES = ("attr", "text", "avatar", "none")
PURGE_ENV = "WAPI_LOGIN_PURGE_ON_FAILURE"


# ── profile 目录与 profile JSON ──────────────────────────

def profiles_root() -> Path:
    return Path(user_data_dir()) / "browser_profiles"


def profile_dir(account_id: str) -> Path:
    return profiles_root() / str(account_id or "")


def profile_exists(account_id: str) -> bool:
    try:
        return profile_dir(account_id).is_dir()
    except OSError:
        return False


def load_profile(account: dict | None) -> dict:
    """账号行的 profile 列（TEXT JSON）→ dict；坏值按空 dict 处理。"""
    if not account:
        return {}
    raw = account.get("profile")
    if isinstance(raw, dict):
        return dict(raw)
    try:
        data = json.loads(str(raw or "") or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _login_block(profile: dict) -> dict:
    block = profile.get("login")
    return block if isinstance(block, dict) else {}


def _identity_block(profile: dict) -> dict:
    block = profile.get("identity")
    return block if isinstance(block, dict) else {}


# ── 模式与就绪判据 ──────────────────────────────────────

def mode_for(account: dict | None) -> str:
    """账号的凭据模式：profile 显式值 > 平台能力。"""
    profile = load_profile(account)
    explicit = str(profile.get("credential_mode") or "").strip().lower()
    if explicit in (MODE_CREDENTIALS, MODE_PROFILE):
        return explicit
    provider = str((account or {}).get("provider") or "")
    if effective_caps(provider).login_mode == LOGIN_STATE_ONLY:
        return MODE_PROFILE
    return MODE_CREDENTIALS


def has_credentials(account: dict | None) -> bool:
    """旧判据：auth_token 或 cookie 非空。"""
    if not account:
        return False
    return bool(
        str(account.get("auth_token") or "").strip()
        or str(account.get("cookie") or "").strip()
    )


def profile_ready(account: dict | None) -> bool:
    """profile 模式就绪：目录存在 + profile.login.ok（checked_at 不判过期）。"""
    if not account:
        return False
    login = _login_block(load_profile(account))
    if login.get("ok") is not True:
        return False
    return profile_exists(str(account.get("id") or ""))


def account_ready(account: dict | None) -> bool:
    """账号是否有一份可用登录态；两种模式取并集（薄包装，调用方零改动）。"""
    if not account:
        return False
    if mode_for(account) == MODE_PROFILE:
        return profile_ready(account)
    return has_credentials(account)


def has_any_login_state(account: dict | None) -> bool:
    """取消/删除账号时用：凭证或 profile 目录任一存在即视为「有登录态」。"""
    if not account:
        return False
    return has_credentials(account) or profile_exists(str(account.get("id") or ""))


# ── 身份摘要 ────────────────────────────────────────────

def identity_digest(raw: str, *, src: str = "none") -> dict:
    """原始身份串 → {v, algo, digest, src}；原值不返回、不落库。

    摘要算法固定在 `platform.secrets.digest_identity`（HMAC-SHA256 前 32 位），
    这里只补 `src`，保持单一实现。
    """
    from .platform import secrets as secrets_mod

    digest = secrets_mod.digest_identity(str(raw or ""))
    if not digest:
        return {}
    source = src if src in IDENTITY_SOURCES else "none"
    return {**digest, "src": source}


def identity_conflict(store, account: dict, digest: str) -> dict | None:
    """同平台其它账号是否已用同一摘要（旧会话残留检测，§7.5）。

    命中返回那个账号行；不命中返回 None。
    """
    text = str(digest or "")
    if not store or not text:
        return None
    acc_id = str((account or {}).get("id") or "")
    provider = str((account or {}).get("provider") or "")
    try:
        rows = store.list_accounts(provider) if provider else store.list_accounts()
    except Exception:  # noqa: BLE001
        return None
    for row in rows:
        if str(row.get("id") or "") == acc_id:
            continue
        ident = _identity_block(load_profile(row))
        if str(ident.get("digest") or "") == text:
            return row
    return None


def record_login(
    store,
    account_id: str,
    *,
    ok: bool,
    mode: str = MODE_PROFILE,
    source: str = "none",
    raw: str = "",
    keep_credentials: bool = False,
) -> dict | None:
    """把登录结论写进 profile（merge，不整列覆盖）。

    profile 模式成功时按 §7.6 清空四列历史凭证（auth_token/cookie/
    device_id/settings_token），判据由 `login.ok` 承担，不靠「列为空」隐式表达。
    返回合并后的账号行。
    """
    if store is None or not account_id:
        return None
    now = time.time()
    existing = store.get_account(account_id) or {}
    profile = load_profile(existing)
    login = {
        "mode": mode,
        "ok": bool(ok),
        "checked_at": now,
        "source": source,
    }
    patch: dict = {"login": login}
    if ok and mode == MODE_PROFILE:
        patch["credential_mode"] = MODE_PROFILE
        digest = identity_digest(raw, src=source) if raw else {}
        if digest:
            previous = _identity_block(profile)
            first_seen = previous.get("first_seen") or now
            patch["identity"] = {
                **digest,
                "first_seen": first_seen,
                "last_seen": now,
            }
    row = store.merge_account_profile(account_id, patch)
    if ok and mode == MODE_PROFILE and not keep_credentials:
        try:
            store.update_account(
                account_id, auth_token="", cookie="",
                device_id="", settings_token="",
            )
        except Exception:  # noqa: BLE001
            pass
        row = store.get_account(account_id)
    return row


def clear_login(store, account_id: str, *, source: str = "none") -> dict | None:
    """登录态失效（expired）：只写布尔与时间，不写身份原值。"""
    if store is None or not account_id:
        return None
    return store.merge_account_profile(
        account_id,
        {"login": {"mode": MODE_PROFILE, "ok": False,
                   "checked_at": time.time(), "source": source}},
    )


# ── profile 生命周期 ────────────────────────────────────

def purge_enabled(env: dict | None = None) -> bool:
    """失败删 profile 的开关；`WAPI_LOGIN_PURGE_ON_FAILURE=0` 回滚旧行为一版。"""
    raw = (env if env is not None else os.environ).get(PURGE_ENV, "1")
    return str(raw).strip().lower() not in ("0", "false", "no", "off")


def purge_profile(account_id: str, *, retries: int = 10, delay: float = 0.3) -> bool:
    """删除 `browser_profiles/<acc_id>`；返回目录是否已消失。"""
    path = profile_dir(account_id)
    for _ in range(max(1, retries)):
        if not path.exists():
            return True
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return True
        time.sleep(delay)
    return not path.exists()


def purge_profile_on_failure(account: dict | None, *, env: dict | None = None) -> bool:
    """登录失败/取消/删号时的 profile 处置决定（不会自行删）。

    只有「平台要求保留 profile」且开关为开时才该删；一次性目录平台本就
    在 finally 里整目录丢弃，这里返回 False 表示不需要额外动作。
    """
    if not purge_enabled(env):
        return False
    provider = str((account or {}).get("provider") or "")
    return bool(effective_caps(provider).persist_profile)


def profile_lock_path(account_id: str) -> Path:
    return profiles_root() / f"{account_id}.lock"


def purge_all(account_id: str) -> None:
    """账号删除路径：profile 目录、锁文件、（中继状态由 relay_control 负责）。"""
    purge_profile(account_id)
    try:
        profile_lock_path(account_id).unlink()
    except OSError:
        pass


__all__ = [
    "IDENTITY_SOURCES",
    "MODE_CREDENTIALS",
    "MODE_PROFILE",
    "PURGE_ENV",
    "account_ready",
    "clear_login",
    "has_any_login_state",
    "has_credentials",
    "identity_conflict",
    "identity_digest",
    "load_profile",
    "mode_for",
    "profile_dir",
    "profile_exists",
    "profile_lock_path",
    "profile_ready",
    "profiles_root",
    "purge_all",
    "purge_enabled",
    "purge_profile",
    "purge_profile_on_failure",
    "record_login",
]
