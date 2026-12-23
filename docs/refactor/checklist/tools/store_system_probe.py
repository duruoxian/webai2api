"""存储与系统集成面的离线探针（清单 §3/§4 用）。

用法：
    .venv-p0/Scripts/python.exe -I docs/refactor/checklist/tools/store_system_probe.py .

约束：
- 所有 SQLite 文件建在临时目录，绝不碰 data/ 与既有库；
- system_api 用进程内 FastAPI TestClient（不起 8800/8801 常驻服务）；
- 不调用 /system/shutdown（它会 os._exit(0) 杀进程）、不调用 autostart.enable()
  （会写 HKCU\\Run）——这两条只做静态核对，见清单 §4。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
sys.path.insert(0, str(ROOT))

from webai2api import autostart  # noqa: E402
from webai2api import health  # noqa: E402
from webai2api.store import SCHEMA, Store  # noqa: E402

R: list[tuple[str, bool, str]] = []


def case(cid):
    def deco(fn):
        try:
            R.append((cid, True, str(fn() or "")))
        except AssertionError as exc:
            R.append((cid, False, str(exc) or "assert 失败"))
        except Exception as exc:  # noqa: BLE001
            R.append((cid, False, f"{type(exc).__name__}: {exc}"))
        return fn
    return deco


TMP = Path(tempfile.mkdtemp(prefix="checklist-probe-"))
LOG = logging.getLogger("probe")
LOG.addHandler(logging.NullHandler())


@case("S01")  # 表/索引齐全
def _():
    st = Store(TMP / "s01.db")
    with st._conn() as c:
        tables = {r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        idx = [r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_%'")]
    assert {"accounts", "api_keys", "usage_log", "settings", "acc_stats"} <= tables, tables
    assert len(idx) == 7, idx
    st.close()
    return f"5 表 + usage_log 7 个显式索引"


@case("S02")  # 共享连接上的 PRAGMA 常驻
def _():
    st = Store(TMP / "s02.db")
    with st._conn() as c:
        jm = c.execute("PRAGMA journal_mode").fetchone()[0]
        sync = c.execute("PRAGMA synchronous").fetchone()[0]
        same = c.execute("PRAGMA database_list").fetchone()
    assert jm.lower() == "wal", jm
    assert int(sync) == 1, sync  # NORMAL
    st.close()
    return f"journal_mode={jm} synchronous={sync}"


@case("S03")  # 旧库升级：缺列自动 ALTER
def _():
    p = TMP / "old.db"
    old = sqlite3.connect(p)
    old.executescript("""
        CREATE TABLE accounts (id TEXT PRIMARY KEY, provider TEXT NOT NULL,
          name TEXT NOT NULL, auth_token TEXT NOT NULL DEFAULT '',
          device_id TEXT NOT NULL DEFAULT '', settings_token TEXT NOT NULL DEFAULT '',
          cookie TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1,
          note TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL);
        CREATE TABLE api_keys (id TEXT PRIMARY KEY, key TEXT NOT NULL UNIQUE,
          name TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL);
        CREATE TABLE usage_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,
          api_key_id TEXT, api_key_name TEXT, account_id TEXT, account_name TEXT,
          provider TEXT, model TEXT, prompt_tokens INTEGER NOT NULL DEFAULT 0,
          completion_tokens INTEGER NOT NULL DEFAULT 0,
          total_tokens INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'ok');
        INSERT INTO api_keys(id,key,name,enabled,created_at) VALUES('k1','sk-x','旧',1,1.0);
    """)
    old.commit()
    old.close()
    st = Store(p)
    with st._conn() as c:
        acols = {r["name"] for r in c.execute("PRAGMA table_info(accounts)")}
        kcols = {r["name"] for r in c.execute("PRAGMA table_info(api_keys)")}
        ucols = {r["name"] for r in c.execute("PRAGMA table_info(usage_log)")}
    assert {"profile", "proxy", "egress", "health", "checked_at", "base_url"} <= acols, acols
    assert {"accounts", "models", "note"} <= kcols, kcols
    assert {"latency_ms", "first_token_ms", "error_code"} <= ucols, ucols
    row = st.find_key("sk-x")
    assert row and row["accounts"] == [] and row["models"] == [], row
    st.close()
    return "12 个旧列补齐（accounts 6 / api_keys 3 / usage_log 3）；旧 Key 可读"


@case("S04")  # 用量清理：usage_log 按 ts、acc_stats 按天数，retain<=0 不删
def _():
    st = Store(TMP / "s04.db")
    now = time.time()
    st.log_usage(ts=now - 40 * 86400) if False else None  # log_usage 自取 ts
    with st._conn() as c:
        c.execute("INSERT INTO usage_log(ts,status,total_tokens) VALUES(?,?,?)",
                  (now - 40 * 86400, "ok", 1))
        c.execute("INSERT INTO usage_log(ts,status,total_tokens) VALUES(?,?,?)",
                  (now - 3600, "ok", 1))
        c.execute("INSERT INTO acc_stats VALUES('acc','2000-01-01','requests',5)")
        c.execute("INSERT INTO acc_stats VALUES('acc','2099-01-01','requests',5)")
    assert st.prune_usage(0) == 0
    removed = st.prune_usage(30)
    assert removed == 1, removed
    with st._conn() as c:
        left = c.execute("SELECT COUNT(*) n FROM usage_log").fetchone()["n"]
        days = [r[0] for r in c.execute("SELECT day FROM acc_stats")]
    assert left == 1, left
    assert days == ["2099-01-01"], days
    st.close()
    return "删 1 条过期用量 + 1 个过期日；retain=0 空转"


@case("S05")  # 备份：在线快照可读；auto_backup 保留 keep 份
def _():
    st = Store(TMP / "s05.db")
    st.add_account("deepseek", "a1", {"auth_token": "t"})
    dest = TMP / "snap.db"
    st.backup_to(dest)
    chk = sqlite3.connect(dest)
    n = chk.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
    chk.close()
    assert n == 1, n
    bdir = TMP / "backups"
    bdir.mkdir(exist_ok=True)
    for name in ("webai2api-20260101.db", "webai2api-20260102.db",
                 "webai2api-20260103.db", "webai2api-20260104.db"):
        (bdir / name).write_bytes(b"x")
    got = st.auto_backup(keep=2)
    files = sorted((bdir).glob("webai2api-*.db"))
    assert got is not None and got.name == time.strftime("webai2api-%Y%m%d.db"), got
    assert len(files) == 2, [f.name for f in files]
    st.close()
    return f"快照 1 行可读；4 旧份保留到 {len(files)} 份（keep=2）"


@case("S06")  # WAL checkpoint(TRUNCATE) 把 -wal 归零
def _():
    st = Store(TMP / "s06.db")
    for i in range(50):
        st.log_usage(status="ok", total_tokens=i)
    wal = TMP / "s06.db-wal"
    before = wal.stat().st_size if wal.exists() else 0
    st.checkpoint()
    after = wal.stat().st_size if wal.exists() else 0
    assert after == 0, (before, after)
    st.close()
    return f"-wal {before}B → {after}B"


@case("S07")  # acc_stats 累加 + settings 批量读
def _():
    st = Store(TMP / "s07.db")
    st.bump_stat("acc1", "2026-12-19", "requests", 2)
    st.bump_stat("acc1", "2026-12-19", "requests", 3)
    assert st.get_stat("acc1", "2026-12-19", "requests") == 5
    st.set_setting("a", "1")
    st.set_setting("b", "2")
    got = st.get_many({"a": "d", "b": "d", "c": "def"})
    assert got == {"a": "1", "b": "2", "c": "def"}, got
    st.close()
    return "ON CONFLICT 累加 → 5；get_many 单次往返含默认值"


@case("S08")  # 账号字段面：CRUD + 局部更新不改无关列
def _():
    st = Store(TMP / "s08.db")
    a = st.add_account("kimi", "k1", {"auth_token": "t1", "cookie": "c1",
                                      "profile": {"ua": "UA"}}, "n")
    assert a["egress"] == "system" and json.loads(a["profile"]) == {"ua": "UA"}, a
    st.update_account(a["id"], name="改名")
    r = st.get_account(a["id"])
    assert r["name"] == "改名" and r["auth_token"] == "t1", r
    st.set_account_health(a["id"], "expired")
    r = st.get_account(a["id"])
    assert r["health"] == "expired" and r["auth_token"] == "t1" and r["cookie"] == "c1"
    assert all(x not in r for x in ("password",))  # 无密码列
    st.delete_account(a["id"])
    assert st.get_account(a["id"]) is None
    st.close()
    return "profile dict→JSON；局部更新不动 token/cookie；删净"


@case("S09")  # 健康检查请求头：离线构造（不发请求）
def _():
    acc = {"auth_token": "tok", "device_id": "dev", "cookie": "c=1",
           "profile": json.dumps({"ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                        "AppleWebKit/537.36 Chrome/158.0.0.0 Safari/537.36",
                                  "platform": "Windows"})}
    h = health.deepseek_headers(acc)
    assert h["Authorization"] == "Bearer tok" and h["x-device-id"] == "dev"
    assert h["x-device-model"] == "Windows" and h["x-client-version"] == "2.10.0"
    assert h["User-Agent"].endswith("Chrome/158.0.0.0 Safari/537.36")
    assert h["sec-ch-ua-platform"] == '"Windows"' and h["Cookie"] == "c=1"
    ff = health.deepseek_headers({"auth_token": "t", "profile": "{}"})
    assert ff["User-Agent"].startswith("Mozilla/5.0 (X11; Linux x86_64")
    assert "sec-ch-ua" not in ff  # Firefox 不伪造 client hints
    return "UA/device/platform/cookie/ch-ua 同源；缺 profile 回退 Firefox、无 hints"


@case("S10")  # 周期健康检查豁免：录制池与 profile.recording 两条口径
def _():
    class Pool:
        periodic_health_enabled = False
    mon = health.HealthMonitor(Store(TMP / "s10.db"), LOG, pool_of=lambda p: Pool())
    assert mon._periodic_exempt({"provider": "x"}) is True
    mon2 = health.HealthMonitor(Store(TMP / "s10b.db"), LOG, pool_of=lambda p: None)
    assert mon2._periodic_exempt({"provider": "x"}) is False
    rec = {"provider": "y", "profile": json.dumps({"recording": {"version": 1}})}

    def _raises(_):
        raise RuntimeError("no pool")
    # 池查找抛错 → 保守 False（放行），不猜；见 health.py:433-435
    mon3 = health.HealthMonitor(Store(TMP / "s10c.db"), LOG, pool_of=_raises)
    assert mon3._periodic_exempt(rec) is False
    # 未注入 pool_of → 退回 profile.recording 口径（app.py 现签名）
    mon4 = health.HealthMonitor(Store(TMP / "s10d.db"), LOG)
    assert mon4._periodic_exempt(rec) is True
    assert mon4._periodic_exempt({"provider": "z", "profile": "{}"}) is False
    assert mon.interval >= 300  # 下限夹紧
    return "False 属性→跳过；pool_of 抛错→放行；无 pool_of→profile.recording"



@case("S11")  # system_api：/system、/usage/clean、/logs、/errors（TestClient）
def _():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from webai2api.system_api import create_system_router

    st = Store(TMP / "s11.db")
    with st._conn() as c:
        c.execute("INSERT INTO usage_log(ts,status) VALUES(?, 'ok')",
                  (time.time() - 10 * 86400,))
    app = FastAPI()
    app.state.recent_errors = [{"ts": 1.0, "path": "/v1/chat"}]
    app.include_router(create_system_router(st, LOG))
    cli = TestClient(app)
    r = cli.get("/admin/api/system").json()
    assert r["ok"] and r["data_dir"] == str(TMP), r
    assert isinstance(r["backups"], list) and isinstance(r["autostart"], bool)
    c1 = cli.post("/admin/api/system/usage/clean", json={"days": 0}).json()
    assert c1["ok"] is False and "保留天数" in c1["error"], c1
    c2 = cli.post("/admin/api/system/usage/clean", json={"days": 7}).json()
    assert c2["ok"] is True and c2["removed"] == 1, c2
    lg = cli.get("/admin/api/system/logs?lines=5").json()
    assert lg["ok"] and len(lg["lines"]) <= 5
    er = cli.get("/admin/api/system/errors").json()
    assert er["ok"] and er["errors"][0]["path"] == "/v1/chat", er
    st.close()
    return "system/clean(0 拒绝、7 删 1)/logs/errors 全通；shutdown 未调用"


@case("S12")  # 单连接跨线程：并发 log_usage 不丢不锁死
def _():
    st = Store(TMP / "s12.db")

    def _w(i):
        for _ in range(20):
            st.log_usage(status="ok", total_tokens=i)
    ths = [threading.Thread(target=_w, args=(i,)) for i in range(8)]
    [t.start() for t in ths]
    [t.join(10) for t in ths]
    assert not any(t.is_alive() for t in ths), "线程未退出（可能死锁）"
    with st._conn() as c:
        n = c.execute("SELECT COUNT(*) n FROM usage_log").fetchone()["n"]
    assert n == 160, n
    st.close()
    return "8 线程 × 20 条 = 160 行，无死锁"


@case("S13")  # autostart：只读判定（enable/disable 会写注册表，未运行）
def _():
    v = autostart.is_enabled()
    assert isinstance(v, bool)
    assert autostart._registry_enabled() in (True, False)
    assert autostart.VALUE_NAME == "webai2api"
    assert "--background" in autostart.BACKGROUND_FLAG
    cmd = autostart._exe_command()
    assert "--background" in cmd, cmd
    # 非 Windows 分支返回不可用（纯函数，不写任何东西）
    import os
    if os.name != "nt":
        assert autostart.enable()["ok"] is False
    return f"is_enabled={v}；命令带 --background；enable/disable 未执行"


for cid, ok, note in R:
    print(f"{cid} {'PASS' if ok else 'FAIL'} {note}")
n = sum(1 for _, ok, _ in R if ok)
print(f"SUMMARY {n}/{len(R)} passed  tmp={TMP}")
sys.exit(0 if n == len(R) else 1)