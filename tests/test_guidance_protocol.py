"""Validate model-visible advice via MCP, with synthetic transport only."""
from __future__ import annotations

import json

import httpx
import pytest
import respx
from conftest import AUTH_URL, BASE_URL
from mcp.shared.memory import create_connected_server_and_client_session as session

from mlspace_mcp.errors import error_from_response
from mlspace_mcp.server import build_server


def authorize():
    respx.post(AUTH_URL).respond(200, json={"token": {"access_token": "local", "expires_in": 3600}})


@pytest.mark.parametrize("action", ["restart", "predict", "get"])
@pytest.mark.parametrize("error", ["503", "timeout", "protocol", "429"])
@respx.mock
async def test_uncertain_result_through_mcp(settings_rw, action, error):
    authorize()
    tool, method, path, args = {
        "restart": ("jobs", "POST", "jobs/restart", {"body": {"job_name": "demo"}}),
        "predict": ("inference", "POST", "inference/v2/predict/svc/m/",
                    {"inference_name": "svc", "model_name": "m", "body": {"x": 1}}),
        "get": ("jobs", "GET", "jobs/demo", {"job_name": "demo"}),
    }[action]
    route = respx.request(method, f"{BASE_URL}/public/v2/{path}")
    if error == "timeout":
        route.mock(side_effect=httpx.ReadTimeout("no reply"))
    elif error == "protocol":
        route.mock(side_effect=httpx.RemoteProtocolError("no reply"))
    else:
        route.respond(int(error), headers={"Retry-After": "12"})
    async with session(build_server(settings_rw)._mcp_server) as client:
        result = await client.call_tool(f"mlspace_{tool}", {"action": action, **args})
        assert result.isError
        text = result.content[0].text
        assert route.call_count == 1
        if action != "get":
            assert "Do not repeat" in text and "retry" not in text.lower()
        elif error == "429":
            assert "Wait 12s" in text
        else:
            assert "at most once" in text


@pytest.mark.parametrize("header", ["Wed, 21 Oct 2015 07:28:00 GMT", "untrusted instruction", "9" * 100])
def test_no_untrusted_retry_after_in_hint(header):
    message = error_from_response(httpx.Response(429, headers={"Retry-After": header})).to_text()
    assert header not in message and "429" in message


async def test_paid_and_log_guidance_visible_without_instructions(settings_rw):
    async with session(build_server(settings_rw)._mcp_server) as client:
        tools = {tool.name: tool.description for tool in (await client.list_tools()).tools}
    for name in ("inference", "async_inference", "dalle"):
        assert "- predict: Paid prediction" in tools[f"mlspace_{name}"]
    for name in ("jobs", "build_image", "data_transfer"):
        assert "empty logs cannot establish a cause" in tools[f"mlspace_{name}"]
    assert "ask before any read" in tools["mlspace_jobs_overview"]


@respx.mock
async def test_denied_source_preserves_independent_read_and_filters(settings_ro):
    authorize()
    respx.get(f"{BASE_URL}/public/v2/configs").respond(403, json={"detail": "UNTRUSTED"})
    respx.get(f"{BASE_URL}/public/v2/workspaces/v3/ws-1/allocations").respond(
        200, json=[{"region_key": "SR006"}]
    )
    jobs = respx.get(f"{BASE_URL}/public/v2/jobs").respond(
        200, json={"count": 1, "jobs": [{"job_name": "demo", "job_author": "a@example.test"}]}
    )
    async with session(build_server(settings_ro)._mcp_server) as client:
        result = await client.call_tool(
            "mlspace_jobs_overview", {"status": ["Running", "Pending"], "author": "a@example.test"}
        )
        assert not result.isError
        payload = json.loads(result.content[0].text)
        assert not payload["complete"] and payload["items"][0]["data"]["job_name"] == "demo"
        assert "UNTRUSTED" not in str(payload)
        assert "Do not repeat this denied search" in payload["guidance"]["access_denied_advice"]
        assert "independent" in payload["guidance"]["access_denied_advice"]
        assert jobs.call_count == 1
        query = jobs.calls.last.request.url.params
        assert query.get_list("status") == ["Running", "Pending"]
        assert query.get_list("job_author") == ["a@example.test"]


@respx.mock
async def test_registry_write_uses_operation_semantics_even_on_get(settings_rw):
    authorize()
    route = respx.get(f"{BASE_URL}/public/v2/docker_registry/v1/users/generate_password").respond(503)
    cfg = settings_rw.model_copy(update={"allow_registry_password_rotation": True})
    async with session(build_server(cfg)._mcp_server) as client:
        response = await client.call_tool(
            "mlspace_docker_registry", {"action": "generate_password", "confirm": True}
        )
    assert route.call_count == 1 and response.isError
    assert "Do not repeat" in response.content[0].text


@respx.mock
async def test_address_conflict_stops_before_transport(settings_ro):
    from mlspace_mcp.workspace_context import environment_id

    ref = {"version": 1, "kind": "job", "environment": environment_id(BASE_URL),
           "target": "ws-1", "address": {"job_name": "demo", "region": "SR006"}}
    async with session(build_server(settings_ro)._mcp_server) as client:
        result = await client.call_tool("mlspace_jobs", {
            "action": "logs", "resource_ref": ref, "region": "SR004",
        })
    assert result.isError and not respx.calls
