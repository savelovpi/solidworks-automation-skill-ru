"""Verify a saved model by process and path, under the SOLIDWORKS operation lock."""
from __future__ import annotations

import contextvars
import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator


class DocumentIdentityError(ValueError):
    """Invalid, missing or mismatched document target."""


def _path(value: object) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or "\x00" in value:
        raise DocumentIdentityError("A non-empty absolute document path is required.")
    if any(character in value for character in ("*", "?")):
        raise DocumentIdentityError("Wildcards in a document path are not allowed.")
    candidate = Path(value)
    if not candidate.is_absolute():
        raise DocumentIdentityError("The target must have an absolute path.")
    if candidate.suffix.lower() not in {".sldprt", ".sldasm", ".slddrw"}:
        raise DocumentIdentityError("Expected a saved native SOLIDWORKS document.")
    try:
        return os.path.normcase(str(candidate.resolve(strict=False)))
    except (OSError, RuntimeError, ValueError) as exc:
        raise DocumentIdentityError("Cannot normalize the document path.") from exc


def _pid(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise DocumentIdentityError("SOLIDWORKS process ID must be a positive integer.")
    return value


@dataclass(frozen=True)
class DocumentIdentity:
    """Process and path identifying the approved document."""

    process_id: int
    path: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "process_id", _pid(self.process_id))
        object.__setattr__(self, "path", _path(self.path))

    @classmethod
    def create(cls, process_id: object, path: object) -> DocumentIdentity:
        return cls(process_id, path)  # type: ignore[arg-type]

    def verify(self, process_id: object, path: object) -> None:
        """Verify the actual model immediately before its use under lock."""
        if _pid(process_id) != self.process_id:
            raise DocumentIdentityError("SOLIDWORKS process differs from the approved target.")
        if _path(path) != self.path:
            raise DocumentIdentityError("Active document differs from the approved target.")


_target: contextvars.ContextVar[DocumentIdentity | None] = contextvars.ContextVar(
    "solidworks_approved_document_identity", default=None
)


@contextmanager
def bind_document(identity: DocumentIdentity) -> Iterator[None]:
    """Bind an explicit document identity to this call."""
    if not isinstance(identity, DocumentIdentity):
        raise DocumentIdentityError("Invalid document identity.")
    token = _target.set(identity)
    try:
        yield
    finally:
        _target.reset(token)


_guard = contextvars.ContextVar("solidworks_active_guard", default=None)


@contextmanager
def guard_active(callback) -> Iterator[None]:
    """Install a synchronous guard for the model returned by the COM worker."""
    token = _guard.set(callback)
    try:
        yield
    finally:
        _guard.reset(token)


def verify_bound_document(process_id: object, path: object, title: str | None = None) -> None:
    identity = _target.get()
    guard = _guard.get()
    if guard is not None:
        guard(_pid(process_id), path, title)
    if identity is not None:
        identity.verify(process_id, path)
    elif guard is None:
        raise DocumentIdentityError("No document binding for this call.")


def has_bound_document() -> bool:
    return _target.get() is not None or _guard.get() is not None
