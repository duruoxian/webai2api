"""SQLite 存储层：账号、API Key、用量记录、设置。

单文件数据库（默认 <项目>/data/webai2api.db），线程安全（进程内共享
单连接 + RLock 串行化，见 _conn）。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .platform import secrets as _secrets

CRED_FIELDS = _secrets.CRED_FIELDS


def _enc_cred(value: Any, field: str) -> str:
    """空值原样；非空一律加密（已是 enc: 前缀的幂等返回）。"""
    raw = "" if value is None else str(value)
    return _secrets.encrypt(raw, field=field) if raw else ""


def _dec_account_row(row: dict) -> dict:
    """解密账号行四个凭据列；任何一列失败整行置空并标 keys_lost。

    只改内存副本，不回写库——密钥丢失是环境问题，不能把密文抹掉
    （换回正确密钥后仍要能解开）。
    """
    out = dict(row)
    for field in CRED_FIELDS:
        val = out.get(field) or ""
        if not val:
            continue
        try:
            out[field] = _secrets.decrypt(str(val), field=field)
        except Exception:  # noqa: BLE001
            for f in CRED_FIELDS:
                out[f] = ""
            out["health"] = "keys_lost"
            break
    return out


SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id           TEXT PRIMARY KEY,
    provider     TEXT NOT NULL,
    name         TEXT NOT NULL,
    auth_token   TEXT NOT NULL DEFAULT '',
    device_id    TEXT NOT NULL DEFAULT '',
    settings_token TEXT NOT NULL DEFAULT '',
    cookie       TEXT NOT NULL DEFAULT '',
    base_url     TEXT NOT NULL DEFAULT '',
    enabled      INTEGER NOT NULL DEFAULT 1,
    note         TEXT NOT NULL DEFAULT '',
    profile      TEXT NOT NULL DEFAULT '{}',
    proxy        TEXT NOT NULL DEFAULT '',
    egress       TEXT NOT NULL DEFAULT 'system',
    health       TEXT NOT NULL DEFAULT '',
    checked_at   REAL NOT NULL DEFAULT 0,
    created_at   REAL NOT NULL,
    updated_at   REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS api_keys (
    id           TEXT PRIMARY KEY,
    key          TEXT NOT NULL UNIQUE,
    name         TEXT NOT NULL,
    enabled      INTEGER NOT NULL DEFAULT 1,
    accounts     TEXT NOT NULL DEFAULT '[]',
    models       TEXT NOT NULL DEFAULT '[]',
    note         TEXT NOT NULL DEFAULT '',
    created_at   REAL NOT NULL,
    last_used_at REAL
);

CREATE TABLE IF NOT EXISTS usage_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           REAL NOT NULL,
    request_id   TEXT NOT NULL DEFAULT '',
    api_key_id   TEXT,
    api_key_name TEXT,
    account_id   TEXT,
    account_name TEXT,
    provider     TEXT,
    model        TEXT,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens      INTEGER NOT NULL DEFAULT 0,
    status       TEXT NOT NULL DEFAULT 'ok',
    latency_ms   INTEGER NOT NULL DEFAULT 0,
    first_token_ms INTEGER NOT NULL DEFAULT 0,
    error_code   TEXT NOT NULL DEFAULT '',
    attempts     INTEGER NOT NULL DEFAULT 1,
    retry_reasons TEXT NOT NULL DEFAULT '[]',
    model_effective TEXT NOT NULL DEFAULT '',
    fallback_hops INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage_log(ts);
CREATE INDEX IF NOT EXISTS idx_usage_model ON usage_log(model);
CREATE INDEX IF NOT EXISTS idx_usage_ts_model ON usage_log(ts, model);
CREATE INDEX IF NOT EXISTS idx_usage_ts_account ON usage_log(ts, account_id);
CREATE INDEX IF NOT EXISTS idx_usage_ts_key ON usage_log(ts, api_key_id);
CREATE INDEX IF NOT EXISTS idx_usage_key_ts ON usage_log(api_key_id, ts);
CREATE INDEX IF NOT EXISTS idx_usage_status ON usage_log(status);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS acc_stats (
    account_id TEXT NOT NULL,
    day        TEXT NOT NULL,
    metric     TEXT NOT NULL,
    value      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, day, metric)
);
"""


_NOW_LOCK = threading.Lock()
_NOW_LAST = 0.0


def _now() -> float:
    """当前时间戳（秒）；同进程内严格递增。

    Windows ``time.time()`` 粒度可达 ~15.6ms，同一 tick 内连续写入会得到相等的
    ``updated_at``，让依赖「值是否变化」的池刷新（A7 DeepSeek 三字段比较）漏检。
    这里保证每次调用都比上一次大 1 微秒。
    """
    global _NOW_LAST
    with _NOW_LOCK:
        t = time.time()
        if t <= _NOW_LAST:
            t = _NOW_LAST + 1e-6
        _NOW_LAST = t
        return t


