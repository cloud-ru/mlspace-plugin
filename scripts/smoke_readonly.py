"""Explicit read-only integration check. Print status codes and fixed labels only."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
from pathlib import Path
from unittest.mock import patch

import httpx
from mcp.shared.memory import create_connected_server_and_client_session

from mlspace_mcp.config import load_settings
from mlspace_mcp.server import build_server
from mlspace_mcp.workspace_context import selected_workspaces

BASE = "https://api.ai.cloud.ru"
READS = re.compile(
    r"/public/(?:v2/(?:workspaces/v1/x_api_key|workspaces/v3/[^/]+/allocations|"
    r"notebooks/v3/notebooks|notebooks/v2/notebook/[^/]+|playgrounds/v1)|"
    r"v3/jobs(?:/[^/]+(?:/status-history)?)?)"
)


def permitted(request: httpx.Request) -> bool:
    url = request.url
    if (
        url.scheme != "https"
        or url.host != "api.ai.cloud.ru"
        or url.port is not None
        or url.userinfo
    ):
        return False
    if request.method == "POST":
        return url.path == "/public/v2/service_auth" and not url.query
    return request.method == "GET" and bool(READS.fullmatch(url.path))


async def run() -> int:
    path = os.getenv("MLSPACE_ENV_FILE")
    if not path or not await asyncio.to_thread(Path(path).is_file):
        raise ValueError("Provide MLSPACE_ENV_FILE")
    settings = load_settings()
    settings.require_credentials()
    if settings.base_url.rstrip("/") != BASE or len(selected_workspaces(settings)) != 1:
        raise ValueError("Expected one public MLSpace workspace")
    settings.readonly = settings.dry_run = True
    settings.timeout = 15
    statuses: list[int] = []
    failed = False
    send = httpx.AsyncClient.send

    async def guarded(client, request, **kwargs):
        if not permitted(request):
            raise RuntimeError("Request outside the smoke test scope")
        kwargs["follow_redirects"] = False
        response = await send(client, request, **kwargs)
        statuses.append(response.status_code)
        return response

    with patch.object(httpx.AsyncClient, "send", guarded):
        async with create_connected_server_and_client_session(build_server(settings)) as session:

            async def check(domain, action, *, collection=None, **args):
                nonlocal failed
                statuses.clear()
                result = await session.call_tool("mlspace_" + domain, dict(action=action, **args))
                data = None
                if not result.isError and result.content:
                    try:
                        data = json.loads(result.content[0].text)
                    except (AttributeError, ValueError):
                        pass
                ok = bool(statuses) and all(200 <= code < 300 for code in statuses)
                if collection:
                    ok = ok and isinstance(data, dict) and isinstance(data.get(collection), list)
                elif domain == "workspaces":
                    ok = ok and isinstance(data, list)
                else:
                    ok = ok and isinstance(data, dict)
                failed |= not ok
                print(
                    json.dumps({"tool": f"{domain}.{action}", "ok": ok, "http": statuses}),
                    flush=True,
                )
                return data[collection] if ok and collection else []

            await check("workspaces", "allocations")
            jobs = await check("jobs_v3", "list", collection="jobs", limit=2)
            if jobs and isinstance(jobs[0], dict) and jobs[0].get("id"):
                for action in ("get", "status_history"):
                    await check("jobs_v3", action, job_id=jobs[0]["id"])
            await check("playgrounds", "list", collection="playgrounds", limit=2)
            notebooks = await check("notebooks", "list_v3", collection="notebooks", limit=2)
            if notebooks and isinstance(notebooks[0], dict) and notebooks[0].get("uid"):
                await check("notebooks", "get_v2", notebook_uuid=notebooks[0]["uid"])
    return int(failed)


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        sys.exit(asyncio.run(run()))
    except Exception as exc:
        print(
            f"Read-only check unavailable ({type(exc).__name__}). Check MLSPACE_ENV_FILE and workspace scope.",
            file=sys.stderr,
        )
        sys.exit(2)
