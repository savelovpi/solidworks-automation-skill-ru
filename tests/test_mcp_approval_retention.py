"""Offline retention, redaction and exact-request disclosure checks."""

from contextlib import contextmanager
import json
from pathlib import Path
import stat
import sys
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))
import approval


TOOL = "solidworks_save_document"
ARGS = {"params": {"path": "private-part.sldprt", "note": "draft dimensions"}}
THREE_DAYS = 72 * 60 * 60


@pytest.fixture
def clock(monkeypatch):
    state = SimpleNamespace(now=1_800_000_000)
    monkeypatch.setattr(approval, "time", SimpleNamespace(
        time=lambda: state.now, monotonic=time.monotonic, sleep=time.sleep,
    ))
    return state


def test_request_lifetime_and_redaction(tmp_path, clock):
    ledger = approval.ApprovalLedger(tmp_path)
    pending = ledger.request(TOOL, ARGS, "write")
    assert pending["targets"] == ["private-part.sldprt"]
    assert json.loads(ledger.pending()[0]["summary"]) == ARGS
    clock.now += 20
    denied = ledger.request(TOOL, {"params": {"path": "denied.sldprt"}}, "write")
    ledger.deny(denied["id"])
    denied_path = ledger.requests_dir / f"{denied['id']}.json"
    assert "denied.sldprt" not in denied_path.read_text(encoding="utf-8")
    assert ledger.decisions()[0]["status"] == "denied"
    clock.now = pending["expires_at"]
    assert ledger.pending() == []
    expired = ledger.request_record(pending["id"])
    assert expired["status"] == "expired"
    assert "private-part" not in json.dumps(expired) and "draft dimensions" not in json.dumps(expired)
    with pytest.raises(approval.ApprovalError, match="expired"):
        ledger.approve(pending["id"])
    clock.now = denied["created_at"] + THREE_DAYS - 1
    assert len(ledger.decisions()) == 1
    clock.now += 1
    assert ledger.decisions() == []
    assert not denied_path.exists()
    assert ledger.request_record(pending["id"])["status"] == "expired"
    clock.now = pending["expires_at"] + THREE_DAYS
    with pytest.raises(approval.ApprovalError, match="Missing"):
        ledger.request_record(pending["id"])
    assert not list(ledger.requests_dir.iterdir())
    assert not (tmp_path / "secret.key").exists()


@pytest.mark.parametrize("used", [False, True])
def test_one_time_grants_retained_after_use_or_expiry(tmp_path, clock, used):
    ledger = approval.ApprovalLedger(tmp_path)
    request = ledger.request(TOOL, ARGS, "write", subject="session-a")
    clock.now += 5
    grant = ledger.approve(request["id"])
    assert grant["issued_at"] == clock.now
    key = (tmp_path / "secret.key").read_bytes()
    path = ledger.grants_dir / f"{request['id']}.json"
    assert ledger.decisions()[0]["status"] == "approved"
    for record in (path, ledger.requests_dir / path.name):
        assert "private-part" not in record.read_text(encoding="utf-8")
        assert "draft dimensions" not in record.read_text(encoding="utf-8")
    if used:
        clock.now += 20
        terminal = ledger.consume(TOOL, ARGS, subject="session-a")["used_at"]
    else:
        terminal = grant["expires_at"]
        clock.now = terminal
    assert ledger.consume(TOOL, ARGS, subject="session-a") is None
    clock.now = grant["issued_at"] + THREE_DAYS
    assert ledger.decisions() == []
    clock.now = terminal + THREE_DAYS - 1
    assert approval.ApprovalLedger(tmp_path).pending() == []
    assert path.is_file()
    clock.now += 1
    approval.ApprovalLedger(tmp_path)
    assert not path.exists()
    assert (tmp_path / "secret.key").read_bytes() == key


