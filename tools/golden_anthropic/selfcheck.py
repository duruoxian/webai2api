"""自检：录包 → 可重复性 → 回放 → 反向验证（回放器必须能抓到漂移）。

跑法：
    D:/study/项目/webai2api/.venv-p0/Scripts/python.exe tools/golden_anthropic/selfcheck.py

四件事，任一失败退出码 1：
1. 录包两次到临时目录，两份 NDJSON 必须逐字节相同（可重复）；
2. 临时录包结果必须与仓库里的基准文件逐字节相同（基准不过期）；
3. 离线回放 + 整链路重录全绿；
4. 把基准里一个正文改一个字，离线回放必须报失败（防「回放器永远绿」）。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
for p in (str(ROOT), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import record_golden  # noqa: E402
import replay_golden  # noqa: E402
from golden_harness import load_cases  # noqa: E402

TOOLS_DIR = HERE / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

FIXTURE_DIR = replay_golden.FIXTURE_DIR


def _bytes_summary(d: Path) -> str:
    path = d / replay_golden.MAIN_FILE
    return f"{path.stat().st_size}B（{replay_golden.MAIN_FILE}）"


def main() -> int:
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="wapi-selfcheck-") as tmp:
        tmp_path = Path(tmp)
        out1, out2 = tmp_path / "run1", tmp_path / "run2"
        record_golden.main(["--out", str(out1)])
        record_golden.main(["--out", str(out2)])

        name = replay_golden.MAIN_FILE
        a, b = (out1 / name).read_bytes(), (out2 / name).read_bytes()
        if a != b:
            failures.append(f"两次录制 {name} 不一致（{len(a)} vs {len(b)} 字节）")
        if b != (FIXTURE_DIR / name).read_bytes():
            failures.append(f"{name} 与仓库基准不一致：基准已过期，请重跑 record_golden.py")
        repeatable = not failures

        cases = load_cases(FIXTURE_DIR / replay_golden.MAIN_FILE)
        print(f"\n[1] 基准文件：{len(cases)} 个 case，{_bytes_summary(FIXTURE_DIR)}")
        print(f"[2] 两次录制逐字节一致：{'是' if repeatable else '否'}")
        print(f"[3] 基准与本次录制一致：{'是' if repeatable else '否'}")

        offline_rc = replay_golden.main(["--offline-only", "--dir", str(FIXTURE_DIR)])
        full_rc = replay_golden.main(["--dir", str(FIXTURE_DIR)])
        if offline_rc != 0:
            failures.append("离线回放失败")
        if full_rc != 0:
            failures.append("整链路重录失败")

        # 反向验证：改一个字，但把 expect 的字节/哈希一起改对，让基准「自洽」。
        # 这样回放器只能靠「从 upstream_frames 重建」和语义断言抓到漂移，
        # 排除「只靠哈希自洽检查」的假阳性。
        mut = tmp_path / "mut"
        shutil.copytree(FIXTURE_DIR, mut)
        import json as _json

        from golden_harness import body_fingerprint_sse

        main_path = mut / replay_golden.MAIN_FILE
        rows = [
            _json.loads(x)
            for x in main_path.read_text(encoding="utf-8").splitlines()
            if x.strip()
        ]
        target = rows[0]
        assert target["case"] == "messages_stream_text", target["case"]
        before = "".join(target["our_sse_chunks"])
        after = before.replace('"text": "你好"', '"text": "你坏"', 1)
        assert after != before, "篡改锚点失效：SSE 里找不到目标正文"
        # 保持一事件一 chunk 的分块形态，只让正文内容漂移
        sep = "\n\n"
        chunks = [part + sep for part in after.split(sep) if part.strip()]
        assert len(chunks) == len(target["our_sse_chunks"]), (
            len(chunks), len(target["our_sse_chunks"]))
        target["our_sse_chunks"] = chunks
        target["expect"]["sse_events"] = list(chunks)
        target["expect"].update(body_fingerprint_sse(chunks))
        main_path.write_text(
            "\n".join(_json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        neg_ok, neg_summary = replay_golden.replay(mut, offline_only=True, quiet=True)
        caught = not neg_ok
        print(f"\n[4] 反向验证（篡改一个正文 + 同步改哈希）：回放器 "
              f"{'抓到漂移' if caught else '没抓到'}")
        if caught:
            print(f"    抓到的失败：{neg_summary['failures'][0][:160]}")
        else:
            failures.append("回放器对篡改后的基准仍然报绿（断言不生效）")

    # 跨面互操作：同一 loader + 同一完整性校验器吃两份 fixture
    from cross_fixture_check import cross_check

    cross_ok, cross_summary = cross_check()
    print("\n[5] 跨面互操作（同一 loader 读 03/04 两份 fixture）："
          f"{'通过' if cross_ok else '失败'}"
          f"（openai {cross_summary.get('openai_cases')} 条 + "
          f"anthropic {cross_summary.get('anthropic_cases')} 条，"
          f"{cross_summary.get('checks')} 项断言）")
    if not cross_ok:
        failures.append(
            "跨面互操作失败：" + str(cross_summary.get("failures")
                                       or cross_summary.get("error"))
        )

    print("\n==== 自检结论 ====")
    print(f"case 数：{len(cases)}")
    print(f"基准字节：{_bytes_summary(FIXTURE_DIR)}")
    print(f"整链路重录：{'全绿' if full_rc == 0 else '失败'}")
    print(f"反向验证：{'通过' if caught else '失败'}")
    print(f"跨面互操作：{'通过' if cross_ok else '失败'}")
    if failures:
        print("失败项：")
        for f in failures:
            print(" - " + f)
        return 1
    print("全部通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
