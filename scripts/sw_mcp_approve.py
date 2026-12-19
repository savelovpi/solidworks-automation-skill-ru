"""Review a pending SOLIDWORKS MCP request from a trusted local terminal.

    python scripts/sw_mcp_approve.py list
    python scripts/sw_mcp_approve.py approve 1a2b3c4d
    python scripts/sw_mcp_approve.py deny 1a2b3c4d

No tool argument can grant approval. A TTY guards against accidental piping
but cannot protect against other processes running as the same OS user.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp-server"))

from approval import ApprovalError, ApprovalLedger, default_root  # noqa: E402


def _format_time(timestamp: float | None) -> str:
    if not timestamp:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(timestamp))


def _show_list(ledger: ApprovalLedger) -> int:
    print(f"Ledger directory: {ledger.root}")
    pending = ledger.pending()
    if pending:
        print("\nPending:")
        for item in pending:
            remaining = max(0, int(item["expires_at"] - time.time()) // 60)
            print(f"  [{item['id']}] {item['tool']} ({item['effect']}, {remaining} minutes left)")
            print(f"        Arguments: {item['summary'][:300]}")
            if item.get("targets"):
                print(f"        Targets: {', '.join(item['targets'])}")
    else:
        print("\nNo pending requests.")

    decisions = ledger.decisions(5)
    if decisions:
        print("\nRecent decisions:")
        for item in decisions:
            print(f"  [{item['id']}] {item['status']} {item['tool']} @ {_format_time(item.get('decided_at'))}")
    return 0


def _confirm(prompt: str) -> bool:
    """Require an interactive answer."""
    if not sys.stdin.isatty():
        print("Refused. Review requests from an interactive terminal.", file=sys.stderr)
        return False
    try:
        answer = input(f"{prompt} Type yes to confirm: ")
    except (EOFError, KeyboardInterrupt):
        # The Windows NUL device can also report itself as a TTY.
        print("\nRefused. No confirmation received.", file=sys.stderr)
        return False
    return answer.strip().lower() == "yes"


def _show_request(ledger: ApprovalLedger, request_id: str) -> dict:
    record = ledger.request_record(request_id)
    print(f"Tool: {record['tool']}  Effect: {record['effect']}  Request: {request_id}")
    if record.get("effect") == "disclose":
        print("The MCP client can forward this file content to an AI service.")
    print(f"Arguments: {record.get('summary', '[removed after decision]')}")
    if record.get("targets"):
        print(f"Targets: {', '.join(record['targets'])}")
    return record


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Review SOLIDWORKS MCP edits and file disclosures")
    parser.add_argument("--dir", default=None, help="Ledger directory (defaults to SW_MCP_APPROVAL_DIR)")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("list", help="List pending requests and recent decisions")

    approve = sub.add_parser("approve", help="Approve a pending request")
    approve.add_argument("request_id")
    approve.add_argument("--ttl", type=int, default=None, help="Approval lifetime in seconds")

    deny = sub.add_parser("deny", help="Deny a pending request")
    deny.add_argument("request_id")

    args = parser.parse_args(argv)
    ledger = ApprovalLedger(args.dir or default_root())
    command = args.command or "list"

    try:
        if command == "list":
            return _show_list(ledger)
        if command == "approve":
            record = _show_request(ledger, args.request_id)
            if not _confirm(f"Approve this call to {record['tool']}?"):
                return 1
            grant = ledger.approve(args.request_id, args.ttl, expected_record=record)
            print(f"Approved once until {_format_time(grant['expires_at'])}.")
            return 0
        if command == "deny":
            _show_request(ledger, args.request_id)
            if not _confirm("Deny this call?"):
                return 1
            ledger.deny(args.request_id)
            print("Denied.")
            return 0
    except ApprovalError as exc:
        print(f"Failed: {exc}", file=sys.stderr)
        return 1
    parser.error(f"Unknown command: {command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
