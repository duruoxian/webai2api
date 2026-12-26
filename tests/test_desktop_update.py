"""Small synthetic packages only. No live installation or process required."""
import json
import os
from pathlib import Path

import pytest

from scripts import desktop_update as u


def files(folder):
    return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


@pytest.fixture
def packages(tmp_path):
    source, target = tmp_path / "新版 提取", tmp_path / "旧版"
    for folder, marker in ((source, b"new"), (target, b"old")):
        index = folder / "_internal/webai2api/web/index.html"
        index.parent.mkdir(parents=True)
        index.write_bytes(marker)
        for name in u.PARTS:
            if name not in (u.RUNTIME, u.MANIFEST):
                (folder / name).write_bytes(marker)
    bundle = u.build_bundle_from_dir(source, archive_root=u.ROOT)
    (source / u.MANIFEST).write_text(json.dumps(bundle), encoding="utf-8")
    (target / u.MANIFEST).write_text("{}", encoding="utf-8")
    (target / "data").mkdir()
    for f in ("data/test.dat", "data/webai2api.lock", "custom.txt", "app.log", "_internal/old.dll"):
        (target / f).write_bytes(b"preserve me")
    return source, target


def test_update_desktop(packages):
    source, target = packages
    before = files(target)
    backup = u.install(source, target)
    assert backup.parent == target
    for path, data in before.items():
        assert ((backup if path.parts[0] in u.PARTS else target) / path).read_bytes() == data
    for path, data in files(source).items():
        assert (target / path).read_bytes() == data
    assert not (target / "_internal/old.dll").exists()


@pytest.mark.parametrize("case", ["self", "nested", "sidecar", "missing", "tamper", "extra", "flat", "busy"])
def test_refuse_unsafe_desktop_update(packages, case):
    source, target = packages
    if case == "self":
        target = source
    elif case == "nested":
        source = source.rename(target / "new")
    elif case == "sidecar":
        target = target.rename(target.parent / "sidecar")
    elif case == "missing":
        (source / "使用说明.txt").unlink()
    elif case == "tamper":
        (source / "_internal/webai2api/web/index.html").write_bytes(b"bad")
    elif case == "extra":
        (source / "surprise").touch()
    elif case == "flat":
        (target / u.MANIFEST).write_text('{"archive_root":""}')
    before = files(target)
    if case == "busy":
        with u.idle(target), pytest.raises(u.UpdateError):
            u.install(source, target)
    else:
        with pytest.raises(u.UpdateError):
            u.install(source, target)
    assert files(target) == before


@pytest.mark.parametrize("failed", range(1, 11))
def test_desktop_rollback(packages, failed, monkeypatch):
    source, target = packages
    previous = files(target)
    original = u.move
    count = 0

    def fail_once(src, dest):
        nonlocal count
        count += 1
        if count == failed:
            raise PermissionError()
        original(src, dest)

    monkeypatch.setattr(u, "move", fail_once)
    with pytest.raises(u.UpdateError, match="已恢复"):
        u.install(source, target)
    assert files(target) == previous


@pytest.mark.skipif(os.name != "nt", reason="Windows picker")
def test_picker_cancel(monkeypatch):
    import ctypes

    def cancel(p):
        assert p._obj.size == (152 if ctypes.sizeof(ctypes.c_void_p) == 8 else 88)
        return 0

    monkeypatch.setattr(ctypes.windll.comdlg32, "GetOpenFileNameW", cancel)
    monkeypatch.setattr(ctypes.windll.comdlg32, "CommDlgExtendedError", lambda: 0)
    assert u.choose() is None
