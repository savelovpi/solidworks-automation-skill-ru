"""Check Mcp discovery quality regression."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp-server"))

import policy  # noqa: E402
from approval import ApprovalLedger  # noqa: E402
from gate import ToolGate  # noqa: E402

DOCUMENT = json.loads((ROOT / "tests" / "evals" / "mcp_discovery_queries.json")
                      .read_text(encoding="utf-8"))
EXPECTED = [case for case in DOCUMENT["cases"] if "expect" in case]
NO_MATCH = list(DOCUMENT["no_match"])

TOP5_THRESHOLD = 0.95
SIZE_REDUCTION_THRESHOLD = 0.90


def _gate(tmp_path: Path, mode: str) -> ToolGate:
    import server

    return ToolGate(server._gate._manager, mode=mode, approval_mode="auto",
                    ledger=ApprovalLedger(tmp_path / mode))


def _payload_bytes(gate: ToolGate) -> int:
    """Payload bytes."""
    payload = []
    for tool in gate.list_tools():
        data = tool.model_dump(exclude_none=True)
        item = {key: data[key] for key in ("name", "title", "description", "annotations")
                if key in data}
        if "parameters" in data:
            item["inputSchema"] = data["parameters"]
        payload.append(item)
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def test_eval_set_is_meaningful():
    assert len(EXPECTED) >= 60
    assert len(NO_MATCH) >= 5
    import server

    catalog = server._gate.catalog()
    for case in EXPECTED:
        assert catalog.describe(case["expect"]) is not None, case["expect"]


def test_top5_recall_and_no_match_precision(tmp_path):
    import server

    catalog = server._gate.catalog()
    misses: list[str] = []
    top1 = 0
    for case in EXPECTED:
        names = [item["name"] for item in catalog.search(case["query"], 5)]
        if case["expect"] not in names:
            misses.append(f"{case['id']}: {case['query']!r} -> {names}")
        elif names[0] == case["expect"]:
            top1 += 1

    leaks = [f"{query!r} -> {[item['name'] for item in catalog.search(query, 5)]}"
             for query in NO_MATCH if catalog.search(query, 5)]

    recall = (len(EXPECTED) - len(misses)) / len(EXPECTED)
    assert recall >= TOP5_THRESHOLD, (
        f"top-5 {recall:.1%}, top-1 {top1 / len(EXPECTED):.1%}. Misses\n" + "\n".join(misses))
    assert not leaks, "Irrelevant query returned results:\n" + "\n".join(leaks)


def test_search_results_carry_effect_from_policy(tmp_path):
    gate = _gate(tmp_path, "search")
    results = gate.search("check assembly interference", 5)
    assert results[0]["name"] == "solidworks_interference_check"
    assert results[0]["effect"] == policy.Effect.READ.value
    write = next(item for item in gate.search("save document", 5) if item["name"] == "solidworks_save_document")
    assert write["effect"] == policy.Effect.WRITE.value


@pytest.mark.parametrize("query", ["what is the SOLIDWORKS version", "SolidWorks version"])
def test_version_query_finds_connection_tool_first(tmp_path, query):
    catalog = _gate(tmp_path, "search").catalog()
    results = catalog.search(query, 5)
    assert results and results[0]["name"] == "solidworks_connect"


def test_discovery_mode_cuts_initial_tool_list_size(tmp_path):
    full = _gate(tmp_path, "full")
    search = _gate(tmp_path, "search")
    full_bytes = _payload_bytes(full)
    search_bytes = _payload_bytes(search)
    reduction = 1 - search_bytes / full_bytes
    assert reduction >= SIZE_REDUCTION_THRESHOLD, (
        f"full={full_bytes}B ({len(full.list_tools())} tools), "
        f"search={search_bytes}B ({len(search.list_tools())} entries), reduction {reduction:.1%}")
