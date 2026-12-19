"""Local evidence for SOLIDWORKS regression fixtures."""

import hashlib
import json
from pathlib import Path


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def capture_artifact_baseline(output):
    from golden_workflow_support import safe_output_path

    root = Path(output)
    return {str(p): sha256_file(p) for item in root.rglob("*")
            if (p := safe_output_path(root, item)).is_file()}


def write_artifact_ledger(root, job, result):
    from golden_workflow_support import safe_output_path

    ledger = safe_output_path(root, root / "ledgers" / f"{root.name}.ledger.json")
    ledger.parent.mkdir(exist_ok=True)
    records = []
    baseline = result.get("artifactBaseline") or {}
    for entry in result["artifacts"]:
        path = safe_output_path(root, Path(entry["path"]))
        checksum = sha256_file(path)
        records.append(dict(entry, sizeBytes=path.stat().st_size, exists=True,
                            isDirectory=False, sha256=checksum,
                            producedThisRun=baseline.get(str(path)) != checksum))
    content = dict(jobId=job["id"], runId=job["runId"], executor=job["executor"],
                   status=job["status"], artifacts=records, verification=result["verification"])
    ledger.write_text(json.dumps(content, indent=2), encoding="utf-8")
    return content
