"""Assign stable fingerprints to design review findings, apply waivers, score risk and compare revisions."""
from __future__ import annotations

import hashlib
from datetime import date, datetime, timezone
from typing import Any, Mapping, Sequence

ACTIONABLE_STATUSES = {"fail", "warning"}

DEFAULT_RISK_WEIGHTS = {"critical": 10.0, "major": 5.0, "warning": 2.0, "minor": 1.0, "info": 0.0}
RISK_BANDS = [(0.0, "none"), (1.0, "low"), (8.0, "medium"), (20.0, "high")]


def finding_fingerprint(check: Mapping[str, Any]) -> str:
    """Build a short stable fingerprint from the rule ID, category and target, excluding volatile numeric messages."""
    rule_id = str(check.get("id") or "")
    category = str(check.get("category") or "")
    target = str(check.get("target") or check.get("appliesTo") or "")
    field = str(check.get("field") or "")
    raw = "|".join([rule_id, category, target, field])
    return "F-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def attach_fingerprints(checks: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return copies of checks annotated with fingerprints."""
    result = []
    for check in checks:
        item = dict(check)
        item["fingerprint"] = finding_fingerprint(check)
        result.append(item)
    return result


def _actionable(checks: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Index failed and warning findings by fingerprint, keeping the last duplicate."""
    index: dict[str, dict[str, Any]] = {}
    for check in checks:
        if check.get("status") in ACTIONABLE_STATUSES:
            index[check.get("fingerprint") or finding_fingerprint(check)] = dict(check)
    return index


def diff_findings(
    baseline_checks: Sequence[Mapping[str, Any]],
    current_checks: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Classify actionable findings as new, fixed or persisting relative to the baseline."""
    baseline = _actionable(baseline_checks)
    current = _actionable(current_checks)
    new_ids = [fp for fp in current if fp not in baseline]
    fixed_ids = [fp for fp in baseline if fp not in current]
    persisting_ids = [fp for fp in current if fp in baseline]
    return {
        "new": [current[fp] for fp in new_ids],
        "fixed": [baseline[fp] for fp in fixed_ids],
        "persisting": [current[fp] for fp in persisting_ids],
        "counts": {"new": len(new_ids), "fixed": len(fixed_ids), "persisting": len(persisting_ids)},
    }


def _waiver_matches(check: Mapping[str, Any], waiver: Mapping[str, Any]) -> bool:
    """Match a waiver by fingerprint or by rule ID and target."""
    fingerprint = check.get("fingerprint") or finding_fingerprint(check)
    if waiver.get("fingerprint"):
        return str(waiver["fingerprint"]) == fingerprint
    if waiver.get("ruleId"):
        if str(waiver["ruleId"]) != str(check.get("id")):
            return False
        if waiver.get("target") is not None:
            return str(waiver["target"]) == str(check.get("target") or "")
        return True
    return False


def _date_le(a: str | None, b: str | None) -> bool:
    """Compare ISO dates in ascending order, treating absent dates as unbounded."""
    if not a or not b:
        return True
    return str(a) <= str(b)


def validate_waiver(waiver: Mapping[str, Any]) -> dict[str, Any]:
    """Require a waiver match key, reason and owner."""
    if not isinstance(waiver, Mapping):
        raise ValueError("waiver must be an object.")
    if not (waiver.get("fingerprint") or waiver.get("ruleId")):
        raise ValueError("waiver requires fingerprint or ruleId.")
    if not str(waiver.get("reason") or "").strip():
        raise ValueError("waiver requires a reason.")
    if not str(waiver.get("owner") or "").strip():
        raise ValueError("waiver requires an owner.")
    for key in ("createdOn", "expiresOn"):
        if waiver.get(key) is not None:
            try:
                value = waiver[key]
                if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
                    raise ValueError
            except ValueError as exc:
                raise ValueError(f"waiver.{key} must be a valid YYYY-MM-DD date.") from exc
    if waiver.get("createdOn") and waiver.get("expiresOn") and waiver["createdOn"] > waiver["expiresOn"]:
        raise ValueError("The waiver effective date cannot be later than its expiration date.")
    return {
        "fingerprint": waiver.get("fingerprint"),
        "ruleId": waiver.get("ruleId"),
        "target": waiver.get("target"),
        "reason": str(waiver["reason"]),
        "owner": str(waiver["owner"]),
        "expiresOn": waiver.get("expiresOn"),
        "createdOn": waiver.get("createdOn"),
    }


def apply_waivers(
    checks: Sequence[Mapping[str, Any]],
    waivers: Sequence[Mapping[str, Any]],
    *,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """Mark findings covered by current waivers and exclude them from the blocking decision."""
    if as_of_date is None:
        as_of_date = datetime.now(timezone.utc).date().isoformat()
    try:
        if not isinstance(as_of_date, str) or date.fromisoformat(as_of_date).isoformat() != as_of_date:
            raise ValueError
    except ValueError as exc:
        raise ValueError("as_of_date must be a valid YYYY-MM-DD date.") from exc
    validated = [validate_waiver(w) for w in waivers]
    active, expired, not_yet_valid = [], [], []
    for waiver in validated:
        if waiver.get("createdOn") and not _date_le(waiver["createdOn"], as_of_date):
            not_yet_valid.append(waiver)
        elif waiver.get("expiresOn") and not _date_le(as_of_date, waiver["expiresOn"]):
            expired.append(waiver)
        else:
            active.append(waiver)

    used: set[int] = set()
    annotated: list[dict[str, Any]] = []
    applied: list[dict[str, Any]] = []
    for check in checks:
        item = dict(check)
        if "fingerprint" not in item:
            item["fingerprint"] = finding_fingerprint(check)
        if check.get("status") in ACTIONABLE_STATUSES:
            for i, waiver in enumerate(active):
                if _waiver_matches(item, waiver):
                    item["waived"] = True
                    item["waiver"] = {"reason": waiver["reason"], "owner": waiver["owner"], "expiresOn": waiver.get("expiresOn")}
                    used.add(i)
                    applied.append({"fingerprint": item["fingerprint"], "id": item.get("id"), "owner": waiver["owner"], "reason": waiver["reason"]})
                    break
        annotated.append(item)
    unused = [waiver for i, waiver in enumerate(active) if i not in used]
    return {"checks": annotated, "applied": applied, "expired": expired, "notYetValid": not_yet_valid, "unused": unused}


def gated_status(checks: Sequence[Mapping[str, Any]]) -> str:
    """Missing evidence or unexecuted rules preclude a complete pass."""
    statuses = {c.get("status") for c in checks if not c.get("waived")}
    if "fail" in statuses:
        return "fail"
    if "warning" in statuses:
        return "warning"
    if not statuses or "info" in statuses:
        return "review_required"
    return "pass"


def _band(score: float) -> str:
    label = "none"
    for threshold, name in RISK_BANDS:
        if score >= threshold:
            label = name
    return label


def risk_score(checks: Sequence[Mapping[str, Any]], *, weights: Mapping[str, float] | None = None) -> dict[str, Any]:
    """Compute a weighted score, level and breakdown from the severity of unwaived findings."""
    w = dict(DEFAULT_RISK_WEIGHTS)
    if weights:
        w.update({k: float(v) for k, v in weights.items()})
    by_severity: dict[str, int] = {}
    score = 0.0
    for check in checks:
        if check.get("waived") or check.get("status") not in ACTIONABLE_STATUSES:
            continue
        severity = str(check.get("severity") or "warning")
        by_severity[severity] = by_severity.get(severity, 0) + 1
        score += w.get(severity, w.get("warning", 2.0))
    return {"score": round(score, 3), "band": _band(score), "weights": w, "bySeverity": by_severity}


def summarize_audit(
    checks: Sequence[Mapping[str, Any]],
    *,
    baseline_checks: Sequence[Mapping[str, Any]] | None = None,
    waivers: Sequence[Mapping[str, Any]] | None = None,
    as_of_date: str | None = None,
    risk_weights: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Apply fingerprints and waivers, evaluate status and risk, and compare with the baseline."""
    fingered = attach_fingerprints(checks)
    waiver_result = apply_waivers(fingered, waivers or [], as_of_date=as_of_date)
    processed = waiver_result["checks"]
    audit: dict[str, Any] = {
        "checks": processed,
        "gatedStatus": gated_status(processed),
        "risk": risk_score(processed, weights=risk_weights),
        "waivers": {
            "applied": waiver_result["applied"],
            "expired": waiver_result["expired"],
            "notYetValid": waiver_result["notYetValid"],
            "unused": waiver_result["unused"],
        },
    }
    if baseline_checks is not None:
        audit["diff"] = diff_findings(baseline_checks, processed)
    return audit


def assert_no_regression(
    baseline_checks: Sequence[Mapping[str, Any]],
    candidate_checks: Sequence[Mapping[str, Any]],
    *,
    weights: Mapping[str, float] | None = None,
    tolerance: float = 0.0,
    block_new_severities: Sequence[str] = ("critical",),
) -> dict[str, Any]:
    """Reject increased risk beyond tolerance or new unwaived findings at a blocked severity."""
    baseline = attach_fingerprints(baseline_checks)
    candidate = attach_fingerprints(candidate_checks)
    base_risk = risk_score(baseline, weights=weights)
    cand_risk = risk_score(candidate, weights=weights)
    diff = diff_findings(baseline, candidate)
    delta = round(cand_risk["score"] - base_risk["score"], 6)

    blocked_new = [
        f for f in diff["new"]
        if not f.get("waived") and str(f.get("severity")) in set(block_new_severities)
    ]
    reasons: list[str] = []
    if delta > float(tolerance):
        reasons.append(f"Risk score increased from {base_risk['score']:g} to {cand_risk['score']:g} (+{delta:g}, tolerance {float(tolerance):g}).")
    for finding in blocked_new:
        reasons.append(f"New {finding.get('severity')} finding {finding.get('id')} ({finding.get('target') or '-'}): {finding.get('message', '')}")

    # A missing check cannot prove the original problem was fixed.
    info_checks = [item for item in candidate if item.get("status") == "info"]
    uncertain = [finding for finding in diff["fixed"] if any(
        info.get("id") == finding.get("id") or
        (info.get("category") == finding.get("category") and
         str(info.get("id", "")).endswith(("-EVIDENCE", "-000")))
        for info in info_checks
    )]
    if uncertain:
        reasons.append("The candidate lacks the category evidence needed to confirm that the baseline issue was fixed.")

    return {
        "passed": not reasons,
        "reasons": reasons,
        "baselineScore": base_risk["score"],
        "candidateScore": cand_risk["score"],
        "delta": delta,
        "tolerance": float(tolerance),
        "blockedNewSeverities": list(block_new_severities),
        "newCount": diff["counts"]["new"],
        "fixedCount": diff["counts"]["fixed"],
        "persistingCount": diff["counts"]["persisting"],
        "newBlocking": [{"id": f.get("id"), "target": f.get("target"), "severity": f.get("severity")} for f in blocked_new],
        "unverifiedFixed": [{"id": f.get("id"), "target": f.get("target")} for f in uncertain],
    }
