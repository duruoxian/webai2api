"""任务 D：P6/P7 平台/打包/CI/发布审计项修复回归测试。

覆盖审计修复：
1. cp1252 崩溃：`export_platform_capabilities.py --check` 与 `check_versions.py`
   报告模式在 ``env -u PYTHONUTF8 PYTHONIOENCODING=cp1252`` 下 exit 0；
2. `packaging/*.spec` 的 `collect_all` 必须已绑定（AST 检查，防 except 吞掉
   未绑定名字导致原生依赖收集为空）；
3. `gen_bundle.verify_zip` 过滤目录条目（带目录结构的 zip 不得 verify=failed），
   拒绝 `external_attr` 指示 symlink/hardlink 的条目；
4. `stage_release` 的 `bundle_verified` 必须来自全量 hash 校验：篡改包内 dll
   后必须 False；
5. workflows：contract job / contract-replay 含 ``node --test`` 全量、
   python 步骤环境 utf-8、check_versions 报告模式 + tag 发布 --strict 门、
   doc-refs 步骤保留；
6. `proxy.proxy_args` 非法 egress 字符串抛 `EgressUnsupported`（§6.1.4）；
7. `platform.paths.log_dir()/app_support_dir()` 存在且 `WAPI_DATA_DIR` 优先，
   `platform.logging.log_dir()` 跟随 paths，`platform/__init__` docstring 列全模块；
8. 唯一项目说明书 `docs/项目说明书.md` 与 `AGENTS.md` 齐全且包含核心契约标记。
"""
from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import gen_bundle  # noqa: E402
import stage_release  # noqa: E402
from webai2api.platform import logging as platform_logging  # noqa: E402
from webai2api.platform import paths as platform_paths  # noqa: E402
from webai2api.platform import proxy  # noqa: E402


def _cp1252_env() -> dict[str, str]:
    """复现 Windows 管道默认编码：去掉 PYTHONUTF8，强制 cp1252 标准流。"""
    env = dict(os.environ)
    env.pop("PYTHONUTF8", None)
    env["PYTHONIOENCODING"] = "cp1252"
    return env


# ── 1) cp1252 崩溃 ───────────────────────────────────────────────

