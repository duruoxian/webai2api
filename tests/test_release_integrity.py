"""Offline release trust / version governance, using inert local files only."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_versions
import gen_bundle
import stage_release


def _version_tree(root: Path) -> Path:
    (root / "webai2api").mkdir(parents=True)
    (root / "plugin" / "src").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nversion="0.1.56"\n', encoding="utf-8")
    (root / "webai2api" / "__init__.py").write_text('__version__ = "0.1.56"\n', encoding="utf-8")
    for name in ("package.json", "plugin/package.json"):
        (root / name).write_text(json.dumps({"version": "0.4.0"}), encoding="utf-8")
    (root / "plugin" / "src" / "sidecar.mjs").write_text(
        'export const SIDECAR_RELEASE = RELEASE_MANIFEST.sidecar_release;\n', encoding="utf-8")
    (root / "plugin" / "release-manifest.json").write_text(json.dumps({
        "schema_version": 1, "core_version": "0.1.56", "plugin_version": "0.4.0",
        "protocol_version": 1, "plugin_protocol": {"min": 1, "max": 1},
        "sidecar_release": "plugin-v0.1.56", "status": "unpublished", "assets": [],
    }), encoding="utf-8")
    return root


def _inert_zip(root: Path, platform_id: str = "win64", *, core_version: str = "0.1.56") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    archive = root / f"webai2api-sidecar-{core_version}-{platform_id}.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("webai2api.exe" if platform_id == "win64" else "webai2api", b"inert fixture, never execute")
        zf.writestr("_internal/python312.dll", b"inert dependency")
    assert gen_bundle.main(["--zip", str(archive), "--archive-root", ""]) == 0
    return archive


def test_two_version_tracks_and_core_plugin_tags_are_explicit(tmp_path):
    root = _version_tree(tmp_path)
    assert check_versions.main(["--root", str(root), "--strict"]) == 0
    for tag in ("v0.1.56", "plugin-v0.1.56", "magpie-v0.4.0"):
        assert check_versions.main(["--root", str(root), "--strict", "--tag", tag]) == 0
    assert check_versions.main(["--root", str(root), "--strict", "--tag", "v0.4.0"]) == 1
    assert check_versions.main(["--root", str(root), "--strict", "--require-assets"]) == 1


def test_incompatible_protocol_fails_even_when_versions_match(tmp_path):
    root = _version_tree(tmp_path)
    path = root / "plugin/release-manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["protocol_version"] = 2
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert check_versions.main(["--root", str(root), "--strict"]) == 1


@pytest.mark.parametrize("headless", [False, True])
def test_health_advertises_the_plugin_protocol_from_an_empty_temp_store(tmp_path, headless):
    import logging
    from fastapi.testclient import TestClient
    from webai2api import __version__
    from webai2api.app import build_app
    from webai2api.providers import ProviderRegistry
    from webai2api.store import Store

    store = Store(tmp_path / "data" / "webai2api.db")
    client = None
    try:
        logger = logging.getLogger("release-protocol-fixture")
        registry = ProviderRegistry(store, logger)
        app = build_app(store, registry, logger, headless=headless, internal_token="inert-local-fixture")
        # No lifespan startup: no real user service, account, browser or upstream.
        client = TestClient(app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000))
        response = client.get("/health")
        assert response.status_code == 200
        payload = response.json()
        manifest = json.loads((ROOT / "plugin/release-manifest.json").read_text(encoding="utf-8"))
        assert type(payload["protocol_version"]) is int
        assert payload["protocol_version"] == manifest["protocol_version"]
        assert payload["version"] == __version__
    finally:
        if client is not None:
            client.close()
        store.close()


def test_plugin_pins_come_from_verified_real_bytes(tmp_path):
    root = _version_tree(tmp_path / "source")
    archive = _inert_zip(tmp_path / "dist")
    target = tmp_path / "prepared" / "release-manifest.json"
    stage_release.prepare_plugin_manifest([archive.parent], target,
        source_root=root, base_url="https://release.invalid/plugin-v0.1.56")
    manifest = json.loads(target.read_text(encoding="utf-8"))
    assert manifest["status"] == "prepared"
    asset, = manifest["assets"]
    assert asset["sha256"] == hashlib.sha256(archive.read_bytes()).hexdigest()
    assert asset["size"] == archive.stat().st_size
    with zipfile.ZipFile(archive) as zf:
        assert asset["bundle_sha256"] == hashlib.sha256(zf.read("bundle.json")).hexdigest()
        assert set(asset["files"]) == {"webai2api.exe", "_internal/python312.dll"}
    assert asset["url"] == "https://release.invalid/plugin-v0.1.56/" + archive.name
    (root / "plugin/release-manifest.json").write_text(target.read_text(encoding="utf-8"), encoding="utf-8")
    assert check_versions.main(["--root", str(root), "--strict", "--require-assets"]) == 0


def test_prepared_plugin_manifest_passes_offline_local_install_checker(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node unavailable")
    # This integration invokes the current source checker; legacy unit fixtures stay pinned.
    source = check_versions.collect(ROOT)
    core_version = source["values"]["pyproject"]
    archive = _inert_zip(tmp_path / "dist", core_version=core_version)
    if sys.platform != "win32":
        native = ("macos-" + ("arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64")) if sys.platform == "darwin" else "linux-x64"
        archive = _inert_zip(archive.parent, native, core_version=core_version)
    target = tmp_path / "prepared" / "release-manifest.json"
    prepared = stage_release.prepare_plugin_manifest([archive.parent], target, source_root=ROOT)
    assert prepared["plugin_version"] == source["values"]["npm_plugin"]
    env = dict(os.environ)
    for name in ("WEBAI2API_BIN", "WEBAI2API_PYTHON", "WEBAI2API_SIDECAR_RELEASE", "WEBAI2API_SIDECAR_URL"):
        env.pop(name, None)
    result = subprocess.run([node, str(ROOT / "plugin/scripts/check-plugin.mjs"), "--require-assets",
        "--manifest", str(target), "--sidecar-archive", str(archive)],
        cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "fresh install and verified cache, never execute" in result.stdout
    assert "all checks passed" in result.stdout


def test_prebuild_gate_and_plugin_pinning_are_connected():
    text = (ROOT / ".github/workflows/build-release.yml").read_text(encoding="utf-8")
    gate = text.index("Version policy gate (before dependency install and build)")
    build = text.index("- name: Build exe")
    assert gate < build
    assert "--require-assets" in text and "--sidecar-archive" in text
    assert "--plugin-manifest plugin/release-manifest.json" in text
    for name, entry in (("package.json", "plugin/release-manifest.json"),
                        ("plugin/package.json", "release-manifest.json")):
        package = json.loads((ROOT / name).read_text(encoding="utf-8"))
        assert entry in package["files"]
        assert "--require-assets" in package["scripts"]["prepack"]


def test_tag_ci_preserves_locally_verified_release_assets():
    workflow = ROOT / ".github/workflows/build-release.yml"
    text = workflow.read_text(encoding="utf-8")
    assert "permissions:\n  contents: read\n" in text
    assert "contents: write" not in text
    assert "softprops/action-gh-release@" not in text
    assert "- name: Publish release" not in text
    assert "gh release" not in text
    assert "actions/upload-artifact@v4" in text
    assert "name: magpie-webai2api-prepared" in text
    assert "dist/release-manifest.json" in text and "dist/*.tgz" in text
    prepare = text.split(
        "- name: Prepare complete sidecar and trusted plugin pins from final signed-or-unsigned archive", 1
    )[1].split("- name: Pack plugin", 1)[0]
    assert '$base = "https://github.com/$env:GITHUB_REPOSITORY/releases/download/plugin-v$version"' in prepare
    assert "$env:GITHUB_REF_NAME" not in prepare
    assert "--plugin-manifest plugin/release-manifest.json --base-url $base" in prepare
    for workflow in (workflow, ROOT / ".github/workflows/contract-golden.yml"):
        assert "python -m pytest -q --ignore=tests/test_deepseek_pow_robust.py -k 'not pow'" in workflow.read_text(encoding="utf-8")


def test_plugin_pins_refuse_tampered_bundle_and_do_not_replace_manifest(tmp_path):
    root = _version_tree(tmp_path / "source")
    archive = _inert_zip(tmp_path / "dist")
    output = tmp_path / "pins.json"
    output.write_text("existing pinned manifest", encoding="utf-8")
    with zipfile.ZipFile(archive) as src:
        records = [(i, src.read(i.filename)) for i in src.infolist()]
    with zipfile.ZipFile(archive, "w") as dst:
        for info, data in records:
            dst.writestr(info, b"tampered" if info.filename.endswith(".dll") else data)
    with pytest.raises(stage_release.ReleaseStageError, match="verified|校验"):
        stage_release.prepare_plugin_manifest([archive.parent], output, source_root=root)
    assert output.read_text(encoding="utf-8") == "existing pinned manifest"


@pytest.mark.parametrize("name", ["../x", "/x", "C:/x", "x\\y", "a/../b", "aux.txt", "a/dot.", "a/evil:stream"])
def test_bundle_rejects_unsafe_zip_names(tmp_path, name):
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("webai2api.exe", b"inert")
        entry = zipfile.ZipInfo()
        entry.filename = name  # preserve a raw backslash on Windows too
        zf.writestr(entry, b"inert")
    with pytest.raises(ValueError):
        gen_bundle.build_bundle_from_zip(archive)


def test_bundle_rejects_duplicate_and_case_colliding_zip_names(tmp_path):
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("webai2api.exe", b"inert")
        zf.writestr("WEBAI2API.EXE", b"inert duplicate")
    with pytest.raises(ValueError):
        gen_bundle.build_bundle_from_zip(archive)


def test_directory_verify_rejects_extra_file(tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    (app / "webai2api.exe").write_bytes(b"inert")
    assert gen_bundle.main(["--dir", str(app)]) == 0
    (app / "unlisted.dll").write_bytes(b"inert")
    assert gen_bundle.main(["--dir", str(app), "--verify"]) == 1
