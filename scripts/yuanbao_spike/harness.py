"""Print Phase 0 plans only. No browser imports, login, requests or file writes.

Exit codes: 0 for --help, 2 for invalid CLI arguments, 3 for a printed plan
(evidence remains insufficient). A plan is never a successful Phase 0 run.
"""
from __future__ import annotations

import argparse
from pathlib import Path

STEPS = ("p0-1", "p0-2", "p0-3", "p0-4", "p0-5", "p0-6")
ROUTES = ("R1", "R2", "R3", "R4")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Yuanbao Phase 0 PLAN-ONLY scaffold; never opens a browser or network connection.",
        epilog="A printed plan exits 3 (blocked/evidence missing), NOT 0. --help exits 0.",
    )
    parser.add_argument("--step", choices=("all", *STEPS), default="all",
                        help="planned check group (default: all six steps)")
    parser.add_argument("--provider", choices=("yuanbao",), default="yuanbao")
    parser.add_argument("--account", metavar="ACCOUNT_ID",
                        help="user-owned account ID; not read, logged in, or modified")
    parser.add_argument("--route", choices=ROUTES,
                        help="plan one route; omitted means R1-R4 for p0-4/p0-5")
    parser.add_argument("--show", action="store_true",
                        help="record intent to use a visible window; this scaffold opens none")
    parser.add_argument("--out", type=Path,
                        default=Path("docs/refactor/yuanbao-spike/phase0-pending"),
                        metavar="REPORT_DIR", help="planned report directory; never created")
    return parser


def planned_checks(step: str) -> tuple[str, ...]:
    return {
        "p0-1": (
            "User-owned account and visible-window login; never export credentials.",
            "Negative logged-out baseline, then 3 positive login probes.",
            "p0-1b: cold-start a new process; 3 positive probes and Cookie-file mtime update.",
        ),
        "p0-2": (
            "p0-2a: input/send/assistant selectors, >=3 candidates per anchor.",
            "p0-2b: drive_ok=true; observe stop during generation, observed_after_ms>0.",
        ),
        "p0-3": (
            "p0-3a/R1: global-store, react-fiber or event-dispatch; success judged by DOM growth.",
            "p0-3b/R2 S1, then p0-3c S0 (A/B with fallback C); record mechanism and site separately.",
            "S0 requires tap installed AND first readyState=loading; check fetch/XHR/ES/WS/Worker/SW.",
            "Capture POST content-type=text/event-stream; a nonempty response.body alone is not proof.",
        ),
        "p0-4": (
            "Fixed prompt spike:reply-with-one-line; route-local raw/normalized events; preserve all text-bearing frames.",
            "First text <=30s; 15-30s is slow; >60s fails; response contains 2.",
            "After termination, observe 3000ms silence; R4 uses the same idle-finish threshold.",
        ),
        "p0-5": (
            "Record upstream state before stop, stop action, and state after stop.",
            "Require before.frames>0, after.new_frames=0, after.dom_growing=false, latency<=2000ms.",
            "No confirmation means stop_unsupported, not a fabricated upstream_stopped=true.",
        ),
        "p0-6": (
            "Redact by location; whitelist headers, remove Cookie/query values and low-entropy PII.",
            "Compute page-build tier; write only sanitized fixtures, never raw captures to the repository.",
            "Future check_redaction.py must exit 0; future replay.py --twice must produce identical sha256.",
        ),
    }[step]


def planned_outputs(step: str, out: Path, routes: tuple[str, ...]) -> tuple[Path, ...]:
    raw = Path("data/yuanbao_spike_raw") / out.name
    if step == "p0-1":
        return (out / "p0-1-login.md", out / "p0-1b-coldstart.md")
    if step == "p0-2":
        return (out / "p0-2-selectors.json",)
    if step == "p0-3":
        return (out / "p0-3-inject.jsonl", out / "p0-3-r1.json")
    if step == "p0-4":
        return tuple(path for route in routes for path in (
            raw / f"p0-4-{route}.raw.jsonl", out / f"p0-4-{route}.normalized.json",
        ))
    if step == "p0-5":
        return tuple(out / f"p0-5-{route}.stop.json" for route in routes)
    return (Path("fixtures/yuanbao/BUILD_ID_PENDING"), out / "p0-6-manifest.md",
            out / "report.json")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    selected = STEPS if args.step == "all" else (args.step,)
    routes = (args.route,) if args.route else ROUTES
    print("mode=plan-only status=blocked phase0_executed=false")
    print("requires=user-owned account, one manual login, visible Windows WebView2 window")
    print(f"account_supplied={str(bool(args.account)).lower()} "
          f"show_requested={str(args.show).lower()} (no window opened)")
    for step in selected:
        print(f"[{step}] WOULD check:")
        for check in planned_checks(step):
            print(f"  - {check}")
        for output in planned_outputs(step, args.out, routes):
            print(f"  WOULD produce: {output.as_posix()}")
    print("No checks executed or files written. Evidence gaps: V2/V3/V5/V6.")
    print("All R1-R4 failures => blocked; never switch to plan C / TokenHub / hunyuan.")
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
