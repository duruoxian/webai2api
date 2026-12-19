"""internal_token 的三条来源：环境变量 → data/internal-token → 新生成。

回归用例（2026-12-19）：窗口版 exe 在 headless 缺令牌时会弹 traceback；
修复后两个入口（run.py / __main__.py）统一走 internal_token.resolve。
"""
from __future__ import annotations

import webai2api.internal_token as it


def test_env_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("WAPI_INTERNAL_TOKEN", "from-env")
    monkeypatch.setattr(it, "user_data_dir", lambda: tmp_path)
    assert it.resolve() == "from-env"
    assert not (tmp_path / "internal-token").exists()


def test_reuses_file(monkeypatch, tmp_path):
    monkeypatch.delenv("WAPI_INTERNAL_TOKEN", raising=False)
    monkeypatch.setattr(it, "user_data_dir", lambda: tmp_path)
    (tmp_path / "internal-token").write_text("from-file", encoding="utf-8")
    assert it.resolve() == "from-file"


def test_generates_and_persists(monkeypatch, tmp_path):
    monkeypatch.delenv("WAPI_INTERNAL_TOKEN", raising=False)
    monkeypatch.setattr(it, "user_data_dir", lambda: tmp_path / "nested")
    token = it.resolve()
    assert len(token) >= 16
    written = (tmp_path / "nested" / "internal-token").read_text(encoding="utf-8").strip()
    assert written == token
    # 第二次调用沿用同一令牌
    assert it.resolve() == token


def test_blank_file_regenerates(monkeypatch, tmp_path):
    monkeypatch.delenv("WAPI_INTERNAL_TOKEN", raising=False)
    monkeypatch.setattr(it, "user_data_dir", lambda: tmp_path)
    (tmp_path / "internal-token").write_text("   \n", encoding="utf-8")
    token = it.resolve()
    assert token.strip()
    assert (tmp_path / "internal-token").read_text(encoding="utf-8").strip() == token