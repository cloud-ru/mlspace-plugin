"""Structured helper results with the same JSON object for text-only clients."""

from __future__ import annotations

import json
from typing import Any, Literal

from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel


class Workspace(BaseModel):
    id: str
    name: str
    project_name: str


class Catalogue(BaseModel):
    environment: str
    endpoint: str
    workspaces: list[Workspace]


class Guidance(BaseModel):
    next_action: Literal["report_results", "report_partial_results", "narrow_scope"]
    can_confirm_absence: bool
    can_confirm_uniqueness: bool
    access_denied_advice: str | None = None


class Observation(BaseModel):
    source: str
    data: dict[str, Any]
    provenance: dict[str, Any]
    resource_ref: dict[str, Any] | None = None
    priority: str | None = None


class Failure(BaseModel):
    reason: str
    target: str | None = None
    source: str | None = None
    http_status: int | None = None
    retryable: bool


class Inventory(BaseModel):
    environment: str
    observed_at: str
    requested_scope: dict[str, Any]
    connected_contexts: list[Workspace]
    checked_scope: list[dict[str, Any]]
    failures: list[Failure]
    items: list[Observation]
    observed_count: int
    valid_count: int
    invalid_count: int
    output_truncated: bool
    fetch_complete: bool
    complete: bool
    budget_basis: str
    count_basis: str
    guidance: Guidance
    omitted_output: dict[str, Any] | None = None


class WorkloadInventory(Inventory):
    filtering_basis: dict[str, Any]


class QueueInventory(Inventory):
    cross_workspace_coverage: dict[str, str]
    interpretation: dict[str, str]
    candidates: dict[str, Any]


def structured(data: dict[str, Any]) -> CallToolResult:
    # FastMCP validates structuredContent against the annotated model. Keep
    # source-specific fields and the exact same JSON shape in the text channel.
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(data, ensure_ascii=False))],
        structuredContent=data,
    )
