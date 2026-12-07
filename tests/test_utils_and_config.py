from __future__ import annotations

from pathlib import Path

import pytest

from config.config import ApprovalPolicy, Config, MCPServerConfig
from config.loader import _merge_dicts, load_config
from utils.errors import AgentError, ConfigError
from utils.paths import display_path_rel_to_cwd, ensure_parent_directory, is_binary_file, resolve_path
from utils.text import count_tokens, estimate_tokens, truncate_text


def test_agent_and_config_errors() -> None:
    err = AgentError("boom", details={"step": 1}, cause=ValueError("bad"))
    text = str(err)
    assert "boom" in text
    assert "step=1" in text
    assert "caused by: bad" in text
    assert err.to_dict()["type"] == "AgentError"

    cfg_err = ConfigError("invalid", config_key="model", config_file="config.toml")
    assert "model" in str(cfg_err)
    assert "config.toml" in str(cfg_err)


def test_path_utilities(tmp_path: Path) -> None:
    assert resolve_path(tmp_path, None) == tmp_path.resolve()
    assert resolve_path(tmp_path, "sub/file.py") == (tmp_path / "sub/file.py").resolve()

    nested = tmp_path / "a/b/c.txt"
    ensure_parent_directory(nested)
    assert nested.parent.is_dir()

    assert display_path_rel_to_cwd(str(tmp_path / "src/app.py"), tmp_path) == str(Path("src/app.py"))

    text_file = tmp_path / "hello.txt"
    text_file.write_text("hello world\n", encoding="utf-8")
    assert not is_binary_file(text_file)

    bin_file = tmp_path / "img.bin"
    bin_file.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
    assert is_binary_file(bin_file)


def test_text_utilities() -> None:
    assert estimate_tokens("") == 1
    tokens = count_tokens("def hello(): return 42", "gpt-4")
    assert tokens > 0

    sample = "\n".join(f"line {i}" for i in range(50))
    truncated = truncate_text(sample, "gpt-4", 20)
    assert truncated.endswith("[truncated]")
    assert len(truncated) < len(sample)

    tiny = truncate_text("a\nb\nc", "gpt-4", 1)
    assert tiny == "... [truncated]"


def test_config_properties_and_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = Config(cwd=tmp_path)
    cfg.model_name = "custom-model"
    assert cfg.model.name == "custom-model"

    cfg.temperature = 0.25
    assert cfg.model.temperature == 0.25

    cfg.approval = ApprovalPolicy.AUTO_EDIT
    assert cfg.approval_policy == ApprovalPolicy.AUTO_EDIT

    dumped = cfg.to_dict()
    reloaded = Config(**dumped)
    assert reloaded.model_name == "custom-model"
    assert reloaded.temperature == 0.25
    assert reloaded.context_window == cfg.context_window

    monkeypatch.delenv("API_KEY", raising=False)
    errors = cfg.validate()
    assert any("API Key" in e for e in errors)


def test_mcp_server_config_validation() -> None:
    with pytest.raises(ValueError):
        MCPServerConfig()
    with pytest.raises(ValueError):
        MCPServerConfig(command="npx", url="http://localhost:8000")
    valid = MCPServerConfig(command="npx", args=["-y", "server"])
    assert valid.command == "npx"


def test_merge_dicts_and_load_config(tmp_path: Path) -> None:
    merged = _merge_dicts({"a": {"x": 1, "y": 2}, "b": 1}, {"a": {"y": 9}, "c": 3})
    assert merged == {"a": {"x": 1, "y": 9}, "b": 1, "c": 3}

    agent_dir = tmp_path / ".ai-agent"
    agent_dir.mkdir()
    (agent_dir / "config.toml").write_text('[model]\nname = "toml-model"\ntemperature = 0.3\n', encoding="utf-8")
    (tmp_path / "AGENT.MD").write_text("Always write tests.", encoding="utf-8")

    cfg = load_config(tmp_path)
    assert cfg.model_name == "toml-model"
    assert cfg.temperature == 0.3
    assert cfg.devloper_instructions == "Always write tests."
