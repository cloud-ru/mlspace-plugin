"""Validate scope before FastMCP can drop extra keys or coerce optional filters."""

from __future__ import annotations

import json
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError


def strict_inputs(mcp: FastMCP, name: str) -> None:
    # FastMCP 1.x generates an argument model and caches its JSON Schema separately.
    tool = mcp._tool_manager.get_tool(name)
    assert tool is not None
    model = tool.fn_metadata.arg_model
    model.model_config["extra"] = "forbid"
    model.model_config["hide_input_in_errors"] = True
    model.model_rebuild(force=True)
    tool.parameters["additionalProperties"] = False


def _author(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or value.strip() == "null":
        raise ToolError("Provide a non-empty author identifier.")
    return value.strip()


def _authors(value: Any) -> list[str]:
    # FastMCP accepts JSON-encoded arrays from clients such as Claude Desktop.
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            raise ToolError("Provide a JSON array of author identifiers.") from None
    if not isinstance(value, list) or not value:
        raise ToolError("Provide a non-empty list of author identifiers.")
    return [_author(v) for v in value]


def normalize_input(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Accept only lossless spelling conversions. Never union two user scopes."""
    args = arguments.copy()

    # The SDK parses the string "null" as None, which would turn a scoped read
    # into the default all-workspace inventory.
    for key in ("target", "targets", "workspace_id", "workspace_ids"):
        if isinstance(args.get(key), str) and args[key].strip() == "null":
            raise ToolError(f"Provide a valid {key}.")

    def alias(source: str, dest: str, value: Any) -> None:
        if dest in args and args[dest] != value:
            raise ToolError(f"{source} conflicts with {dest}. Supply only {dest}.")
        del args[source]
        args[dest] = value

    if name in {"mlspace_jobs_overview", "mlspace_notebooks_overview"} and "target" in args:
        target = args["target"]
        if not isinstance(target, str) or not target.strip():
            raise ToolError("Provide one workspace ID or use targets with a list of IDs.")
        alias("target", "targets", [target])

    if name == "mlspace_jobs_overview":
        if "search" in args:
            raise ToolError(
                "jobs_overview has no search parameter. For multiple names use one overview "
                "and match items locally. Omit status unless requested. If a search was "
                "already denied, report available results and gaps now."
            )
        if "mine" in args:
            raise ToolError("Use author for personal jobs. Ask for the author before reading.")
        if args.get("author") is not None:
            args["author"] = _author(args["author"])
        if "job_author" in args:
            value = args["job_author"]
            if isinstance(value, list):
                if len(value) != 1:
                    raise ToolError("Use author with exactly one identifier per overview.")
                value = value[0]
            alias("job_author", "author", _author(value))
    elif name in {"mlspace_jobs", "mlspace_jobs_v3"} and args.get("action") == "list":
        field = "job_author" if name == "mlspace_jobs" else "author"
        other = "author" if field == "job_author" else "job_author"
        if args.get(field) is not None:
            args[field] = _authors(args[field])
        if other in args:
            value = args[other]
            alias(other, field, [_author(value)] if isinstance(value, str) else _authors(value))
    return args


class MLSpaceMCP(FastMCP):
    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        return await super().call_tool(name, normalize_input(name, arguments))