def test_maintenance_reclaims_capacity_without_removing_an_active_grant(tmp_path, clock, monkeypatch):
    monkeypatch.setattr(approval, "MAX_APPROVAL_REQUEST_RECORDS", 1)
    monkeypatch.setattr(approval, "MAX_APPROVAL_GRANT_RECORDS", 1)
    ledger = approval.ApprovalLedger(tmp_path)
    request = ledger.request(TOOL, ARGS, "write")
    ledger.approve(request["id"], ttl_seconds=THREE_DAYS + 300)
    clock.now += THREE_DAYS
    fresh = ledger.request(TOOL, {"n": 2}, "write")
    with pytest.raises(approval.ApprovalError, match="Grant limit reached"):
        ledger.approve(fresh["id"])
    assert ledger.consume(TOOL, ARGS)["id"] == request["id"]
    clock.now = fresh["expires_at"] + THREE_DAYS
    fresh = ledger.request(TOOL, {"n": 3}, "write")
    assert ledger.approve(fresh["id"])["id"] == fresh["id"]


def test_existing_signed_grants_and_decisions_drop_stored_arguments(tmp_path, clock):
    ledger = approval.ApprovalLedger(tmp_path)
    pending = ledger.request(TOOL, ARGS, "write")
    request_path = ledger.requests_dir / f"{pending['id']}.json"
    legacy = dict(pending, decided_at=clock.now, status="approved")
    ledger._write(request_path, legacy)
    ledger._issue({
        "kind": "call", "tool": TOOL, "id": pending["id"], "subject": None,
        "digest": pending["digest"], "targets": pending["targets"],
        "expires_at": clock.now + 15, "max_uses": 1, "used": 0,
    })
    key = (tmp_path / "secret.key").read_bytes()
    reopened = approval.ApprovalLedger(tmp_path)
    assert "private-part" not in request_path.read_text(encoding="utf-8")
    grant_path = ledger.grants_dir / request_path.name
    assert "private-part" not in grant_path.read_text(encoding="utf-8")
    assert reopened.consume(TOOL, ARGS)["id"] == pending["id"]
    assert (tmp_path / "secret.key").read_bytes() == key


def test_only_valid_owned_records_are_eligible_for_cleanup(tmp_path, clock):
    ledger = approval.ApprovalLedger(tmp_path)
    request = ledger.request(TOOL, ARGS, "write")
    signed = ledger.approve(request["id"])
    records = {
        ledger.requests_dir / "foreign.json": request,
        ledger.requests_dir / "00000001.json": dict(request, id="00000002"),
        ledger.requests_dir / "00000002.json": dict(request, id="00000002", kind="other"),
        ledger.requests_dir / "00000003.json": dict(request, id="00000003", expires_at="invalid"),
        ledger.requests_dir / "00000004.json": dict(request, id="00000004", digest="0" * 64),
        ledger.requests_dir / "00000005.json": ["unrelated"],
        ledger.requests_dir / "00000006.tmp": request,
        ledger.grants_dir / "00000007.json": dict(signed, id="00000007"),
        ledger.grants_dir / "00000008.json": dict(signed, id="00000008", kind="scope"),
        ledger.grants_dir / "00000009.json": dict(signed, id="00000009", signature="broken"),
    }
    for path, data in records.items():
        path.write_text(json.dumps(data), encoding="utf-8")
    malformed = ledger.requests_dir / "0000000a.json"
    malformed.write_bytes(b"{")
    before = {path: path.read_bytes() for path in [*records, malformed, tmp_path / "secret.key"]}
    clock.now += 4 * THREE_DAYS
    assert ledger.pending() == []
    assert ledger.decisions() == []
    assert ledger.consume(TOOL, ARGS) is None
    assert all(path.read_bytes() == original for path, original in before.items())


