"""One-time approvals tied to the exact request and MCP session.

The local ledger and its key share a trust boundary. Protect the directory
with OS permissions. A terminal prompt cannot distinguish a person from
other software running as that same OS user.

Keep request metadata for 72 hours after a decision or unanswered expiry.
Keep one-time grants for 72 hours after use or unused expiry. Maintenance
runs under the ledger lock at startup and on each public operation.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import tempfile
import time
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from typing import Any

from policy import Effect, canonical_digest, classify, requires_approval, targets

DEFAULT_CALL_TTL_SECONDS = 15 * 60
RETENTION_SECONDS = 3 * 24 * 60 * 60
_REDACTED = "[arguments removed]"
MAX_APPROVAL_ARGUMENT_BYTES = 64 * 1024
MAX_APPROVAL_REQUEST_RECORDS = 1000
MAX_APPROVAL_GRANT_RECORDS = 1000

_REQUEST_ID = re.compile(r"[0-9a-f]{8}")


def default_root() -> Path:
    override = os.environ.get("SW_MCP_APPROVAL_DIR")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "SolidWorksMCP" / "approvals"


class ApprovalError(RuntimeError):
    """Invalid, expired, or used approval record."""


def _is_plain(path: Path, *, directory: bool = False) -> bool:
    """Never process aliases, special files, junctions or other reparse points."""
    try:
        info = path.lstat()
    except OSError:
        return False
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    if directory:
        return stat.S_ISDIR(info.st_mode)
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _timestamp(value: Any) -> bool:
    return type(value) in (float, int) and 0 <= value < float("inf")


def _call_record(path: Path, record: Any) -> bool:
    return (
        isinstance(record, dict)
        and record.get("kind") == "call"
        and record.get("id") == path.stem
        and _REQUEST_ID.fullmatch(path.stem) is not None
        and path.suffix == ".json"
        and isinstance(record.get("tool"), str) and bool(record["tool"])
        and isinstance(record.get("digest"), str)
        and re.fullmatch(r"[a-f0-9]{64}", record["digest"]) is not None
        and _timestamp(record.get("expires_at"))
    )


def _display_matches(record: dict[str, Any]) -> bool:
    try:
        arguments = json.loads(record["summary"])
        return (
            isinstance(arguments, dict)
            and record["digest"] == canonical_digest(record["tool"], arguments)
            and record.get("targets") == targets(arguments)
        )
    except (KeyError, TypeError, ValueError, RecursionError):
        return False


def _locked(method):
    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock():
            self._maintain_locked()
            return method(self, *args, **kwargs)
    return wrapper


class ApprovalLedger:

    def __init__(self, root: Path | str | None = None):
        self.root = Path(root) if root is not None else default_root()
        self.requests_dir = self.root / "requests"
        self.grants_dir = self.root / "grants"
        for path in (self.root, self.requests_dir, self.grants_dir):
            path.mkdir(parents=True, exist_ok=True)
            if not _is_plain(path, directory=True):
                raise ApprovalError("Approval directories must be ordinary directories.")
        with self._lock():
            self._maintain_locked()

    @contextmanager
    def _lock(self):
        if not all(_is_plain(p, directory=True) for p in (self.root, self.requests_dir, self.grants_dir)):
            raise ApprovalError("Unsafe approval directory.")
        lock_path = self.root / ".lock"
        if os.path.lexists(lock_path) and not _is_plain(lock_path):
            raise ApprovalError("Unsafe approval lock.")
        with lock_path.open("a+b") as handle:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b'\0')
                handle.flush()
            deadline = time.monotonic() + 10
            while True:
                try:
                    handle.seek(0)
                    if os.name == 'nt':
                        import msvcrt
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise ApprovalError('Approval ledger lock timed out.') from exc
                    time.sleep(0.01)
            try:
                yield
            finally:
                handle.seek(0)
                if os.name == 'nt':
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _secret(self) -> bytes:
        path = self.root / "secret.key"
        if not os.path.lexists(path):
            with path.open("xb") as handle:
                handle.write(secrets.token_bytes(32))
            try:
                path.chmod(0o600)
            except OSError:  # pragma: no cover - inherited Windows ACL
                pass
        if not _is_plain(path):
            raise ApprovalError("Unsafe approval key.")
        return path.read_bytes()

    @staticmethod
    def _sign(body: dict[str, Any], key: bytes) -> str:
        payload = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return hmac.new(key, payload, hashlib.sha256).hexdigest()

    def _records(self, directory: Path):
        """Read only ledger-shaped call records. Leave unrelated files untouched."""
        for path in sorted(directory.glob("*.json")):
            if not _REQUEST_ID.fullmatch(path.stem) or path.suffix != ".json":
                continue
            try:
                record = self._read(path)
            except (ApprovalError, OSError, ValueError, RecursionError):
                continue
            if _call_record(path, record):
                yield path, record

    def _signed_calls(self):
        # A read or retention pass must never generate a replacement signing key.
        if not _is_plain(self.root / "secret.key"):
            return
        key = (self.root / "secret.key").read_bytes()
        for path, grant in self._records(self.grants_dir):
            signature = grant.get("signature")
            if not isinstance(signature, str) or not re.fullmatch(r"[0-9a-f]{64}", signature):
                continue
            if (grant.get("max_uses") != 1 or grant.get("used") not in (0, 1)
                    or not _timestamp(grant.get("issued_at", 0))
                    or (grant["used"] and not _timestamp(grant.get("used_at")))):
                continue
            try:
                valid = hmac.compare_digest(self._sign(_unsigned(grant), key), signature)
            except (TypeError, ValueError, RecursionError):
                continue
            if valid:
                yield path, grant

    def _maintain_locked(self) -> None:
        """Expire open requests and prune only validated, terminal call records."""
        now = time.time()
        cutoff = now - RETENTION_SECONDS
        for path, record in self._records(self.requests_dir):
            state = record.get("status")
            created = record.get("created_at")
            if (not _timestamp(created) or record["expires_at"] < created
                    or record.get("effect") not in ("write", "destructive", "disclose")):
                continue
            if state in ("approved", "denied"):
                terminal = record.get("decided_at")
            elif state in ("pending", "expired") and record["expires_at"] <= now:
                terminal = record["expires_at"]
            else:
                continue
            if not _timestamp(terminal) or terminal < created:
                continue
            redacted = record.get("summary") == _REDACTED and record.get("targets") == []
            if (redacted and state == "pending") or (not redacted and not _display_matches(record)):
                continue
            if terminal <= cutoff:
                if _is_plain(path):
                    path.unlink()
            elif not redacted or state == "pending":
                if state == "pending":
                    record["status"] = "expired"
                record.update(summary=_REDACTED, targets=[])
                self._write(path, record)

        for path, grant in self._signed_calls():
            # Legacy grants have no issued_at but include a signed expiry.
            terminal = grant["used_at"] if grant["used"] else grant["expires_at"]
            if terminal <= cutoff:
                if _is_plain(path):
                    path.unlink()
            elif grant.get("targets"):
                grant["targets"] = []
                self._write(path, self._sign_record(grant))

    @_locked
    def request(self, tool: str, arguments: Any, effect: str, *, subject: str | None = None) -> dict[str, Any]:
        summary = json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str)
        if len(summary.encode('utf-8')) > MAX_APPROVAL_ARGUMENT_BYTES:
            raise ApprovalError('Request too large for full approval display.')
        digest = canonical_digest(tool, arguments)
        for existing in self._pending_locked():
            if existing["tool"] == tool and existing["digest"] == digest and existing.get("subject") == subject:
                return existing
        if sum(1 for _ in self.requests_dir.glob("*.json")) >= MAX_APPROVAL_REQUEST_RECORDS:
            raise ApprovalError("Request limit reached. Archive old records securely before retrying.")
        request_id = None
        for _ in range(32):
            candidate = secrets.token_hex(4)
            if not any(os.path.lexists(folder / f"{candidate}.json") for folder in (self.requests_dir, self.grants_dir)):
                request_id = candidate
                break
        if request_id is None:
            raise ApprovalError("Unable to allocate a unique approval request ID.")
        now = time.time()
        record = {
            "id": request_id,
            "kind": "call",
            "tool": tool,
            "subject": subject,
            "effect": effect,
            "digest": digest,
            "summary": summary,
            "targets": targets(json.loads(summary)),
            "created_at": now,
            "expires_at": now + DEFAULT_CALL_TTL_SECONDS,
            "status": "pending",
        }
        self._write(self.requests_dir / f"{record['id']}.json", record)
        return record

    @_locked
    def pending(self) -> list[dict[str, Any]]:
        return self._pending_locked()

    def _pending_locked(self) -> list[dict[str, Any]]:
        now = time.time()
        return [record for _, record in self._records(self.requests_dir)
                if record.get("status") == "pending" and record["expires_at"] > now
                and _display_matches(record)]

    @_locked
    def decisions(self, limit: int = 20) -> list[dict[str, Any]]:
        decided = [item for _, item in self._records(self.requests_dir)
                   if item.get("status") in ("approved", "denied") and _timestamp(item.get("decided_at"))]
        decided.sort(key=lambda item: item["decided_at"], reverse=True)
        return decided[:limit]

    def _request_path(self, request_id: str) -> Path:
        if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
            raise ApprovalError(f"Invalid request ID: {request_id!r}")
        return self.requests_dir / f"{request_id}.json"

    @_locked
    def request_record(self, request_id: str) -> dict[str, Any]:
        return self._request_record_locked(request_id)

    def _request_record_locked(self, request_id: str) -> dict[str, Any]:
        path = self._request_path(request_id)
        record = self._read(path)
        if not _call_record(path, record):
            raise ApprovalError(f"Invalid approval record: {path.name}")
        return record

    @_locked
    def approve(self, request_id: str, ttl_seconds: int | None = None, *,
                expected_record: dict[str, Any] | None = None) -> dict[str, Any]:
        record = self._request_record_locked(request_id)
        if record.get("status") != "pending":
            raise ApprovalError(f"Request {request_id} status is {record.get('status')}. Cannot approve.")
        if expected_record is not None and record != expected_record:
            raise ApprovalError(f"Request {request_id} changed after display.")
        if not _display_matches(record):
            raise ApprovalError(f"Request {request_id} does not match the displayed arguments.")
        displayed_arguments = json.loads(record["summary"])
        effect, _ = classify(record["tool"], displayed_arguments.get("arguments", displayed_arguments))
        if not requires_approval(effect) or record.get("effect") != effect.value:
            raise ApprovalError(f"Request {request_id} effect differs from policy.")
        if record.get("expires_at", 0) <= time.time():
            raise ApprovalError(f"Request {request_id} expired. Retry the tool to create another request.")
        if sum(1 for _ in self.grants_dir.glob("*.json")) >= MAX_APPROVAL_GRANT_RECORDS:
            raise ApprovalError("Grant limit reached. Archive old records securely before retrying.")
        if os.path.lexists(self.grants_dir / f"{request_id}.json"):
            raise ApprovalError("A grant file already exists for this request.")
        now = time.time()
        body = {
            "kind": "call",
            "id": request_id,
            "tool": record["tool"],
            "subject": record.get("subject"),
            "digest": record["digest"],
            "issued_at": now,
            "expires_at": now + (ttl_seconds or DEFAULT_CALL_TTL_SECONDS),
            "max_uses": 1,
            "used": 0,
        }
        grant = self._sign_record(body)
        record.update(status="approved", decided_at=now, summary=_REDACTED, targets=[])
        self._write(self.requests_dir / f"{request_id}.json", record)
        return self._write(self.grants_dir / f"{request_id}.json", grant)

    @_locked
    def deny(self, request_id: str) -> dict[str, Any]:
        record = self._request_record_locked(request_id)
        if record.get("status") != "pending":
            raise ApprovalError(f"Request {request_id} status is {record.get('status')}. Cannot deny.")
        if not _display_matches(record):
            raise ApprovalError(f"Request {request_id} does not match the displayed arguments.")
        record.update(status="denied", decided_at=time.time(), summary=_REDACTED, targets=[])
        return self._write(self.requests_dir / f"{request_id}.json", record)

    @_locked
    def grant_scope(self, tools: list[str], paths: list[str], ttl_seconds: int | None = None,
                    max_uses: int | None = None) -> dict[str, Any]:
        raise ApprovalError("Scope grants disabled. Review and approve individual calls.")

    @_locked
    def consume(self, tool: str, arguments: Any, *, subject: str | None = None) -> dict[str, Any] | None:
        digest = canonical_digest(tool, arguments)
        call_hit = None
        for grant in self._grants():
            if (grant["kind"] != "call" or grant["tool"] != tool
                    or grant["digest"] != digest or grant.get("subject") != subject):
                continue
            call_hit = grant
            break
        if call_hit is not None:
            self._consume(call_hit)
            return call_hit

        return None

    def _scope_covers(self, grant: dict[str, Any], tool: str, tool_targets: list[str]) -> bool:
        allowed = grant.get("tools") or []
        if "*" not in allowed and tool not in allowed:
            return False
        if tool not in allowed and "*" in allowed:
            if classify(tool)[0] is Effect.DESTRUCTIVE:
                return False
        try:
            prefixes = [_normalize_path(item) for item in grant.get("paths") or []]
        except (OSError, ValueError):
            return False
        if not prefixes:
            return True
        if not tool_targets:
            return False
        try:
            normalized_targets = [_normalize_path(target) for target in tool_targets]
        except (OSError, ValueError):
            return False
        return all(
            any(_within(target, prefix) for prefix in prefixes)
            for target in normalized_targets
        )

    def _grants(self) -> list[dict[str, Any]]:
        now = time.time()
        return [grant for _, grant in self._signed_calls()
                if grant["expires_at"] > now and not grant["used"]]

    def _consume(self, grant: dict[str, Any]) -> None:
        grant["used"] = grant.get("used", 0) + 1
        grant["used_at"] = time.time()
        self._write(self.grants_dir / f"{grant['id']}.json", self._sign_record(grant))

    def _issue(self, body: dict[str, Any]) -> dict[str, Any]:
        record = self._sign_record(body)
        self._write(self.grants_dir / f"{body['id']}.json", record)
        return record

    def _sign_record(self, body: dict[str, Any]) -> dict[str, Any]:
        record = dict(body)
        record["signature"] = self._sign(_unsigned(record), self._secret())
        return record

    @staticmethod
    def _write(path: Path, record: dict[str, Any]) -> dict[str, Any]:
        if os.path.lexists(path) and not _is_plain(path):
            raise ApprovalError(f"Unsafe approval record: {path.name}")
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(record, handle, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return record

    @staticmethod
    def _read(path: Path) -> dict[str, Any]:
        try:
            if not _is_plain(path):
                raise ApprovalError(f"Missing approval record: {path.name}")
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ApprovalError(f"Missing approval record: {path.name}") from exc
        except json.JSONDecodeError as exc:
            raise ApprovalError(f"Corrupt approval record: {path.name}") from exc


def _unsigned(record: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in record.items() if key != "signature"}


def _normalize_path(value: Any) -> str:
    path = Path(str(value))
    if not path.is_absolute():
        raise ValueError('Approval targets must be absolute paths')
    return os.path.normcase(str(path.resolve(strict=False)))


def _within(target: str, prefix: str) -> bool:
    try:
        return os.path.commonpath((target, prefix)) == prefix
    except ValueError:
        return False
