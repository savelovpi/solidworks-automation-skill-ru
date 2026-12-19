"""@brief Read-only MCP artifact adapter using Artifact Ledger, opaque IDs, and directory boundaries."""
import hashlib
import json
import mimetypes
from pathlib import Path
import re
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
    ledger = {"artifacts": records}
    with target.open("x", encoding="utf-8") as file:
        json.dump(ledger, file)
    return ledger


_ID = re.compile(r"^(mcp-[0-9a-f]{32})-([0-9]{1,5})$")
MAX_INLINE = 8 * 1024 * 1024


class ArtifactAccess:
    """@brief Associate artifact IDs with existing delivery facts; do not create a second file ledger."""
    def __init__(self, root, queue_dir):
        self.root = Path(root).expanduser().resolve()
        self.queue_dir = Path(queue_dir)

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
        run = "mcp-" + uuid4().hex
        ledger = record_outputs(self.queue_dir, run, paths)
        refs = []
        for index, item in enumerate(ledger["artifacts"]):
            artifact_id = f"{run}-{index}"
            refs.append({"artifact_id": artifact_id, "uri": "cad-artifact://delivery/" + artifact_id,
                "name": Path(item["path"]).name, "size_bytes": item["sizeBytes"], "sha256": item["sha256"],
                "mime_type": mimetypes.guess_type(item["path"])[0] or "application/octet-stream"})
        return refs

    def read(self, artifact_id, offset=0, max_bytes=MAX_INLINE):
        """@brief Bound reads and verify content hashes; clients cannot read arbitrary files via path arguments."""
        match = _ID.fullmatch(str(artifact_id))
        if not match or offset < 0 or not 1 <= max_bytes <= MAX_INLINE:
            raise ValueError("Invalid artifact ID or byte range")
        ledger = json.loads(ledger_path_for(self.queue_dir, match[1]).read_text(encoding="utf-8"))
        items = ledger["artifacts"]
        index = int(match[2])
        if index >= len(items):
            raise ValueError("Unknown artifact ID")
        record = items[index]
        path = self._inside(record["path"])
        # Hash and read through the same read-only handle to avoid reopening a raced path after validation.
        with path.open("rb") as stream:
            digest = hashlib.sha256()
            size = 0
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                size += len(chunk)
                digest.update(chunk)
            if digest.hexdigest() != record["sha256"] or size != record["sizeBytes"]:
                raise ValueError("Artifact content changed. Review the delivery again.")
            if offset > size:
                raise ValueError("Offset exceeds file size")
            stream.seek(offset)
            data = stream.read(max_bytes)
        return path, data, {"sha256": record["sha256"], "total_bytes": size, "offset": offset,
            "next_offset": offset + len(data) if offset + len(data) < size else None}
