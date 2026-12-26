"""Offline checks for desktop packaging and maintenance lock coordination."""
from pathlib import Path

import pytest

from scripts.desktop_update import UpdateError, idle
from webai2api.platform.single_instance import _try_lock


def test_update_and_startup_share_nonempty_lock(tmp_path):
    path = tmp_path / "data/webai2api.lock"
    path.parent.mkdir()
    path.write_bytes(b"legacy contents")
    (tmp_path / "webai2api.exe").write_bytes(b"inert")
    handle, ok = _try_lock(path)
    assert ok
    try:
        with pytest.raises(UpdateError), idle(tmp_path):
            pytest.fail("updater entered an active installation")
    finally:
        handle.close()
    with idle(tmp_path):
        assert _try_lock(path) == (None, False)
    assert path.read_bytes() == b"legacy contents"


def test_ci_desktop_manifest_follows_signing_and_stays_out_of_sidecar():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/build-release.yml").read_text(encoding="utf-8")
    before, desktop = workflow.split("- name: Prepare desktop from final signed-or-unsigned archive")
    desktop, sidecar = desktop.split("- name: Prepare complete sidecar")
    assert 'Copy-Item "signed/*-win64.zip" "$env:DIST/webai2api-win64.zip"' in before
    assert "update-desktop.cmd" not in before + sidecar
    assert "desktop-final" not in sidecar and "sidecar-final" not in desktop
    assert "Expand-Archive -LiteralPath dist/webai2api-win64.zip -DestinationPath dist/desktop-final" in desktop
    steps = [
        "Copy-Item scripts/update-desktop.cmd dist/desktop-final/webai2api/update-desktop.cmd",
        "gen_bundle.py --dir dist/desktop-final/webai2api --archive-root webai2api",
        "make_archive('dist/desktop-final/webai2api-win64', 'zip', 'dist/desktop-final', 'webai2api')",
        "gen_bundle.py --zip dist/desktop-final/webai2api-win64.zip --verify",
        "path: dist/desktop-final/webai2api-win64.zip",
    ]
    positions = [desktop.index(command) for command in steps]
    assert positions == sorted(positions)
    assert "ZipFile('dist/webai2api-win64.zip').extractall('dist/sidecar-final')" in sidecar
    assert "gen_bundle.py --dir dist/sidecar-final/webai2api\n" in sidecar