def gen_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _json_list(raw: Any) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except Exception:
        return []
    if not isinstance(value, list):
        return []
    return [str(x) for x in value if str(x).strip()]


class Store:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # 进程内共享单连接：跨线程复用（RLock 串行化），见 _conn
        self._db_lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        with self._conn() as c:
            c.executescript(SCHEMA)
            # 旧库升级：给 api_keys 补上「可用账号 / 可用模型」范围
            cols = {r["name"] for r in c.execute("PRAGMA table_info(api_keys)")}
            if "accounts" not in cols:
                c.execute("ALTER TABLE api_keys ADD COLUMN accounts TEXT NOT NULL DEFAULT '[]'")
            if "models" not in cols:
                c.execute("ALTER TABLE api_keys ADD COLUMN models TEXT NOT NULL DEFAULT '[]'")
            if "note" not in cols:
                c.execute("ALTER TABLE api_keys ADD COLUMN note TEXT NOT NULL DEFAULT ''")
            ucols = {r["name"] for r in c.execute("PRAGMA table_info(usage_log)")}
            for col, ddl in (("request_id", "TEXT NOT NULL DEFAULT ''"),
                             ("latency_ms", "INTEGER NOT NULL DEFAULT 0"),
                             ("first_token_ms", "INTEGER NOT NULL DEFAULT 0"),
                             ("error_code", "TEXT NOT NULL DEFAULT ''"),
                             ("attempts", "INTEGER NOT NULL DEFAULT 1"),
                             ("retry_reasons", "TEXT NOT NULL DEFAULT '[]'"),
                             ("model_effective", "TEXT NOT NULL DEFAULT ''"),
                             ("fallback_hops", "INTEGER NOT NULL DEFAULT 0")):
                if col not in ucols:
                    c.execute(f"ALTER TABLE usage_log ADD COLUMN {col} {ddl}")
            acols = {r["name"] for r in c.execute("PRAGMA table_info(accounts)")}
            if "profile" not in acols:
                c.execute("ALTER TABLE accounts ADD COLUMN profile TEXT NOT NULL DEFAULT '{}'")
            if "proxy" not in acols:
                c.execute("ALTER TABLE accounts ADD COLUMN proxy TEXT NOT NULL DEFAULT ''")
            if "egress" not in acols:
                c.execute(
                    "ALTER TABLE accounts ADD COLUMN egress TEXT NOT NULL DEFAULT 'system'")
            if "health" not in acols:
                c.execute("ALTER TABLE accounts ADD COLUMN health TEXT NOT NULL DEFAULT ''")
            if "checked_at" not in acols:
                c.execute("ALTER TABLE accounts ADD COLUMN checked_at REAL NOT NULL DEFAULT 0")
            if "base_url" not in acols:
                # 自定义 OpenAI 兼容站点的接口根地址（网页版适配器不用）
                c.execute("ALTER TABLE accounts ADD COLUMN base_url TEXT NOT NULL DEFAULT ''")
            # WAL：读写并发更稳，长期跑不容易被锁住
            try:
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("PRAGMA synchronous=NORMAL")
            except Exception:
                pass

    def prune_usage(self, retain_days: int = 0) -> int:
        """删除超过保留期的用量记录，返回删除条数。

        retain_days <= 0 表示不清理。
        """
        if not retain_days or retain_days <= 0:
            return 0
        cutoff = _now() - retain_days * 86400
        import datetime as _dt
        day_cut = (_dt.datetime.now() - _dt.timedelta(days=max(1, retain_days))).strftime("%Y-%m-%d")
        with self._conn() as c:
            cur = c.execute("DELETE FROM usage_log WHERE ts < ?", (cutoff,))
            c.execute("DELETE FROM acc_stats WHERE day < ?", (day_cut,))
            return cur.rowcount or 0

    def usage_db_size(self) -> dict:
        """数据库与用量表占用情况（面板展示 / 排障用）。"""
        try:
            size = self.db_path.stat().st_size
        except Exception:
            size = 0
        with self._conn() as c:
            row = c.execute("SELECT COUNT(*) n, MIN(ts) oldest, MAX(ts) newest "
                            "FROM usage_log").fetchone()
        return {
            "bytes": size,
            "rows": int(row["n"] or 0) if row else 0,
            "oldest": float(row["oldest"] or 0) if row else 0,
            "newest": float(row["newest"] or 0) if row else 0,
        }

    def vacuum(self) -> None:
        """整理数据库文件（清理后调用可回收空间）。"""
        with self._conn() as c:
            c.execute("VACUUM")

    def checkpoint(self) -> None:
        """把 WAL 落盘，避免异常退出时数据只存在于 -wal 里。"""
        with self._conn() as c:
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def backup_to(self, dest: Path) -> None:
        """用 SQLite 在线备份 API 导出一致性快照（含 WAL 内容）。"""
        from .platform.paths import chmod_private_file, ensure_private_dir

        try:
            ensure_private_dir(dest.parent)
        except Exception:  # noqa: BLE001
            dest.parent.mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(self.db_path, timeout=15)
        try:
            dst = sqlite3.connect(dest)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        try:
            chmod_private_file(dest)
        except Exception:  # noqa: BLE001
            pass

    def auto_backup(self, keep: int = 7) -> Path | None:
        """每天自动备份一次，保留最近 keep 份。"""
        import datetime as _dt
        bdir = self.db_path.parent / "backups"
        try:
            from .platform.paths import ensure_private_dir

            ensure_private_dir(bdir)
        except Exception:  # noqa: BLE001
            bdir.mkdir(parents=True, exist_ok=True)
        stamp = _dt.datetime.now().strftime("%Y%m%d")
        dest = bdir / f"webai2api-{stamp}.db"
        if not dest.exists():
            self.backup_to(dest)
        files = sorted(bdir.glob("webai2api-*.db"))
        for old in files[:-max(1, int(keep))]:
            try:
                old.unlink()
            except Exception:
                pass
        return dest if dest.exists() else None

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        """共享单连接 + RLock 串行化。

        此前每操作新建/关闭连接：高频 log_usage 开销大，且 WAL/
        synchronous 等 PRAGMA 只在当时的连接上生效、随连接关闭丢失
        （每次操作回退 synchronous=FULL）。共享连接让 PRAGMA 常驻生效，
        也免去反复 open/close。RLock 允许同线程嵌套 _conn()。
        异常路径必须显式 rollback：连接不再关闭，残留事务会污染下一个
        操作（此前靠 close 隐式回滚）。
        """
        self._db_lock.acquire()
        try:
            if self._db is None:
                conn = sqlite3.connect(
                    self.db_path, timeout=15, check_same_thread=False
                )
                conn.row_factory = sqlite3.Row
                try:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.execute("PRAGMA synchronous=NORMAL")
                except Exception:  # noqa: BLE001
                    pass
                self._db = conn
            yield self._db
            self._db.commit()
        except BaseException:
            try:
                if self._db is not None:
                    self._db.rollback()
            except Exception:  # noqa: BLE001
                pass
            raise
        finally:
            self._db_lock.release()

    def close(self) -> None:
        """关闭共享连接（run.py 退出前的 checkpoint 之后调用）。"""
        with self._db_lock:
            if self._db is not None:
                try:
                    self._db.close()
                finally:
                    self._db = None

    # ── 账号 ──────────────────────────────────────────
    def list_accounts(self, provider: str | None = None) -> list[dict]:
        with self._conn() as c:
            if provider:
                rows = c.execute(
                    "SELECT * FROM accounts WHERE provider=? ORDER BY created_at", (provider,)
                ).fetchall()
            else:
                rows = c.execute("SELECT * FROM accounts ORDER BY provider, created_at").fetchall()
        return [_dec_account_row(dict(r)) for r in rows]

    def get_account_metadata(self, account_id: str) -> dict | None:
        """管理平面的账号元数据：不读取/解密凭据，密钥丢失也能恢复或删号。"""
        with self._conn() as c:
            row = c.execute(
                "SELECT id, provider, name, base_url, enabled, note, profile, proxy, "
                "egress, health, checked_at, created_at, updated_at "
                "FROM accounts WHERE id=?", (account_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_account(self, account_id: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
        if not row:
            return None
        out = dict(row)
        for field in CRED_FIELDS:
            val = out.get(field) or ""
            if val:
                out[field] = _secrets.decrypt(str(val), field=field)
        return out

    def add_account(self, provider: str, name: str, credentials: dict, note: str = "") -> dict:
        aid = gen_id("acc")
        t = _now()
        # 录制式接入（Task 1）：credentials 增收可选 profile 键。
        # dict → json.dumps 写入 profile 列（RecordingProfile）；字符串原样存（向后
        # 兼容）；不传 → '{}'（与既有 schema 默认值逐点一致）。
        prof = credentials.get("profile")
        if isinstance(prof, dict):
            prof = json.dumps(prof, ensure_ascii=False)
        elif prof is None:
            prof = "{}"
        with self._conn() as c:
            c.execute(
                """INSERT INTO accounts
                   (id, provider, name, auth_token, device_id, settings_token, cookie,
                    base_url, enabled, note, proxy, egress, profile, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,1,?,?,?,?,?,?)""",
                (aid, provider, name,
                 _enc_cred(credentials.get("auth_token", ""), "auth_token"),
                 _enc_cred(credentials.get("device_id", ""), "device_id"),
                 _enc_cred(credentials.get("settings_token", ""), "settings_token"),
                 _enc_cred(credentials.get("cookie", ""), "cookie"),
                 credentials.get("base_url", ""),
                 note, credentials.get("proxy", ""),
                 credentials.get("egress", "system"), prof, t, t),
            )
        return self.get_account(aid)  # type: ignore[return-value]

    def list_providers(self) -> list[str]:
        """库里出现过的 provider（自定义站点靠它动态建池）。"""
        with self._conn() as c:
            rows = c.execute(
                "SELECT DISTINCT provider FROM accounts ORDER BY provider"
            ).fetchall()
        return [str(r[0]) for r in rows if str(r[0]).strip()]

    def update_account(self, account_id: str, *, recover_credentials: bool = False,
                       **fields: Any) -> None:
        """更新账号；仅显式管理恢复可丢弃不可解密的旧凭据。

        恢复检查、清旧四列与替换值在同一事务里；普通元数据编辑绝不抹密文。
        数据平面的 get_account/list_accounts 也不会启用这条破坏性恢复路径。
        """
        allowed = {"name", "auth_token", "device_id", "settings_token", "cookie",
                   "base_url", "enabled", "note", "profile", "proxy", "egress",
                   "health", "checked_at"}
        fields = {k: v for k, v in fields.items() if k in allowed}
        with self._conn() as c:
            if recover_credentials:
                # SELECT 本身不会开启 sqlite 事务；先占写事务，避免助手在
                # 检查旧列与 UPDATE 间写入新凭据，却被恢复分支误清掉。
                if not c.in_transaction:
                    c.execute("BEGIN IMMEDIATE")
                row = c.execute(
                    "SELECT auth_token, device_id, settings_token, cookie "
                    "FROM accounts WHERE id=?", (account_id,),
                ).fetchone()
                if row and _dec_account_row(dict(row)).get("health") == "keys_lost":
                    for field in CRED_FIELDS:
                        fields.setdefault(field, "")
                    fields.setdefault("health", "")
                    fields.setdefault("checked_at", 0.0)
            if not fields:
                return
            sets, vals = [], []
            for k, v in fields.items():
                sets.append(f"{k}=?")
                vals.append(_enc_cred(v, k) if k in CRED_FIELDS else v)
            sets.append("updated_at=?")
            vals.extend((_now(), account_id))
            c.execute(f"UPDATE accounts SET {', '.join(sets)} WHERE id=?", vals)

    def delete_account(self, account_id: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM accounts WHERE id=?", (account_id,))

    def set_account_health(self, account_id: str, health: str,
                           profile: dict | None = None,
                           auth_token: str | None = None,
                           settings_token: str | None = None) -> None:
        sets = ["health=?", "checked_at=?"]
        vals: list[Any] = [health, _now()]
        if profile is not None:
            sets.append("profile=?")
            vals.append(json.dumps(profile, ensure_ascii=False))
        if auth_token:
            sets.append("auth_token=?")
            vals.append(_enc_cred(auth_token, "auth_token"))
        if settings_token:
            sets.append("settings_token=?")
            vals.append(_enc_cred(settings_token, "settings_token"))
        vals.append(account_id)
        with self._conn() as c:
            c.execute(f"UPDATE accounts SET {', '.join(sets)} WHERE id=?", vals)

    def merge_account_profile(self, account_id: str, patch: dict,
                              *, delete_keys: tuple[str, ...] = ()) -> dict | None:
        """事务内读-改-写 profile（§5.10.2）；禁止整列覆盖抹掉 ua/device_id。

        patch 为浅合并（调用方按需嵌套合并）；delete_keys 在合并后删除。
        返回合并后的完整账号行（已解密）。
        """
        with self._conn() as c:
            row = c.execute(
                "SELECT profile FROM accounts WHERE id=?", (account_id,)
            ).fetchone()
            if not row:
                return None
            try:
                prof = json.loads(row["profile"] or "{}")
            except Exception:  # noqa: BLE001
                prof = {}
            if not isinstance(prof, dict):
                prof = {}
            for key, value in (patch or {}).items():
                if isinstance(value, dict) and isinstance(prof.get(key), dict):
                    merged = dict(prof[key])
                    merged.update(value)
                    prof[key] = merged
                else:
                    prof[key] = value
            for key in delete_keys:
                prof.pop(key, None)
            c.execute(
                "UPDATE accounts SET profile=?, updated_at=? WHERE id=?",
                (json.dumps(prof, ensure_ascii=False), _now(), account_id),
            )
        return self.get_account(account_id)

    def encrypt_credentials(self) -> int:
        """把存量明文凭据列原地加密（幂等）；返回改动的列数。

        失败行（已损坏的 enc: 值）跳过并记 warning，不阻断启动——真正的
        拦截在解密路径（四列空 → account_ready false → pick 跳过）。
        """
        changed = 0
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, auth_token, device_id, settings_token, cookie FROM accounts"
            ).fetchall()
            for row in rows:
                sets: list[str] = []
                vals: list[Any] = []
                for field in CRED_FIELDS:
                    val = str(row[field] or "")
                    if not val or _secrets.is_encrypted(val):
                        continue
                    try:
                        sets.append(f"{field}=?")
                        vals.append(_secrets.encrypt(val, field=field))
                    except Exception:  # noqa: BLE001
                        continue
                if sets:
                    vals.append(row["id"])
                    c.execute(
                        f"UPDATE accounts SET {', '.join(sets)} WHERE id=?", vals
                    )
                    changed += len(sets)
        return changed

    # ── API Key ───────────────────────────────────────
    def list_keys(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM api_keys ORDER BY created_at DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["accounts"] = _json_list(d.get("accounts"))
            d["models"] = _json_list(d.get("models"))
            out.append(d)
        return out

    def add_key(self, name: str, key: str | None = None,
                accounts: list[str] | None = None,
                models: list[str] | None = None) -> dict:
        kid = gen_id("key")
        key = key or ("sk-" + uuid.uuid4().hex + uuid.uuid4().hex[:8])
        with self._conn() as c:
            c.execute(
                "INSERT INTO api_keys (id, key, name, enabled, accounts, models, created_at) "
                "VALUES (?,?,?,1,?,?,?)",
                (kid, key, name, json.dumps(accounts or [], ensure_ascii=False),
                 json.dumps(models or [], ensure_ascii=False), _now()),
            )
        return {"id": kid, "key": key, "name": name, "enabled": 1,
                "accounts": accounts or [], "models": models or []}

    def ensure_internal_key(self, value: str, name: str = "magpie-plugin") -> dict:
        """Magpie 插件用的内部 key：存在即复用，不存在则创建（全作用域）。"""
        value = str(value or "").strip()
        if not value:
            raise ValueError("internal key 不能为空")
        row = self.find_key(value)
        if row:
            return row
        return self.add_key(name, key=value)

    def find_key(self, key: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM api_keys WHERE key=?", (key,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["accounts"] = _json_list(d.get("accounts"))
        d["models"] = _json_list(d.get("models"))
        return d

    def find_key_by_id(self, key_id: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM api_keys WHERE id=?", (key_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["accounts"] = _json_list(d.get("accounts"))
        d["models"] = _json_list(d.get("models"))
        return d

    def update_key(self, key_id: str, *, name: str | None = None,
                   accounts: list[str] | None = None,
                   models: list[str] | None = None,
                   note: str | None = None) -> None:
        sets, vals = [], []
        if name is not None:
            sets.append("name=?")
            vals.append(name)
        if accounts is not None:
            sets.append("accounts=?")
            vals.append(json.dumps(accounts, ensure_ascii=False))
        if models is not None:
            sets.append("models=?")
            vals.append(json.dumps(models, ensure_ascii=False))
        if note is not None:
            sets.append("note=?")
            vals.append(note)
        if not sets:
            return
        vals.append(key_id)
        with self._conn() as c:
            c.execute(f"UPDATE api_keys SET {', '.join(sets)} WHERE id=?", vals)

    def touch_key(self, key_id: str) -> None:
        with self._conn() as c:
            c.execute("UPDATE api_keys SET last_used_at=? WHERE id=?", (_now(), key_id))

    def set_key_enabled(self, key_id: str, enabled: bool) -> None:
        with self._conn() as c:
            c.execute("UPDATE api_keys SET enabled=? WHERE id=?", (1 if enabled else 0, key_id))

    def delete_key(self, key_id: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM api_keys WHERE id=?", (key_id,))

    # ── 用量 ──────────────────────────────────────────
    def log_usage(self, **kw: Any) -> None:
        with self._conn() as c:
            c.execute(
                """INSERT INTO usage_log
                   (ts, request_id, api_key_id, api_key_name, account_id, account_name, provider,
                    model, prompt_tokens, completion_tokens, total_tokens, status,
                    latency_ms, first_token_ms, error_code,
                    attempts, retry_reasons, model_effective, fallback_hops)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (_now(),
                 str(kw.get("request_id") or ""),
                 kw.get("api_key_id"), kw.get("api_key_name"),
                 kw.get("account_id"), kw.get("account_name"), kw.get("provider"),
                 kw.get("model"),
                 int(kw.get("prompt_tokens", 0)),
                 int(kw.get("completion_tokens", 0)),
                 int(kw.get("total_tokens", 0)),
                 kw.get("status", "ok"),
                 int(kw.get("latency_ms", 0) or 0),
                 int(kw.get("first_token_ms", 0) or 0),
                 str(kw.get("error_code", "") or ""),
                 int(kw.get("attempts", 1)),
                 json.dumps(kw.get("retry_reasons") or [], ensure_ascii=False)
                 if not isinstance(kw.get("retry_reasons"), str)
                 else kw["retry_reasons"],
                 str(kw.get("model_effective") or kw.get("model") or ""),
                 int(kw.get("fallback_hops", 0) or 0)),
            )

    def recent_account_errors(self, days: int = 7) -> dict:
        """每个账号最近一次失败（账号页「最近失败」摘要用）。

        返回 {account_id: {code, ts, status}}；窗口默认 7 天（走 ts 索引）。
        SQLite bare-column 语义：MAX(ts) 聚合下非聚合列取自 max 所在行。
        """
        import datetime as _dt
        since = (_dt.datetime.now() - _dt.timedelta(days=days)).timestamp()
        with self._conn() as c:
            rows = c.execute(
                "SELECT account_id, "
                "CASE WHEN error_code<>'' THEN error_code ELSE status END code, "
                "status, MAX(ts) ts "
                "FROM usage_log WHERE status<>'ok' AND ts>=? AND account_id IS NOT NULL "
                "GROUP BY account_id",
                (since,),
            ).fetchall()
        return {
            r["account_id"]: {
                "code": r["code"], "status": r["status"], "ts": r["ts"]
            }
            for r in rows
        }

    def today_summary(self) -> dict:
        """今日 vs 昨日对比。"""
        import datetime as _dt
        now = _dt.datetime.now()
        today0 = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        yday0 = today0 - 86400
        with self._conn() as c:
            def _agg(since, until=None):
                sql = "SELECT COUNT(*) n, COALESCE(SUM(total_tokens),0) t, " \
                      "COALESCE(SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END),0) ok, " \
                      "COALESCE(AVG(latency_ms),0) avg_ms, " \
                      "COALESCE(AVG(NULLIF(first_token_ms,0)),0) avg_ttft " \
                      "FROM usage_log WHERE ts>=?"
                args = [since]
                if until is not None:
                    sql += " AND ts<?"
                    args.append(until)
                return dict(c.execute(sql, args).fetchone())
            today = _agg(today0)
            yday = _agg(yday0, today0)
        return {"today": today, "yesterday": yday}

    def usage_summary(self, since_ts: float | None = None,
                      until_ts: float | None = None) -> dict:
        """总览：总计 + 按模型 + 按账号 + 按 Key + 近 24h + 每日。

        since_ts / until_ts 不为空时，只统计该时间区间内的数据。
        """
        conds, args = [], []
        if since_ts is not None:
            conds.append("ts>=?")
            args.append(since_ts)
        if until_ts is not None:
            conds.append("ts<=?")
            args.append(until_ts)
        where = (" WHERE " + " AND ".join(conds)) if conds else ""
        args = tuple(args)
        with self._conn() as c:
            total = c.execute(
                "SELECT COUNT(*) n, "
                "COALESCE(SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END),0) ok, "
                "COALESCE(SUM(prompt_tokens),0) p, "
                "COALESCE(SUM(completion_tokens),0) c, COALESCE(SUM(total_tokens),0) t "
                "FROM usage_log" + where, args
            ).fetchone()
            by_model = c.execute(
                "SELECT model, COUNT(*) n, COALESCE(SUM(prompt_tokens),0) p, "
                "COALESCE(SUM(completion_tokens),0) c, COALESCE(SUM(total_tokens),0) t, "
                "COALESCE(SUM(CASE WHEN status<>'ok' THEN 1 ELSE 0 END),0) err "
                "FROM usage_log" + where + " GROUP BY model ORDER BY t DESC", args
            ).fetchall()
            by_account = c.execute(
                "SELECT account_id, account_name, provider, COUNT(*) n, "
                "COALESCE(SUM(total_tokens),0) t, "
                "COALESCE(SUM(CASE WHEN status<>'ok' THEN 1 ELSE 0 END),0) err "
                "FROM usage_log" + where + " GROUP BY account_id ORDER BY t DESC", args
            ).fetchall()
            by_key = c.execute(
                "SELECT api_key_id, api_key_name, COUNT(*) n, "
                "COALESCE(SUM(prompt_tokens),0) p, "
                "COALESCE(SUM(completion_tokens),0) c, "
                "COALESCE(SUM(total_tokens),0) t, "
                "COALESCE(SUM(CASE WHEN status<>'ok' THEN 1 ELSE 0 END),0) err "
                "FROM usage_log" + where + " GROUP BY api_key_id ORDER BY t DESC", args
            ).fetchall()
            since24 = _now() - 86400
            last24 = c.execute(
                "SELECT COUNT(*) n, COALESCE(SUM(total_tokens),0) t FROM usage_log WHERE ts>=?",
                (since24,),
            ).fetchone()
            daily = c.execute(
                "SELECT strftime('%Y-%m-%d', ts, 'unixepoch', 'localtime') d, "
                "COUNT(*) n, COALESCE(SUM(total_tokens),0) t "
                "FROM usage_log WHERE ts>=? GROUP BY d ORDER BY d",
                (_now() - 86400 * 182,),
            ).fetchall()
            daily_by_key = c.execute(
                "SELECT strftime('%Y-%m-%d', ts, 'unixepoch', 'localtime') d, "
                "api_key_id, api_key_name, COUNT(*) n, "
                "COALESCE(SUM(total_tokens),0) t "
                "FROM usage_log WHERE ts>=? GROUP BY d, api_key_id ORDER BY d",
                (_now() - 86400 * 182,),
            ).fetchall()
            errors = c.execute(
                "SELECT CASE WHEN error_code<>'' THEN error_code ELSE status END code, "
                "COUNT(*) n FROM usage_log" + where +
                " AND status<>'ok' GROUP BY code ORDER BY n DESC LIMIT 10"
                if where else
                "SELECT CASE WHEN error_code<>'' THEN error_code ELSE status END code, "
                "COUNT(*) n FROM usage_log WHERE status<>'ok' GROUP BY code ORDER BY n DESC LIMIT 10",
                args if where else (),
            ).fetchall()
            lat = c.execute(
                "SELECT COALESCE(AVG(latency_ms),0) avg_ms, "
                "COALESCE(AVG(NULLIF(first_token_ms,0)),0) avg_ttft "
                "FROM usage_log" + where, args
            ).fetchone()
        return {
            "total": dict(total),
            "by_model": [dict(r) for r in by_model],
            "by_account": [dict(r) for r in by_account],
            "by_key": [dict(r) for r in by_key],
            "last24h": dict(last24),
            "daily": [dict(r) for r in daily],
            "daily_by_key": [dict(r) for r in daily_by_key],
            "errors": [dict(r) for r in errors],
            "latency": dict(lat) if lat else {"avg_ms": 0, "avg_ttft": 0},
        }

    def recent_usage(self, limit: int = 100, offset: int = 0,
                     model: str = "", status: str = "",
                     key_id: str = "", account_id: str = "",
                     request_id: str = "") -> list[dict]:
        """最近请求，支持分页与简单筛选（含按 request_id 反查）。"""
        conds, args = [], []
        if model:
            conds.append("model = ?")
            args.append(model)
        if status:
            if status == "error":  # “只看失败”：包含 error:* 与 cancelled 等一切非 ok
                conds.append("status != 'ok'")
            else:
                conds.append("status = ?")
                args.append(status)
        if key_id:
            conds.append("api_key_id = ?")
            args.append(key_id)
        if account_id:
            conds.append("account_id = ?")
            args.append(account_id)
        if request_id:
            conds.append("request_id = ?")
            args.append(request_id)
        where = (" WHERE " + " AND ".join(conds)) if conds else ""
        args.extend([max(1, int(limit)), max(0, int(offset))])
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM usage_log" + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
                tuple(args),
            ).fetchall()
        return [dict(r) for r in rows]

    def count_usage(self, model: str = "", status: str = "",
                    key_id: str = "", account_id: str = "") -> int:
        conds, args = [], []
        if model:
            conds.append("model = ?")
            args.append(model)
        if status:
            # 与 recent_usage 同语义："error" = 只看失败（一切非 ok，含
            # error:* 与 cancelled）——/state 的 recent_total 传同一 status，
            # 筛选后分页总数才与列表一致（2026-11-01 审计）
            if status == "error":
                conds.append("status != 'ok'")
            else:
                conds.append("status = ?")
                args.append(status)
        if key_id:
            conds.append("api_key_id = ?")
            args.append(key_id)
        if account_id:
            conds.append("account_id = ?")
            args.append(account_id)
        where = (" WHERE " + " AND ".join(conds)) if conds else ""
        with self._conn() as c:
            row = c.execute("SELECT COUNT(*) n FROM usage_log" + where, tuple(args)).fetchone()
        return int(row["n"]) if row else 0

    # ── 账号级日累计指标（风险指标/日配额持久化，按自然日归零）─────────
    def bump_stat(self, account_id: str, day: str, metric: str, delta: int = 1) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO acc_stats(account_id, day, metric, value) VALUES(?,?,?,?) "
                "ON CONFLICT(account_id, day, metric) DO UPDATE SET value = value + excluded.value",
                (account_id, day, metric, int(delta)),
            )

    def get_stat(self, account_id: str, day: str, metric: str) -> int:
        with self._conn() as c:
            row = c.execute(
                "SELECT value FROM acc_stats WHERE account_id=? AND day=? AND metric=?",
                (account_id, day, metric),
            ).fetchone()
        return int(row[0]) if row else 0

    def key_usage_map(self) -> dict[str, dict]:
        """每个 Key 今日/本月 Token 用量（额度看板用）。"""
        import datetime as _dt
        now = _dt.datetime.now()
        today0 = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        month0 = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self._conn() as c:
            rows = c.execute(
                "SELECT api_key_id, "
                "SUM(CASE WHEN ts>=? THEN total_tokens ELSE 0 END) today, "
                "SUM(CASE WHEN ts>=? THEN total_tokens ELSE 0 END) month "
                "FROM usage_log WHERE api_key_id IS NOT NULL GROUP BY api_key_id",
                (today0, month0),
            ).fetchall()
        return {r["api_key_id"]: {"today": int(r["today"] or 0),
                                  "month": int(r["month"] or 0)} for r in rows}

    def export_usage(self, since_ts: float | None = None,
                     until_ts: float | None = None, status: str = "",
                     key_id: str = "", account_id: str = "",
                     request_id: str = "") -> list[dict]:
        conds, args = [], []
        if since_ts is not None:
            conds.append("ts>=?")
            args.append(since_ts)
        if until_ts is not None:
            conds.append("ts<=?")
            args.append(until_ts)
        # 与 recent_usage 同语义：导出跟随界面筛选（2026-11-01 审计 UI-15）
        if status:
            if status == "error":
                conds.append("status != 'ok'")
            else:
                conds.append("status = ?")
                args.append(status)
        if key_id:
            conds.append("api_key_id = ?")
            args.append(key_id)
        if account_id:
            conds.append("account_id = ?")
            args.append(account_id)
        if request_id:
            conds.append("request_id = ?")
            args.append(request_id)
        where = (" WHERE " + " AND ".join(conds)) if conds else ""
        with self._conn() as c:
            rows = c.execute(
                "SELECT ts, request_id, api_key_id, api_key_name, account_id, account_name, "
                "provider, model, "
                "prompt_tokens, completion_tokens, total_tokens, status, "
                "latency_ms, first_token_ms, error_code, "
                "attempts, retry_reasons, model_effective, fallback_hops "
                "FROM usage_log" + where + " ORDER BY id DESC LIMIT 100000",
                tuple(args),
            ).fetchall()
        return [dict(r) for r in rows]

    def key_daily_by_account(self, key_id: str, day_start: float | None = None) -> list[dict]:
        """某 Key 当日（或自 day_start 起）每个账号的 Token 消耗。"""
        conds, args = ["api_key_id=?"], [key_id]
        if day_start is not None:
            conds.append("ts>=?")
            args.append(day_start)
        where = " WHERE " + " AND ".join(conds)
        with self._conn() as c:
            rows = c.execute(
                "SELECT account_id, account_name, COUNT(*) n, "
                "COALESCE(SUM(total_tokens),0) t "
                "FROM usage_log" + where + " GROUP BY account_id ORDER BY t DESC",
                tuple(args),
            ).fetchall()
        return [dict(r) for r in rows]

    def key_detail(self, key_id: str, since_ts: float | None = None) -> dict:
        conds, args = ["api_key_id=?"], [key_id]
        if since_ts is not None:
            conds.append("ts>=?")
            args.append(since_ts)
        where = " WHERE " + " AND ".join(conds)
        with self._conn() as c:
            daily = c.execute(
                "SELECT strftime('%Y-%m-%d', ts, 'unixepoch', 'localtime') d, "
                "COUNT(*) n, COALESCE(SUM(total_tokens),0) t "
                "FROM usage_log" + where + " GROUP BY d ORDER BY d", tuple(args)
            ).fetchall()
            by_model = c.execute(
                "SELECT model, COUNT(*) n, COALESCE(SUM(total_tokens),0) t "
                "FROM usage_log" + where + " GROUP BY model ORDER BY t DESC", tuple(args)
            ).fetchall()
            totals = c.execute(
                "SELECT COUNT(*) n, COALESCE(SUM(total_tokens),0) t, "
                "COALESCE(SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END),0) ok "
                "FROM usage_log" + where, tuple(args)
            ).fetchone()
        return {"daily": [dict(r) for r in daily],
                "by_model": [dict(r) for r in by_model],
                "total": dict(totals)}

    def list_used_models(self, limit: int = 100) -> list[dict]:
        """用量里实际出现过的模型（按最近使用倒序）。"""
        with self._conn() as c:
            rows = c.execute(
                "SELECT model, MAX(ts) last_ts, COUNT(*) n FROM usage_log "
                "WHERE model IS NOT NULL AND model <> '' "
                "GROUP BY model ORDER BY last_ts DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        return [dict(r) for r in rows]

    # ── 设置 ──────────────────────────────────────────
    def get_setting(self, key: str, default: str = "") -> str:
        with self._conn() as c:
            row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def get_many(self, defaults: dict) -> dict:
        """一次连接批量读设置（state 接口有 ~35 个键，逐个查要 35 次
        线程池往返；合一后单次往返）。defaults: key -> 默认值。"""
        out = dict(defaults)
        if not defaults:
            return out
        keys = list(defaults)
        ph = ",".join("?" * len(keys))
        with self._conn() as c:
            for row in c.execute(f"SELECT key, value FROM settings WHERE key IN ({ph})", keys):
                out[row["key"]] = row["value"]
        return out

    def set_setting(self, key: str, value: str) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO settings (key, value) VALUES (?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
