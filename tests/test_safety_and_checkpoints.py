from __future__ import annotations

from datetime import datetime
from pathlib import Path

from agent.checkpoints import ShadowGitManager
from agent.presistence import PresistenceManager, SessionSnapshot
from client.response import TokenUsage
from config.config import ApprovalPolicy, Config
from hooks.hooks_system import HookSystem
from saftey.approval import ApprovalContext, ApprovalDecision, ApprovalManager
from tool.base import ConfirmationResponse, ToolConfirmation
from tool.register import create_default_registry


async def test_approval_policies(tmp_workspace: Path) -> None:
    am = ApprovalManager(ApprovalPolicy.ON_REQUEST, tmp_workspace)

    assert await am.check_approval(ApprovalContext("read_file", {}, False, [])) == ApprovalDecision.APPROVED
    assert await am.check_approval(ApprovalContext("shell", {}, True, [], command="ls -la")) == ApprovalDecision.APPROVED
    assert await am.check_approval(ApprovalContext("shell", {}, True, [], command="python script.py")) == ApprovalDecision.NEEDS_CONFIRMATION
    assert await am.check_approval(ApprovalContext("shell", {}, True, [], command="rm -rf /")) == ApprovalDecision.REJECTED

    outside = tmp_workspace.parent / "outside.txt"
    assert await am.check_approval(ApprovalContext("write_file", {}, True, [outside])) == ApprovalDecision.NEEDS_CONFIRMATION

    am.approval_policy = ApprovalPolicy.NEVER
    assert await am.check_approval(ApprovalContext("write_file", {}, True, [outside])) == ApprovalDecision.REJECTED
    assert await am.check_approval(ApprovalContext("shell", {}, True, [], command="python script.py")) == ApprovalDecision.REJECTED

    am.approval_policy = ApprovalPolicy.YOLO
    assert await am.check_approval(ApprovalContext("shell", {}, True, [], command="rm -rf /")) == ApprovalDecision.APPROVED


async def test_confirmation_feedback_flows_through_registry(tmp_workspace: Path) -> None:
    cfg = Config(cwd=tmp_workspace, hooks_enabled=False, approval_policy=ApprovalPolicy.ON_REQUEST)
    reg = create_default_registry(cfg)
    hooks = HookSystem(cfg)
    am = ApprovalManager(
        ApprovalPolicy.ON_REQUEST,
        tmp_workspace,
        confirmation_callback=lambda c: ConfirmationResponse(approved=False, reason="Use pathlib instead"),
    )

    res = await reg.invoke("shell", {"command": "python --version"}, tmp_workspace, hooks, am)
    assert not res.success
    assert "Use pathlib instead" in (res.error or "")


async def test_shadow_git_snapshot_and_restore(tmp_workspace: Path, data_dir: Path) -> None:
    (tmp_workspace / "app.py").write_text("v = 1\n", encoding="utf-8")
    (tmp_workspace / ".env").write_text("API_KEY=secret123\n", encoding="utf-8")

    sg = ShadowGitManager(tmp_workspace)
    sha = await sg.create_snapshot("snap-1")
    assert sha is not None

    # Mutate tracked file and add a new untracked file
    (tmp_workspace / "app.py").write_text("v = 999\n", encoding="utf-8")
    (tmp_workspace / "created.py").write_text("temp = 1\n", encoding="utf-8")

    ok, msg = await sg.restore_snapshot(sha)
    assert ok, msg
    assert (tmp_workspace / "app.py").read_text(encoding="utf-8") == "v = 1\n"
    assert not (tmp_workspace / "created.py").exists()
    assert (tmp_workspace / ".env").read_text(encoding="utf-8") == "API_KEY=secret123\n"


def test_persistence_sessions_and_named_checkpoints(data_dir: Path) -> None:
    pm = PresistenceManager()
    now = datetime.now()
    snap = SessionSnapshot(
        session_id="sess-1",
        created_at=now,
        updated_at=now,
        turn_count=3,
        messages=[{"role": "user", "content": "hi"}],
        total_usage=TokenUsage(10, 5, 15, 2),
        git_commit_sha="deadbeef",
    )

    pm.save_session(snap)
    loaded = pm.load_session("sess-1")
    assert loaded is not None
    assert loaded.turn_count == 3
    assert loaded.total_usage.total_tokens == 15
    assert loaded.git_commit_sha == "deadbeef"
    assert len(pm.list_session()) == 1

    cp_id = pm.save_checkpoint(snap, name="before refactor")
    assert cp_id.startswith("before_refactor_")
    cp_loaded = pm.load_checkpoint(cp_id)
    assert cp_loaded is not None and cp_loaded.git_commit_sha == "deadbeef"
    cps = pm.list_checkpoints()
    assert len(cps) == 1 and cps[0]["has_file_snapshot"] is True
