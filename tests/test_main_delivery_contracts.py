"""Local delivery contracts for the maintained main product scope."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _tool(name):
    path = ROOT / "scripts" / f"{name}.py"
    assert path.is_file(), f"missing delivery tool: {name}"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_root_and_nested_packaging_include_checker_and_trust_anchor():
    root = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    nested = json.loads((ROOT / "plugin/package.json").read_text(encoding="utf-8"))
    assert root["version"] == nested["version"] == "0.2.11"
    assert root["scripts"]["test"] == 'node --test "plugin/test/*.test.mjs"'
    assert "--require-assets" in root["scripts"]["prepack"]
    assert "plugin/release-manifest.json" in root["files"]
    assert "plugin/scripts" in root["files"]
    assert "release-manifest.json" in nested["files"]
    assert "scripts/check-plugin.mjs" in nested["files"]
    assert "bin" not in nested["files"]
    assert "--require-assets" in nested["scripts"]["prepack"]


def test_version_gate_keeps_main_core_and_plugin_independent():
    check = _tool("check_versions")
    info = check.collect(ROOT)
    assert check.diff(info) == []
    assert info["values"]["pyproject"] == "0.2.0"
    assert info["values"]["npm_root"] == "0.2.11"
    assert info["manifest"]["sidecar_release"] == "plugin-v0.2.0"
    assert info["manifest"]["status"] == "unpublished"
    assert info["manifest"]["assets"] == []
    assert check.diff(info, tag="v0.2.0") == []
    assert check.diff(info, tag="v0.1.53")
    assert check.diff(info, require_assets=True)
    altered = {**info, "manifest": {**info["manifest"], "core_version": "0.1.56"}}
    assert check.diff(altered)


def test_full_bundle_detects_runtime_file_tampering(tmp_path):
    gen = _tool("gen_bundle")
    app = tmp_path / "app"
    (app / "_internal").mkdir(parents=True)
    (app / "webai2api.exe").write_bytes(b"inert-test-executable")
    (app / "_internal/runtime.dll").write_bytes(b"inert-runtime")
    bundle = gen.build_bundle_from_dir(app)
    assert bundle["file_count"] == 2
    archive = tmp_path / "app.zip"
    with zipfile.ZipFile(archive, "w") as stream:
        for name in bundle["files"]:
            stream.write(app / name, name)
        stream.writestr("bundle.json", json.dumps(bundle))
    assert gen.verify_zip_bundle(archive, bundle, bundle_entry="bundle.json")[0]
    with zipfile.ZipFile(archive, "w") as stream:
        stream.writestr("webai2api.exe", b"inert-test-executable")
        stream.writestr("_internal/runtime.dll", b"tampered-runtime")
        stream.writestr("bundle.json", json.dumps(bundle))
    assert not gen.verify_zip_bundle(archive, bundle, bundle_entry="bundle.json")[0]


def test_asset_parser_does_not_fall_back_for_unknown_platform():
    _tool("gen_bundle")
    stage = _tool("stage_release")
    assert stage.parse_asset_name("webai2api-sidecar-0.1.53-win64.zip")["kind"] == "sidecar"
    with pytest.raises(stage.SidecarAssetError, match="unsupported_platform"):
        stage.parse_asset_name("webai2api-sidecar-0.1.53-linux-arm64.zip")


def test_build_and_pack_gates_are_real_commands():
    workflow = (ROOT / ".github/workflows/build-release.yml").read_text(encoding="utf-8")
    assert "scripts/check_versions.py --strict" in workflow
    assert "node --test" in workflow and "plugin/test/*.test.mjs" in workflow
    assert "python -B -m pytest" in workflow
    assert "--ignore=tests/test_deepseek_pow_robust.py" in workflow
    assert "scripts/gen_bundle.py" in workflow
    assert "contents: read" in workflow
    assert "contents: write" not in workflow
    assert "--tag $env:GITHUB_REF_NAME" in workflow
    assert "actions/upload-artifact@v4" in workflow
    assert "--verify" in workflow
    assert "webai2api-desktop-$version-win64.zip" in workflow
    assert "webai2api-win64.zip" in workflow
    assert "SHA256SUMS.txt" in workflow
    for forbidden in ("Publish release", "action-gh-release", "gh release", "SIGNPATH_",
                      "npm pack", "--plugin-manifest", "webai2api-sidecar-", "*.tgz"):
        assert forbidden not in workflow
    builder = (ROOT / "plugin/scripts/build-sidecar.sh").read_text(encoding="utf-8")
    assert 'rm -rf plugin/bin' not in builder
    assert "产物目录必须是新的独立目录" in builder


@pytest.mark.parametrize("name,directory", [
    ("build-release.yml", "webai2api-release-test-data"),
    ("plugin-test.yml", "webai2api-unit-test-data"),
])
def test_workflow_data_directory_is_initialized_in_a_runner_step(name, directory):
    workflow = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
    assert "WAPI_DATA_DIR: ${{ runner.temp }}" not in workflow
    initialization = f'"WAPI_DATA_DIR=$env:RUNNER_TEMP/{directory}" >> $env:GITHUB_ENV'
    assert initialization in workflow
    assert "shell: pwsh" in workflow[:workflow.index(initialization)]
    assert workflow.index(initialization) < workflow.index("actions/setup-python@v5")