@pytest.mark.parametrize("attributes", [
    {"st_mode": stat.S_IFLNK},
    {"st_mode": stat.S_IFREG, "st_nlink": 2},
    {"st_mode": stat.S_IFREG, "st_file_attributes": stat.FILE_ATTRIBUTE_REPARSE_POINT},
])
def test_cleanup_skips_links_even_on_restricted_hosts(tmp_path, clock, monkeypatch, attributes):
    ledger = approval.ApprovalLedger(tmp_path)
    pending = ledger.request(TOOL, ARGS, "write")
    path = ledger.requests_dir / f"{pending['id']}.json"
    previous = path.read_bytes()
    original_lstat = Path.lstat

    def link_info(candidate):
        if candidate == path:
            return SimpleNamespace(**{"st_nlink": 1, **attributes})
        return original_lstat(candidate)

    monkeypatch.setattr(Path, "lstat", link_info)
    clock.now += THREE_DAYS * 2
    assert ledger.pending() == []
    with pytest.raises(approval.ApprovalError):
        ledger.approve(pending["id"])
    assert path.read_bytes() == previous


def test_missing_key_is_never_recreated_by_cleanup(tmp_path, clock):
    ledger = approval.ApprovalLedger(tmp_path)
    path = ledger.grants_dir / "aaaaaaaa.json"
    path.write_text(json.dumps({
        "kind": "call", "tool": TOOL, "id": path.stem, "digest": "1" * 64,
        "max_uses": 1, "used": 0, "expires_at": 1, "signature": "0" * 64,
    }), encoding="utf-8")
    assert approval.ApprovalLedger(tmp_path).consume(TOOL, ARGS) is None
    assert path.is_file() and not (tmp_path / "secret.key").exists()


def test_maintenance_uses_one_lock_for_each_public_operation(tmp_path, monkeypatch):
    original_lock = approval.ApprovalLedger._lock
    original_maintenance = approval.ApprovalLedger._maintain_locked
    locked = False
    maintenance_calls = []

    @contextmanager
    def check_lock(self):
        nonlocal locked
        assert not locked
        with original_lock(self):
            locked = True
            try:
                yield
            finally:
                locked = False

    def check_maintenance(self):
        assert locked
        maintenance_calls.append(True)
        original_maintenance(self)

    monkeypatch.setattr(approval.ApprovalLedger, "_lock", check_lock)
    monkeypatch.setattr(approval.ApprovalLedger, "_maintain_locked", check_maintenance)
    ledger = approval.ApprovalLedger(tmp_path)
    pending = ledger.request(TOOL, ARGS, "write")
    assert ledger.pending() == [pending]
    assert ledger.request_record(pending["id"]) == pending
    ledger.approve(pending["id"])
    assert ledger.consume(TOOL, ARGS)
    ledger.deny(ledger.request(TOOL, ARGS, "write")["id"])
    assert len(ledger.decisions()) == 2
    assert len(maintenance_calls) == 9


@pytest.mark.parametrize("preview", [True, False])
def test_artifact_disclosure_approval_is_specific_to_payload_and_session(tmp_path, preview):
    ledger = approval.ApprovalLedger(tmp_path)
    tool = "solidworks_read_artifact"
    args = {"params": {"artifact_id": "example", "as_preview": preview}}
    pending = ledger.request(tool, args, "disclose", subject="session-a")
    grant = ledger.approve(pending["id"], expected_record=pending)
    assert ledger.consume(tool, args, subject="session-b") is None
    other = {"params": {**args["params"], "as_preview": not preview}}
    assert ledger.consume(tool, other, subject="session-a") is None
    assert ledger.consume(tool, args, subject="session-a")["id"] == grant["id"]
    assert ledger.consume(tool, args, subject="session-a") is None


def test_metadata_only_artifact_call_cannot_be_approved_as_disclosure(tmp_path):
    ledger = approval.ApprovalLedger(tmp_path)
    pending = ledger.request("solidworks_read_artifact", {"params": {"artifact_id": "example"}}, "disclose")
    with pytest.raises(approval.ApprovalError, match="effect differs"):
        ledger.approve(pending["id"])
