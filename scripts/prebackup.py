"""迁移/升级前的在线备份（P0 交付物）。

用 SQLite 在线备份 API（``Store.backup_to``）导出**一致快照**，
不裸拷 db+wal（WAL 未 checkpoint 时裸拷可能缺数据）。

用法（仓库根）::

    .venv-p0/Scripts/python.exe scripts/prebackup.py [--dest DIR] [--keep N]

默认目标：``<WAPI_DATA_DIR>/backups/pre-upgrade-<YYYYmmdd-HHMMSS>.db``。
退出码：0 成功；1 失败（找不到 db / 备份异常）。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="SQLite 在线备份（迁移前快照）")
    ap.add_argument("--dest", default="", help="目标目录（默认 <数据目录>/backups）")
    ap.add_argument("--keep", type=int, default=7, help="保留最近 N 份 pre-upgrade 快照")
    args = ap.parse_args(argv[1:])

    from webai2api.paths import user_data_dir
    from webai2api.store import Store

    data_dir = Path(user_data_dir())
    db_path = data_dir / "webai2api.db"
    if not db_path.exists():
        print(f"FAIL 数据库不存在: {db_path}", file=sys.stderr)
        return 1

    dest_dir = Path(args.dest) if args.dest else data_dir / "backups"
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = dest_dir / f"pre-upgrade-{stamp}.db"

    store = Store(db_path)
    try:
        store.backup_to(dest)
    finally:
        store.close()

    size = dest.stat().st_size if dest.exists() else 0
    if not size:
        print(f"FAIL 快照为空: {dest}", file=sys.stderr)
        return 1
    # 只清理本脚本产出的 pre-upgrade-*，不碰每日 auto_backup 的 webai2api-*.db
    olds = sorted(dest_dir.glob("pre-upgrade-*.db"))
    for old in olds[:-max(1, args.keep)]:
        try:
            old.unlink()
        except OSError:
            pass
    print(f"OK {dest} ({size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
