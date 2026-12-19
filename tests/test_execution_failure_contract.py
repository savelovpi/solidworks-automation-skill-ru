"""Check Execution failure contract regression."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "mcp-server"))
from core.execution import execute_with_core, normalize_tool_payload


@pytest.mark.parametrize("payload", [
    {"status": "ok", "feature_created": False},
    {"status": "ok", "saved": False},
    {"status": "ok", "rebuild_ok": False},
    {"success": False}, {"status": "error"}, None, False,
])
def test_failed_tool_cannot_complete_even_if_reviewer_passes(payload):
    """Check Failed tool cannot complete even if reviewer passes."""
    result = execute_with_core(handler=lambda _: payload, run_id="failed",
        requires_review=True, reviewer_result={"status": "pass"})
    assert result.execution_result.success is False
    assert result.run_context.status.value == "failed"


@pytest.mark.parametrize("review", [
    {"status": "warning"}, {"status": "review_required"},
    {"status": "pass", "manual_review_required": True},
    {"status": "pass", "checks": [{"status": "fail", "required": True}]},
])
def test_review_not_approved_cannot_complete(review):
    """Check Review not approved cannot complete."""
    result = execute_with_core(handler=lambda _: {"status": "ok"}, run_id="review",
        requires_review=True, reviewer_result=review)
    assert result.run_context.status.value != "completed"


def test_dry_run_and_optional_unsaved_result_keep_compatibility():
    """Check Dry run and optional unsaved result keep compatibility."""
    payload = {"status": "ok", "dry_run": True, "feature_created": False, "saved": None}
    assert normalize_tool_payload(payload) == payload


def test_handler_manual_review_cannot_be_bypassed_by_caller():
    """Check Handler manual review cannot be bypassed by caller."""
    result = execute_with_core(handler=lambda _: {"status": "review_required", "manualReviewRequired": True},
        run_id="manual", reviewer_result={"status": "pass"})
    assert result.run_context.status.value == "blocked"


def test_registry_review_cannot_be_disabled_by_caller():
    """Check Registry review cannot be disabled by caller."""
    result = execute_with_core(handler=lambda _: {"status": "ok"}, run_id="registry",
        operation_id="solidworks_standard_automation", requires_review=False)
    assert result.run_context.status.value == "blocked"


def test_invalid_boolean_is_unverified_instead_of_truthy():
    assert normalize_tool_payload({"status": "ok", "success": "false"})["status"] == "blocked"


def test_mcp_json_and_markdown_expose_failure():
    """Check Mcp json and markdown expose failure."""
    import server
    raw = {"status": "ok", "feature_created": False}
    assert json.loads(server._result(raw, server.ResponseFormat.JSON))["status"] == "error"
    assert server._result(raw, server.ResponseFormat.MARKDOWN).startswith("# error")
