from __future__ import annotations

from pathlib import Path
from unittest.mock import patch
import pytest

from config.config import ApprovalPolicy, Config


@pytest.fixture
def tmp_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "workspace"
    ws.mkdir()
    return ws


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "app_data"
    d.mkdir()
    monkeypatch.setattr("agent.checkpoints.get_data_dir", lambda: d)
    monkeypatch.setattr("agent.presistence.get_data_dir", lambda: d)
    monkeypatch.setattr("agent.session.get_data_dir", lambda: d)
    monkeypatch.setattr("tool.builtin.memory.get_data_dir", lambda: d)
    return d


@pytest.fixture
def test_config(tmp_workspace: Path) -> Config:
    return Config(
        cwd=tmp_workspace,
        hooks_enabled=False,
        approval_policy=ApprovalPolicy.YOLO,
    )
