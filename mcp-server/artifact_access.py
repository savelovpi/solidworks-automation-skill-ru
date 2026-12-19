"""@brief Read-only MCP artifact adapter using Artifact Ledger, opaque IDs, and directory boundaries."""
import hashlib
import json
import mimetypes
from pathlib import Path
import re
import time
from uuid import uuid4

from workspace import check_path


def ledger_path_for(directory, run):
    return check_path(Path(directory) / (run + ".ledger.json"), write=True)


def record_outputs(directory, run, paths):
    target = ledger_path_for(directory, run)
    target.parent.mkdir(parents=True, exist_ok=True)
    records = []
    for path in paths:
        digest = hashlib.sha256()
        with check_path(path).open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
            records.append(dict(path=str(path), sizeBytes=stream.tell(), sha256=digest.hexdigest()))
    ledger = {"created_at": time.time(), "artifacts": records}
    with target.open("x", encoding="utf-8") as file:
        json.dump(ledger, file)
    return ledger


_ID = re.compile(r"^(mcp-[0-9a-f]{32})-([0-9]{1,5})$")
MAX_INLINE = 8 * 1024 * 1024
MAX_LEDGER = 4 * 1024 * 1024
RETENTION_SECONDS = 72 * 3600


def _load_ledger(file):
    with check_path(file).open("rb") as stream:
        raw = stream.read(MAX_LEDGER + 1)
    if len(raw) > MAX_LEDGER:
        raise ValueError("Artifact ledger too large.")
    data = json.loads(raw)
    if (not isinstance(data, dict) or set(data) - {"created_at", "artifacts"}
            or not isinstance(data.get("artifacts"), list) or not data["artifacts"]):
        raise ValueError("Invalid artifact ledger.")
    for record in data["artifacts"]:
        if (not isinstance(record, dict) or set(record) != {"path", "sizeBytes", "sha256"}
                or not isinstance(record["path"], str) or not Path(record["path"]).is_absolute()
                or type(record["sizeBytes"]) is not int or record["sizeBytes"] < 0
                or not re.fullmatch("[0-9a-f]{64}", str(record["sha256"]))):
            raise ValueError("Invalid artifact record.")
    created = data.get("created_at", file.stat().st_mtime)
    if type(created) not in (int, float) or not 0 < created <= time.time():
        raise ValueError("Invalid artifact timestamp.")
    return data["artifacts"], created



class ArtifactAccess:
    """@brief Associate artifact IDs with existing delivery facts; do not create a second file ledger."""
    def __init__(self, root, queue_dir):
        self.root = Path(root).expanduser().resolve()
        self.queue_dir = Path(queue_dir)

    @classmethod
    def for_project(cls, project):
        return cls(project, project / ".solidworks" / "artifacts")

    def prune(self):
        directory = check_path(self.queue_dir)
        if not directory.is_dir():
            return
        for file in directory.glob("mcp-*.ledger.json"):
            if not re.fullmatch(r"mcp-[0-9a-f]{32}\.ledger\.json", file.name):
                continue
            try:
                _, created = _load_ledger(file)
                if created <= time.time() - RETENTION_SECONDS:
                    check_path(file, write=True).unlink(missing_ok=True)
            except (OSError, ValueError, RecursionError):
                continue  # Leave unrecognized or inaccessible files alone.

    def _inside(self, path):
        """@brief Reject out-of-bounds reads through absolute paths, links, or ledger contents."""
        resolved = check_path(path)
        if not resolved.is_relative_to(self.root) or not resolved.is_file():
            raise ValueError("File missing or outside the output directory")
        return resolved

    def publish(self, payload):
        """@brief Register existing files only from explicit output fields; never read input documents or arbitrary strings."""
        candidates = []
        def walk(value, output=False):
            if isinstance(value, dict):
                for key, item in value.items():
                    is_output = key in {"output_path", "outputPath", "report_path", "reportPath", "pdf_path", "drawing_path"}
                    if is_output or (output and key == "path"):
                        if isinstance(item, str):
                            candidates.append(item)
                    else:
                        walk(item, output or key in {"outputs", "artifacts", "previews", "preview_paths"})
            elif isinstance(value, list):
                for item in value:
                    walk(item, output)
            elif output and isinstance(value, str):
                candidates.append(value)
        walk(payload)
        paths = []
        for candidate in candidates:
            try:
                path = self._inside(candidate)
                if path not in paths:
                    paths.append(path)
            except (OSError, ValueError):
                continue
        if not paths:
            return []
        self.prune()
        run = "mcp-" + uuid4().hex
        ledger = record_outputs(self.queue_dir, run, paths)
        refs = []
        for index, item in enumerate(ledger["artifacts"]):
            artifact_id = f"{run}-{index}"
            refs.append({"artifact_id": artifact_id,
                "name": Path(item["path"]).name, "size_bytes": item["sizeBytes"], "sha256": item["sha256"],
                "mime_type": mimetypes.guess_type(item["path"])[0] or "application/octet-stream"})
        return refs

    def describe(self, artifact_id):
        """Create a local approval snapshot. The path stays on the server."""
        match = _ID.fullmatch(str(artifact_id))
        if not match:
            raise ValueError("Invalid artifact ID")
        file = ledger_path_for(self.queue_dir, match[1])
        items, created = _load_ledger(file)
        if created <= time.time() - RETENTION_SECONDS:
            self.prune()
            raise ValueError("Artifact ID expired.")
        index = int(match[2])
        if index >= len(items):
            raise ValueError("Unknown artifact ID")
        record = items[index]
        path = self._inside(record["path"])
        return {"artifact_id": artifact_id, "path": str(path), "name": path.name,
                "sha256": record["sha256"], "size_bytes": record["sizeBytes"]}

    def read(self, artifact_id, offset=0, max_bytes=MAX_INLINE, *, expected=None):
        """Read a bounded chunk from the exact delivery the operator reviewed."""
        if offset < 0 or not 1 <= max_bytes <= MAX_INLINE:
            raise ValueError("Invalid byte range")
        record = self.describe(artifact_id)
        if expected is not None and record != expected:
            raise ValueError("Artifact changed after approval.")
        path = Path(record["path"])
        # Hash and read through the same read-only handle to avoid reopening a raced path after validation.
        with path.open("rb") as stream:
            digest = hashlib.sha256()
            size = 0
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                size += len(chunk)
                digest.update(chunk)
            if digest.hexdigest() != record["sha256"] or size != record["size_bytes"]:
                raise ValueError("Artifact content changed. Review the delivery again.")
            if offset > size:
                raise ValueError("Offset exceeds file size")
            stream.seek(offset)
            data = stream.read(max_bytes)
        return path, data, {"sha256": record["sha256"], "total_bytes": size, "offset": offset,
            "next_offset": offset + len(data) if offset + len(data) < size else None}