def test_export_platform_capabilities_check_exit_zero_under_cp1252():
    script = SCRIPTS / "export_platform_capabilities.py"
    r = subprocess.run([sys.executable, str(script), "--check"],
                       cwd=str(ROOT), env=_cp1252_env(),
                       capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    # 重配后 stdout 必须是合法 utf-8（含中文能力说明），不是 cp1252 字节
    text = r.stdout.decode("utf-8")  # 解码失败即回归
    data = json.loads(text)
    assert data["schema_version"] == 1
    assert "check=ok" in r.stderr.decode("utf-8")


def test_check_versions_report_mode_exit_zero_under_cp1252():
    script = SCRIPTS / "check_versions.py"
    r = subprocess.run([sys.executable, str(script)],
                       cwd=str(ROOT), env=_cp1252_env(),
                       capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    text = r.stdout.decode("utf-8")
    assert "version check=consistent" in text
    assert "DIFF" not in text


def test_check_versions_strict_under_cp1252_does_not_crash_on_encoding():
    """--strict must pass the real checkout even with cp1252 parent streams."""
    script = SCRIPTS / "check_versions.py"
    r = subprocess.run([sys.executable, str(script), "--strict"],
                       cwd=str(ROOT), env=_cp1252_env(),
                       capture_output=True, timeout=120)
    assert r.returncode == 0, r.stdout.decode("utf-8", "replace")
    assert "UnicodeEncodeError" not in r.stderr.decode("utf-8", "replace")


# ── 2) spec 的 collect_all 绑定 ──────────────────────────────────

def _spec_collect_all_imported(path: Path) -> bool:
    """AST：若 spec 调用了 collect_all，则必须从 PyInstaller.utils.hooks 导入。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "PyInstaller.utils.hooks":
            imported.update(a.name for a in node.names)
    used = any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        and n.func.id == "collect_all"
        for n in ast.walk(tree)
    )
    if not used:
        return True  # 未使用 collect_all 的 spec 不适用
    return "collect_all" in imported


@pytest.mark.parametrize("name", ["win.spec", "macos.spec", "linux.spec"])
def test_packaging_specs_bind_collect_all(name):
    path = ROOT / "packaging" / name
    assert _spec_collect_all_imported(path), f"{name} 调用 collect_all 但未导入"


def test_linux_spec_collect_all_import_line_present():
    text = (ROOT / "packaging" / "linux.spec").read_text(encoding="utf-8")
    assert "from PyInstaller.utils.hooks import collect_all" in text


# ── 3) gen_bundle：目录条目过滤 + 链接条目拒绝 ───────────────────

def _make_zip(path: Path, entries: dict[str, bytes]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


def test_gen_bundle_verify_filters_directory_entries(tmp_path):
    """含目录条目的 zip：verify 不得把目录当未声明文件（审计：14 目录项 failed）。"""
    entries = {
        "webai2api.exe": b"exe",
        "_internal/": b"",
        "_internal/base_library.zip": b"lib",
        "assets/": b"",
        "assets/readme.txt": b"r",
        "webai2api/": b"",
    }
    zp = _make_zip(tmp_path / "dirs.zip", entries)
    assert gen_bundle.main(["--zip", str(zp), "--archive-root", ""]) == 0
    ok, problems = gen_bundle.verify_zip(zp)
    assert ok is True, problems
    with zipfile.ZipFile(zp) as zf:
        bundle = json.loads(zf.read("bundle.json").decode("utf-8"))
    assert "assets/readme.txt" in bundle["files"]
    assert not any(n.endswith("/") for n in bundle["files"])


def _zip_with_link_entry(tmp_path: Path, mode: int, name: str = "link.txt") -> Path:
    zp = tmp_path / f"link_{mode}.zip"
    with zipfile.ZipFile(zp, "w") as zf:
        zi = zipfile.ZipInfo("webai2api.exe")
        zf.writestr(zi, b"exe")
        li = zipfile.ZipInfo(name)
        li.external_attr = (mode << 16)
        zf.writestr(li, b"target")
    return zp


def test_gen_bundle_rejects_symlink_entries(tmp_path):
    zp = _zip_with_link_entry(tmp_path, 0o120000)  # S_IFLNK
    with pytest.raises(ValueError, match="符号/硬链接"):
        gen_bundle.build_bundle_from_zip(zp, archive_root="")


def test_gen_bundle_rejects_hardlink_entries(tmp_path):
    zp = _zip_with_link_entry(tmp_path, 0o10000)  # zip 硬链接类型位约定
    with pytest.raises(ValueError, match="符号/硬链接"):
        gen_bundle.build_bundle_from_zip(zp, archive_root="")


def test_gen_bundle_verify_rejects_link_entries(tmp_path):
    """verify 也必须拒绝链接条目（即便清单本身一致）。"""
    import hashlib

    zp = _zip_with_link_entry(tmp_path, 0o120000)
    bundle = {
        "schema_version": 1, "archive_root": "", "bin_name": "webai2api.exe",
        "exec_relpath": "webai2api.exe", "file_count": 1,
        "files": {"webai2api.exe": {"sha256": hashlib.sha256(b"exe").hexdigest(),
                                    "size": 3}},
    }
    ok, problems = gen_bundle.verify_zip_bundle(zp, bundle, bundle_entry="")
    assert ok is False
    assert any("符号/硬链接" in p for p in problems)


def test_gen_bundle_rejects_undefined_mode_bits(tmp_path):
    """审计复核：掩码会漏检未定义高位（0o300000 被抹成类型 0 放行）→ 必须拒绝。
    external_attr 是 32 位，物理 zip 无法携带 0o300000<<16（struct 会报错），
    故该分支用假条目直接测 _is_link_entry 的防御逻辑。"""
    import types

    fake = types.SimpleNamespace(external_attr=(0o300000 << 16))
    assert gen_bundle._is_link_entry(fake) is True
    fake2 = types.SimpleNamespace(external_attr=(0o1000000 << 16))  # 超过 18 位模式上限
    assert gen_bundle._is_link_entry(fake2) is True
    # 物理可达的未定义类型位（如 socket/FIFO）在 zip 层拒绝（见下一测试）


def test_gen_bundle_rejects_socket_and_fifo_types(tmp_path):
    for mode in (0o140000, 0o10000):  # socket / FIFO（FIFO 与硬链接位同值，宽松方向拒绝）
        zp = _zip_with_link_entry(tmp_path, mode, name=f"s{mode}.txt")
        with pytest.raises(ValueError, match="符号/硬链接"):
            gen_bundle.build_bundle_from_zip(zp, archive_root="")


def test_gen_bundle_accepts_regular_with_permission_bits(tmp_path):
    """真实 zip（PyInstaller 等）带权限位 0o100644：必须放行，不得误杀。"""
    zp = tmp_path / "perm.zip"
    with zipfile.ZipFile(zp, "w") as zf:
        zi = zipfile.ZipInfo("webai2api.exe")
        zi.external_attr = (0o100644 << 16)
        zf.writestr(zi, b"exe")
    bundle = gen_bundle.build_bundle_from_zip(zp, archive_root="")
    assert "webai2api.exe" in bundle["files"]
    ok, problems = gen_bundle.verify_zip_bundle(
        zp, bundle, bundle_entry="")
    assert ok is True, problems


def test_gen_bundle_accepts_directory_type_entries(tmp_path):
    """目录类型位（0o040755）条目放行（按名以 / 结尾另行过滤，不算未声明文件）。"""
    zp = tmp_path / "dirtype.zip"
    with zipfile.ZipFile(zp, "w") as zf:
        di = zipfile.ZipInfo("assets/")
        di.external_attr = (0o040755 << 16)
        zf.writestr(di, b"")
        zi = zipfile.ZipInfo("webai2api.exe")
        zf.writestr(zi, b"exe")
    bundle = gen_bundle.build_bundle_from_zip(zp, archive_root="")
    assert set(bundle["files"]) == {"webai2api.exe"}
    ok, problems = gen_bundle.verify_zip_bundle(zp, bundle, bundle_entry="")
    assert ok is True, problems


# ── 4) stage_release：bundle_verified 必须来自全量 hash 校验 ──────

def _sidecar_zip_with_bundle(dist: Path, version: str, platform_id: str) -> Path:
    zp = _make_zip(dist / f"webai2api-sidecar-{version}-{platform_id}.zip", {
        "webai2api.exe": b"exe-bytes",
        "_internal/base_library.zip": b"lib",
        "_internal/libcrypto-3.dll": b"crypto-bytes",
    })
    assert gen_bundle.main(["--zip", str(zp), "--archive-root", ""]) == 0
    return zp


def test_stage_release_tampered_dll_marks_bundle_unverified(tmp_path):
    dist = tmp_path / "dist"
    zp = _sidecar_zip_with_bundle(dist, "0.1.55", "win64")
    # 篡改 _internal/libcrypto-3.dll（bundle.json 未改）→ 全量校验必须失败
    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(zp) as src, zipfile.ZipFile(tampered, "w") as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "_internal/libcrypto-3.dll":
                data = b"evil-dll"
            dst.writestr(info, data)
    dist2 = tmp_path / "dist2"
    dist2.mkdir()
    shutil.move(str(tampered), str(dist2 / zp.name))
    manifest = stage_release.stage(
        [dist2], tmp_path / "out", version="0.1.55",
        now=stage_release._dt.datetime(2026, 12, 20, tzinfo=stage_release._dt.timezone.utc))
    a = manifest["assets"][0]
    assert a["archive_name"] == "webai2api-sidecar-0.1.55-win64.zip"
    assert a["bundle_verified"] is False  # 审计：篡改 a.dll 不得仍为 True


def test_stage_release_clean_zip_still_verified(tmp_path):
    dist = tmp_path / "dist"
    _sidecar_zip_with_bundle(dist, "0.1.55", "win64")
    manifest = stage_release.stage(
        [dist], tmp_path / "out", version="0.1.55",
        now=stage_release._dt.datetime(2026, 12, 20, tzinfo=stage_release._dt.timezone.utc))
    assert manifest["assets"][0]["bundle_verified"] is True


# ── 5) workflows ─────────────────────────────────────────────────

def _load_yaml(path: Path):
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_build_release_contract_job_has_node_test_utf8_env_and_report_version():
    data = _load_yaml(ROOT / ".github" / "workflows" / "build-release.yml")
    contract = data["jobs"]["contract"]
    text = json.dumps(contract)
    # 目录形式 node --test plugin/test/ 在 Node 24 上 MODULE_NOT_FOUND（00-audit.md:288），
    # 步骤必须是 glob 形式，且实际可执行（见 test_node_test_glob_runs_green）
    js_step = next(s for s in contract["steps"] if "JS tests" in json.dumps(s))
    assert js_step["run"] == 'node --test "plugin/test/*.test.mjs"'
    assert "node --test plugin/test/" not in text
    assert contract["env"]["PYTHONUTF8"] == "1"
    assert contract["env"]["PYTHONIOENCODING"] == "utf-8"
    # Core/plugin policy is a pre-build gate, not an advisory report.
    assert "scripts/check_versions.py" in text
    version_step = next(s for s in contract["steps"] if "check_versions" in json.dumps(s))
    assert "--strict" in json.dumps(version_step)
    # doc-refs 步骤保留
    assert "scripts/check_doc_refs.py" in text
    # A4 四端模型目录一致性
    assert "scripts/check_catalog_consistency.py --check=quality,fallback" in text


def test_root_package_json_test_script_uses_node_glob_form():
    pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    assert pkg["scripts"]["test"] == 'node --test "plugin/test/*.test.mjs"'


def test_node_test_glob_form_actually_runs_green():
    """审计复核：步骤文本通过 ≠ 步骤可用。在本机 Node 上实跑 glob 命令。"""
    node = shutil.which("node")
    if not node:
        pytest.skip("本机无 node，跳过实跑")
    # Node 输出 UTF-8；Windows 默认 GBK 会让捕获线程解码失败，导致 stdout 为 None。
    r = subprocess.run([node, "--test", "plugin/test/*.test.mjs"],
                       cwd=str(ROOT), capture_output=True, text=True,
                       encoding="utf-8", timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "fail 0" in r.stdout


def test_node_test_directory_form_is_known_broken_on_node24():
    """回归护栏：目录形式在 Node 22+/24 上必须失败（证明 workflow 不能用目录形式）。"""
    node = shutil.which("node")
    if not node:
        pytest.skip("本机无 node，跳过实跑")
    ver = subprocess.run([node, "--version"], capture_output=True, text=True,
                         encoding="utf-8", timeout=30).stdout.strip()
    major = int(ver.lstrip("v").split(".")[0])
    if major < 22:
        pytest.skip(f"Node {ver} 目录形式行为不同，护栏仅针对 Node 22+（00-audit.md:288）")
    r = subprocess.run([node, "--test", "plugin/test/"],
                       cwd=str(ROOT), capture_output=True, text=True,
                       encoding="utf-8", timeout=300)
    assert r.returncode != 0
    assert "MODULE_NOT_FOUND" in (r.stdout + r.stderr) or "Cannot find module" in (r.stdout + r.stderr)


def test_build_release_tag_gate_uses_strict_versions():
    data = _load_yaml(ROOT / ".github" / "workflows" / "build-release.yml")
    build = data["jobs"]["build"]
    text = json.dumps(build)
    assert "--strict" in text and "check_versions" in text
    assert "GITHUB_REF_NAME" in text
    assert "--strict --tag $env:GITHUB_REF_NAME" in text
    assert build["needs"] == "contract"
    # Tag CI validates/builds artifacts; only locally verified bytes are published manually.
    assert data["permissions"]["contents"] == "read"
    assert "softprops/action-gh-release@" not in text
    assert "gh release" not in text
    prepared = next(step for step in build["steps"]
                    if step.get("with", {}).get("name") == "magpie-webai2api-prepared")
    assert prepared["uses"] == "actions/upload-artifact@v4"
    assert {"dist/webai2api-sidecar-*-win64.zip", "dist/release-manifest.json", "dist/*.tgz"} <= set(
        prepared["with"]["path"].splitlines())


def test_contract_golden_replay_has_node_test_utf8_env_and_doc_refs():
    data = _load_yaml(ROOT / ".github" / "workflows" / "contract-golden.yml")
    replay = data["jobs"]["contract-replay"]
    text = json.dumps(replay)
    js_step = next(s for s in replay["steps"] if "JS tests" in json.dumps(s))
    assert js_step["run"] == 'node --test "plugin/test/*.test.mjs"'
    assert "node --test plugin/test/" not in text
    assert replay["env"]["PYTHONUTF8"] == "1"
    assert replay["env"]["PYTHONIOENCODING"] == "utf-8"
    assert "scripts/check_doc_refs.py" in text
    assert "scripts/check_catalog_consistency.py --check=quality,fallback" in text
    # Version policy must gate the contract job too.
    version_step = next(s for s in replay["steps"] if "check_versions" in json.dumps(s))
    assert "--strict" in json.dumps(version_step)


# ── 6) proxy：非法 egress 显式失败 ───────────────────────────────

@pytest.mark.parametrize("backend", ["win32", "darwin", "linux"])
def test_proxy_args_illegal_egress_raises(monkeypatch, backend):
    monkeypatch.setenv("WAPI_PLATFORM_BACKEND", backend)
    for bad in ("bogus", "SYSTEM-", "direct2", " socks5 ", "http"):
        with pytest.raises(proxy.EgressUnsupported):
            proxy.proxy_args(bad, "http://127.0.0.1:7890")


def test_proxy_args_illegal_egress_not_normalized_to_system(monkeypatch):
    """回归：非法字符串不得被归一到 system 后静默返回空。"""
    monkeypatch.setenv("WAPI_PLATFORM_BACKEND", "linux")
    with pytest.raises(proxy.EgressUnsupported):
        proxy.proxy_args("not-a-mode")
    # 合法 system 仍返回空；大小写/空白归一是允许的
    assert proxy.proxy_args("system") == ""
    assert proxy.proxy_args(" SYSTEM ") == ""


# ── 7) paths.log_dir / app_support_dir + logging 跟随 ────────────

def test_paths_log_dir_and_app_support_dir_exist():
    assert callable(platform_paths.log_dir)
    assert callable(platform_paths.app_support_dir)


def test_paths_wapi_data_dir_takes_priority(monkeypatch, tmp_path):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "custom-data"))
    assert platform_paths.app_support_dir() == tmp_path / "custom-data"
    assert platform_paths.log_dir() == tmp_path / "custom-data" / "logs"
    # logging.log_dir() 跟随 paths
    assert platform_logging.log_dir() == tmp_path / "custom-data" / "logs"


def test_paths_darwin_layout(monkeypatch, tmp_path):
    monkeypatch.delenv("WAPI_DATA_DIR", raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os.path, "expanduser", lambda p: str(tmp_path))
    assert platform_paths.log_dir().as_posix().endswith("Library/Logs/webai2api")
    assert platform_paths.app_support_dir().as_posix().endswith(
        "Library/Application Support/webai2api")


def test_paths_win32_layout(monkeypatch, tmp_path):
    monkeypatch.delenv("WAPI_DATA_DIR", raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert platform_paths.app_support_dir() == tmp_path / "webai2api"
    assert platform_paths.log_dir() == tmp_path / "webai2api" / "logs"


def test_paths_linux_layout(monkeypatch, tmp_path):
    monkeypatch.delenv("WAPI_DATA_DIR", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(os.path, "expanduser", lambda p: str(tmp_path))
    assert platform_paths.app_support_dir() == tmp_path / ".local" / "share" / "webai2api"
    assert platform_paths.log_dir() == (
        tmp_path / ".local" / "share" / "webai2api" / "logs")


def test_platform_init_docstring_lists_all_modules():
    import webai2api.platform as pkg

    doc = pkg.__doc__ or ""
    for mod in ("capabilities", "secrets", "paths", "proxy", "browser", "procs",
                "logging", "notify", "tray", "autostart", "single_instance"):
        assert mod in doc, f"platform/__init__ docstring 缺 {mod}"


# ── 8) 唯一项目说明书 ────────────────────────────────────────────

def test_project_manual_registers_required_items():
    manual = (ROOT / "docs" / "项目说明书.md").read_text(encoding="utf-8")
    for marker in ("0.3.0", "0.5.0", "FAILURE_ORDER", "catalog/rules.json", "WAPI_CATALOG_RULES_ENABLED"):
        assert marker in manual, f"项目说明书.md 缺 {marker}"
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "docs/项目说明书.md" in agents
