#!/usr/bin/env python3
"""Read-only core/sidecar and independently versioned Magpie release gate.

Core: pyproject == __version__ == manifest.core_version, sidecar tag plugin-vCORE.
Plugin: root package == nested package == manifest.plugin_version.
Protocol: manifest.protocol_version must fall within plugin_protocol.min/max.
--require-assets additionally blocks an unpublished/empty plugin package.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "plugin/release-manifest.json"
DOMAINS = ("python", "npm_root", "npm_plugin", "sidecar_pin", "protocol")
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass


def collect(root: Path = ROOT) -> dict[str, Any]:
    root = Path(root)
    errors: list[str] = []
    values: dict[str, Any] = {}

    def read(label, fn):
        try:
            return fn()
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            errors.append(f"{label}: {exc}")
            return ""

    values["pyproject"] = read("pyproject.toml", lambda: tomllib.loads(
        (root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"])
    values["init"] = read("webai2api/__init__.py", lambda: re.search(
        r'^__version__\s*=\s*["\']([^"\']+)["\']',
        (root / "webai2api/__init__.py").read_text(encoding="utf-8"), re.M).group(1))
    for name, relative in (("npm_root", "package.json"), ("npm_plugin", "plugin/package.json")):
        values[name] = read(relative, lambda rel=relative: json.loads(
            (root / rel).read_text(encoding="utf-8"))["version"])
    manifest = read(MANIFEST, lambda: json.loads((root / MANIFEST).read_text(encoding="utf-8")))
    if not isinstance(manifest, dict):
        manifest = {}
        errors.append("release manifest must be an object")
    values["sidecar_pin"] = manifest.get("sidecar_release", "")
    values["protocol"] = manifest.get("protocol_version")
    source = read("plugin/src/sidecar.mjs", lambda: (root / "plugin/src/sidecar.mjs").read_text(encoding="utf-8"))
    if "SIDECAR_RELEASE = RELEASE_MANIFEST.sidecar_release" not in source:
        errors.append("SIDECAR_RELEASE must use the packaged release manifest")
    cache = ""
    html = root / "webai2api/web/index.html"
    if html.is_file():
        match = re.search(r"\?v=([0-9A-Za-z.+-]+)", html.read_text(encoding="utf-8"))
        cache = match.group(1) if match else ""
    return {"root": str(root), "values": values, "manifest": manifest, "errors": errors,
            "domains": {"python": values["pyproject"], "npm_root": values["npm_root"],
                        "npm_plugin": values["npm_plugin"], "sidecar_pin": values["sidecar_pin"],
                        "protocol": values["protocol"]}, "html_cache": cache}


def diff(info: dict[str, Any], *, tag: str = "", expected: str = "",
         require_assets: bool = False) -> list[str]:
    out = [f"读取失败: {error}" for error in info.get("errors", [])]
    vals, manifest = info.get("values", {}), info.get("manifest", {})
    core, plugin = expected or vals.get("pyproject", ""), vals.get("npm_root", "")
    for name, value in (("core", core), ("plugin", plugin)):
        if not isinstance(value, str) or not re.fullmatch(r"\d+\.\d+\.\d+", value):
            out.append(f"{name} version invalid: {value!r}")
    if vals.get("pyproject") != vals.get("init"):
        out.append(f"python 域内部不一致: pyproject={vals.get('pyproject')} init={vals.get('init')}")
    if vals.get("pyproject") != core:
        out.append(f"core != expected {core}")
    if vals.get("npm_plugin") != plugin:
        out.append(f"npm_plugin: {vals.get('npm_plugin')} != npm_root {plugin}")
    for field, value in (("schema_version", 1), ("core_version", core), ("plugin_version", plugin),
                         ("sidecar_release", f"plugin-v{core}")):
        if manifest.get(field) != value:
            out.append(f"manifest.{field}: {manifest.get(field)!r} != {value!r}")
    protocol, compatible = manifest.get("protocol_version"), manifest.get("plugin_protocol", {})
    minimum, maximum = ((compatible.get("min"), compatible.get("max"))
                        if isinstance(compatible, dict) else (None, None))
    if (type(protocol) is not int or type(minimum) is not int or type(maximum) is not int
            or minimum < 1 or not minimum <= protocol <= maximum):
        out.append("protocol is outside plugin_protocol min/max")
    assets = manifest.get("assets")
    if not isinstance(assets, list):
        out.append("manifest.assets must be an array")
        assets = []
    status = manifest.get("status")
    if status not in ("unpublished", "prepared") or (status == "unpublished" and assets):
        out.append("manifest.status/assets inconsistent")
    if (require_assets or status == "prepared") and not assets:
        out.append("release assets not prepared")
    platforms: set[str] = set()
    for asset in assets:
        if not isinstance(asset, dict):
            out.append("invalid asset object")
            continue
        pid = asset.get("platform_id")
        if pid not in ("win64", "macos-arm64", "macos-x64", "linux-x64") or pid in platforms:
            out.append(f"invalid/duplicate platform_id: {pid}")
        platforms.add(str(pid))
        archive = f"webai2api-sidecar-{core}-{pid}.zip"
        if asset.get("archive_name") != archive or asset.get("kind") != "sidecar":
            out.append(f"invalid sidecar asset: {asset.get('archive_name')}")
        for field in ("sha256", "bundle_sha256"):
            if not isinstance(asset.get(field), str) or not re.fullmatch("[0-9a-f]{64}", asset[field]):
                out.append(f"asset.{field} missing/invalid")
        if type(asset.get("size")) is not int or not 22 <= asset["size"] <= 1024**3:
            out.append("asset.size invalid")
        url = urlsplit(str(asset.get("url", "")))
        if url.scheme != "https" or not url.netloc or url.username or url.password or url.fragment:
            out.append("asset.url must use HTTPS")
        root = asset.get("archive_root")
        bin_name = "webai2api.exe" if pid == "win64" else "webai2api"
        if (not isinstance(root, str) or root not in ("", "webai2api") or
                asset.get("bin_name") != bin_name or
                asset.get("exec_relpath") != (root + "/" if root else "") + bin_name):
            out.append("asset layout invalid")
    accepted_tags = (f"v{core}", f"plugin-v{core}", f"magpie-v{plugin}")
    if tag and tag not in accepted_tags:
        out.append(f"tag: {tag} not in {accepted_tags}")
    return out


def advisory(info: dict[str, Any], base: str) -> list[str]:
    cache = info.get("html_cache", "")
    return [f"html_cache: ?v={cache} 与 {base} 不一致"] if cache and not (cache == base or cache.startswith(base + ".")) else []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--tag", default="", help="vCORE / plugin-vCORE / magpie-vPLUGIN")
    parser.add_argument("--expected", default="", help="expected core version")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--require-assets", action="store_true", help="plugin release artifact must have real pinned assets")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    info = collect(Path(args.root))
    problems = diff(info, tag=args.tag, expected=args.expected, require_assets=args.require_assets)
    notes = advisory(info, args.expected or info["values"]["pyproject"])
    if args.json:
        print(json.dumps({**info, "differences": problems, "advisory": notes, "consistent": not problems}, ensure_ascii=False, indent=2))
    else:
        print("versions: " + " ".join(f"{key}={value!r}" for key, value in info["values"].items()))
        for item in problems:
            print(f"DIFF {item}")
        for item in notes:
            print(f"ADVISORY {item}")
        print(f"version check={'inconsistent' if problems else 'consistent'} differences={len(problems)} strict={args.strict}")
    return 1 if problems and (args.strict or args.require_assets) else 0


if __name__ == "__main__":
    raise SystemExit(main())
