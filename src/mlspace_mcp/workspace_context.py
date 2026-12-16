"""A fixed selected catalogue and independent, lazily initialized HTTP clients."""
from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from .auth import TokenManager
from .client import MLSpaceClient
from .config import Settings
from .errors import MLSpaceError


def normalized_endpoint(endpoint: str) -> str:
    parsed = urlsplit(endpoint)
    host = (parsed.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"
    port = parsed.port
    if port and (parsed.scheme.lower(), port) not in {("https", 443), ("http", 80)}:
        host += f":{port}"
    return urlunsplit((parsed.scheme.lower(), host, parsed.path.rstrip("/"), "", ""))


def environment_id(endpoint: str) -> str:
    return "mlspace:" + hashlib.sha256(normalized_endpoint(endpoint).encode()).hexdigest()


@dataclass(frozen=True)
class WorkspaceSelection:
    id: str
    name: str
    project_name: str
    api_key: str = field(default="", repr=False)
    namespace: str = ""

    def public(self) -> dict[str, str]:
        return {"id": self.id, "name": self.name, "project_name": self.project_name}


def selected_workspaces(settings: Settings) -> tuple[WorkspaceSelection, ...]:
    if settings.workspaces:
        return tuple(WorkspaceSelection(
            item.id, item.name, item.project_name,
            item.api_key.get_secret_value() if item.api_key else "",
            settings.namespace if len(settings.workspaces) == 1
            and item.id == settings.workspace_id else "",
        ) for item in settings.workspaces)
    return (WorkspaceSelection(settings.workspace_id, settings.workspace_id, "",
                               settings.api_key.get_secret_value(), settings.namespace),)


def select_target(selected: tuple[WorkspaceSelection, ...], target: str | None) -> WorkspaceSelection:
    if target is None:
        if len(selected) == 1:
            return selected[0]
        raise MLSpaceError("Choose target from mlspace_contexts; several workspaces are configured.")
    by_id = [item for item in selected if item.id == target]
    matches = by_id or [item for item in selected if item.name == target]
    if len(matches) > 1:
        raise MLSpaceError("Workspace target is ambiguous; use a configured workspace ID.")
    if not matches:
        raise MLSpaceError("Workspace target is not configured; see mlspace_contexts.")
    return matches[0]


def validate_workspace_scope(
    selected: tuple[WorkspaceSelection, ...], target: str, values: dict[str, Any],
) -> None:
    """Single addresses must agree. Multi-ID filters and assignments may span the selection."""
    allowed = {item.id for item in selected}
    for params in (values, values.get("body")):
        if not isinstance(params, dict):
            continue
        if params.get("workspace_id") is not None and params["workspace_id"] != target:
            raise MLSpaceError(
                "Explicit workspace_id conflicts with the selected target.",
                hint="Use the selected workspace ID or omit workspace_id for automatic selection.",
            )
        org = params.get("org_structure")
        if isinstance(org, dict) and org.get("type") == "workspace" and org.get("id") != target:
            raise MLSpaceError("org_structure.id must match the selected workspace ID.")
        if "workspace_ids" in params:
            ids = params["workspace_ids"]
            if not isinstance(ids, list) or not ids or any(
                not isinstance(item, str) or item not in allowed for item in ids
            ):
                raise MLSpaceError("workspace_ids must contain only connected IDs from mlspace_contexts.")


class WorkspaceVisibility:
    """Enforce the saved catalogue on structured ownership fields in shared results."""

    def __init__(self, selected: tuple[WorkspaceSelection, ...]):
        self.ids = {ws.id for ws in selected}
        self.labels = self.ids | {ws.name for ws in selected}

    def contains(self, row: Any) -> bool:
        if not isinstance(row, dict):
            return True
        owner = row.get("workspace_id")
        org = row.get("org_structure")
        if isinstance(org, dict) and org.get("type") == "workspace":
            if not self._known(org.get("id")):
                return False
        if owner is not None and not self._known(owner):
            return False
        workspace = row.get("workspace")
        if isinstance(workspace, dict):
            return self._known(workspace.get("id", workspace.get("workspace_id")))
        if workspace is None:
            workspace = row.get("workspace_name")
        if owner is None and isinstance(workspace, str) and workspace:
            return workspace in self.labels
        return True

    def _known(self, value: Any) -> bool:
        return isinstance(value, str) and value in self.ids

    def filter_result(self, data: Any, page: dict | None) -> Any:
        """Filter before creating references. Advance pagination by the original row count."""
        omitted = False

        def visit(value: Any, key: str = "") -> Any:
            nonlocal omitted
            if isinstance(value, list):
                kept = []
                for item in value:
                    if key in ("workspaces", "workspace_ids"):
                        ident = item.get("id", item.get("workspace_id")) if isinstance(item, dict) else item
                        visible = self._known(ident)
                    else:
                        visible = self.contains(item)
                    if visible:
                        kept.append(visit(item))
                    else:
                        omitted = True
                return kept
            if isinstance(value, dict):
                if not self.contains(value):
                    raise MLSpaceError("Cannot return a resource from an unselected workspace.")
                return {k: visit(v, k) for k, v in value.items()}
            return value

        result = visit(data)
        if not omitted:
            return data
        if isinstance(result, list):
            result = {"items": result}
        if page is not None:
            page["complete"] = False
            for key in ("jobs", "notebooks", "playgrounds", "tensorboards", "items", "results", "data"):
                if isinstance(result.get(key), list):
                    page["shown"] = min(page["shown"] or 0, len(result[key]))
                    break
        return {
            **result,
            "complete": False,
            "_scope_note": "Some records were withheld by workspace selection. Upstream counts may include them.",
        }


class WorkspaceClients:
    """Resolve clients within the fixed catalogue without switching credentials."""

    def __init__(self, settings: Settings, http: httpx.AsyncClient, tokens: TokenManager):
        self.selected = selected_workspaces(settings)
        self.visibility = WorkspaceVisibility(self.selected)
        if len(self.visibility.ids) != len(self.selected):
            raise MLSpaceError("Duplicate configured workspace IDs.")
        self.endpoint = normalized_endpoint(settings.base_url)
        self.environment = environment_id(self.endpoint)
        self._http = http
        self._tokens = tokens
        self._clients: dict[str, MLSpaceClient] = {}
        self._locks = {item.id: asyncio.Lock() for item in self.selected}

    def select(self, target: str | None) -> WorkspaceSelection:
        """Resolve membership without HTTP; use before validating operation addresses."""
        return select_target(self.selected, target)

    async def list_selected(self, target: str | None, customer_id: str | None) -> dict:
        """Never expose the credential-wide directory or its counts to an MCP caller."""
        rows = self.selected if target is None else (self.select(target),)
        if customer_id is not None:
            if not customer_id.strip():
                raise MLSpaceError("Provide a non-empty customer_id.")
            # The saved catalogue has no customer IDs. Use the API only for membership.
            client = await self.resolve(target)
            data = await client.request("GET", "/public/v2/workspaces/v3/",
                                        params={"customer_id": customer_id})
            spaces = data.get("workspaces") if isinstance(data, dict) else None
            if not isinstance(spaces, list) or any(
                not isinstance(row, dict) or not isinstance(row.get("id"), str) for row in spaces
            ):
                raise MLSpaceError("Could not verify the customer filter for selected workspaces.")
            ids = {row["id"] for row in spaces}
            rows = tuple(row for row in rows if row.id in ids)
        return {
            "workspaces": [row.public() for row in rows],
            "scope": "selected_only",
            "account_total": None,
            "_scope_note": (
                "Only the saved plugin selection is shown. The service account total is unknown. "
                "Report the connected count separately and say that account-wide access cannot be determined."
            ),
        }

    async def resolve(self, target: str | None) -> MLSpaceClient:
        selection = self.select(target)
        async with self._locks[selection.id]:
            if selection.id not in self._clients:
                key = selection.api_key
                if not key:
                    bootstrap = MLSpaceClient(self._http, self._tokens, base_url=self.endpoint,
                                              api_key="", workspace_id=selection.id)
                    data = await bootstrap.request("GET", "/public/v2/workspaces/v1/x_api_key")
                    resolved_key = data.get("x-api-key") if isinstance(data, dict) else None
                    if not isinstance(resolved_key, str) or not resolved_key.strip():
                        raise MLSpaceError("API key unavailable for the selected workspace.")
                    key = resolved_key
                self._clients[selection.id] = MLSpaceClient(
                    self._http, self._tokens, base_url=self.endpoint, api_key=key,
                    workspace_id=selection.id, namespace=selection.namespace,
                )
            return self._clients[selection.id]
