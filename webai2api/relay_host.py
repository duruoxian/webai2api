"""中继进程入口（设计书 §7.4 的 `webai2api/relay_host.py`）。

`run.py` 的 `--relay-yuanbao`（P5 接线）最终调这里；P4.5 只交付可执行模块：

```
python -m webai2api.relay_host --kind yuanbao --account <acc> [--quiet]
```

失败一律非零退出（token 太短 / 状态写不了 / profile 被占），**不会**在没有
token 的情况下先把服务跑起来。
"""
from __future__ import annotations

import argparse
import sys

from .browser_session import BrowserSessionHost, HostStartupError
from .browser_session.drivers import DRIVERS


def run(kind: str, acc_id: str, *, quiet: bool = False) -> None:
    BrowserSessionHost(kind=kind).run(acc_id, quiet=quiet)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="webai2api.relay_host",
                                     description="Browser session relay host")
    parser.add_argument("--kind", required=True, choices=sorted(DRIVERS))
    parser.add_argument("--account", required=True)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    try:
        run(args.kind, args.account, quiet=args.quiet)
    except HostStartupError as exc:
        print(f"relay host startup failed: {exc}", file=sys.stderr)
        return exc.code
    except KeyError as exc:
        print(f"unknown relay kind: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
