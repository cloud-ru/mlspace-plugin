"""Check observed job records against the scope sent to MLSpace."""

from __future__ import annotations

from collections import Counter
from typing import Any

from .errors import MLSpaceError


def author_problem(row: dict, authors: list[str] | None) -> str | None:
    """An identity filter is exact. Do not guess from owner, login or workspace."""
    if not authors:
        return None
    returned = [row[key] for key in ("job_author", "author") if key in row]
    platform = row.get("platform")
    if isinstance(platform, dict) and "author" in platform:
        returned.append(platform["author"])
    if not returned or any(not isinstance(value, str) or not value.strip() for value in returned):
        return "missing_author"
    if any(value != returned[0] for value in returned) or returned[0] not in authors:
        return "author_mismatch"
    return None


def placement_issues(row: dict, target: str, region: str | None) -> list[str]:
    """Shared resources can legitimately have a different owner. Preserve the evidence."""
    issues = []
    if "workspace_id" in row and row["workspace_id"] != target:
        issues.append("workspace_mismatch")
    if region is not None and "region" in row and row["region"] != region:
        issues.append("region_mismatch")
    return issues


def job_list_field(data: dict) -> str:
    # Older deployments use different wrappers. Never leave a second candidate
    # list unfiltered when the caller supplied an author.
    fields = [key for key in ("jobs", "items", "results", "data") if isinstance(data.get(key), list)]
    if len(fields) != 1:
        raise MLSpaceError("Expected a single job list. Coverage is unknown.")
    return fields[0]


def check_job_response(
    data: Any, *, action: str, target: str, values: dict, page_info: dict | None
) -> Any:
    """Check individual reads before formatting and before generating resource references."""
    region = values.get("region")
    cluster = values.get("cluster")
    if action == "get":
        if not isinstance(data, dict):
            return data
        issues = Counter(placement_issues(data, target, region))
    else:
        field = job_list_field(data) if isinstance(data, dict) else "jobs"
        rows = data[field] if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise MLSpaceError("Unexpected job list response. Coverage is unknown.")
        authors = values.get("job_author") or values.get("author")
        issues = Counter()
        kept = []
        for row in rows:
            if not isinstance(row, dict):
                issues["invalid_items"] += 1
                continue
            problem = author_problem(row, authors)
            if problem:
                issues[problem] += 1
                continue
            issues.update(placement_issues(row, target, region))
            if cluster is not None and "cluster" in row and row["cluster"] != cluster:
                issues["cluster_mismatch"] += 1
            kept.append(row)
        if not issues:
            return data
        data = {**data, field: kept} if isinstance(data, dict) else {"jobs": kept}
        # Continue at the provider offset, including discarded records.
        if page_info is not None:
            page_info["complete"] = False
            page_info["shown"] = min(page_info["shown"] or 0, len(kept))
    if not issues:
        return data
    return {
        **data,
        "complete": False,
        "_scope_issues": dict(issues),
        "_scope_note": (
            "Partial result. Unverified authors and invalid records are excluded. "
            "Check reported placement differences before acting. Counts are upstream totals. "
            "Absence and uniqueness are unverified."
        ),
    }
