"""Typed Jobs results projected only from the redacted, bounded text response."""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .job_scope import job_list_field


class JobStatus(BaseModel):
    model_config = ConfigDict(extra="allow")
    phase: str
    reason: str | None = None
    details: list[Any] | None = None


class JobPlatform(BaseModel):
    model_config = ConfigDict(extra="allow")
    author: str | None = None
    namespace: str | None = None


class Job(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str | int | None = None
    job_name: str | None = None
    name: str | None = None
    job_author: str | None = None
    author: str | None = None
    status: str | JobStatus | None = None
    platform: JobPlatform | None = None
    region: str | None = None
    cluster: str | None = None
    workspace_id: str | None = None


class JobPage(BaseModel):
    model_config = ConfigDict(extra="allow")
    # Text-only clients receive a trailing omission marker when a list is capped.
    jobs: list[Job | str]
    count: int | None = None
    total: int | None = None
    complete: bool | None = None


class PageInfo(BaseModel):
    offset: int
    limit: int
    received: int | None
    shown: int | None
    total: int | None
    output_truncated: bool
    has_more: bool | None
    next: dict[str, int] | None
    complete: bool


class LogMetadata(BaseModel):
    model_config = ConfigDict(extra="allow")
    content_trust: Literal["untrusted"]
    output_truncated: bool
    original_bytes: int
    notes: list[str]


class JobLog(BaseModel):
    metadata: LogMetadata
    log: str | dict[str, Any] | list[Any] | None
    log_excerpt: str | None = None


class JobListResult(BaseModel):
    action: Literal["list"]
    data: JobPage | list[Job | str]
    page_info: PageInfo | None = None


class JobGetResult(BaseModel):
    action: Literal["get"]
    data: Job


class JobLogsResult(BaseModel):
    action: Literal["logs"]
    data: JobLog


class OtherResult(BaseModel):
    # Preserve arbitrary platform acknowledgements, including scalar write results.
    action: Literal["list_nodes", "list_pods", "get_params", "get_preemptors",
                    "status_history", "run", "create", "restart", "delete"]
    data: Any


class JobsResult(BaseModel):
    result: Annotated[
        JobListResult | JobGetResult | JobLogsResult | OtherResult, Field(discriminator="action")
    ]
    request_context: dict[str, str] | None = None
    resource_refs: list[dict[str, Any]] | None = None
    address_note: str | None = None


def _decode(text: str) -> Any:
    if text.startswith("```json\n") and text.endswith("\n```"):
        text = text[8:-4]
    if text.startswith(("{", "[")):
        try:
            return json.loads(text)
        except ValueError:
            pass
    return text


def job_result(text: str, action: str, *, multi: bool, paged: bool) -> CallToolResult:
    """Preserve the existing text channel including Markdown and workspace envelopes."""
    data = _decode(text)
    result: dict[str, Any] = {"action": action}
    payload: dict[str, Any] = {"result": result}
    if multi:
        for key in ("request_context", "resource_refs", "address_note"):
            if key in data:
                payload[key] = data[key]
        data = data["data"]
        if isinstance(data, str) and data.startswith("```json\n"):
            data = _decode(data)
    if paged:
        result["page_info"] = data["page_info"]
        data = data["data"]
    if action == "list" and isinstance(data, dict):
        field = job_list_field(data)
        if field != "jobs":
            data["jobs"] = data.pop(field)
    result["data"] = data
    try:
        JobsResult.model_validate(payload, strict=True)
    except ValidationError:
        # Do not include input values in validation errors returned to the client.
        raise ToolError("Unexpected Jobs response shape. Results are unverified.") from None
    return CallToolResult(content=[TextContent(type="text", text=text)], structuredContent=payload)
