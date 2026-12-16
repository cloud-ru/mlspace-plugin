"""Exercise scope selection through JSON-RPC, including the SDK argument parser."""
import json

import jsonschema
import pytest
import respx
from conftest import AUTH_URL, BASE_URL, make_settings
from mcp.shared.memory import create_connected_server_and_client_session as session
from test_workspace_context import multi_settings

from mlspace_mcp.server import build_server


def auth():
    respx.post(AUTH_URL).respond(200, json={"token": {"access_token": "synthetic"}})


@pytest.mark.parametrize("dry_run", [False, True])
@respx.mock
async def test_conflicting_workspace_never_reaches_even_lazy_auth(dry_run):
    mcp = build_server(multi_settings(readonly=False, dry_run=dry_run))
    async with session(mcp._mcp_server) as rpc:
        for action in ("autoshutdown_set", "autoshutdown_delete"):
            args = {"action": action, "confirm": True, "target": "alpha", "workspace_id": "B"}
            if action == "autoshutdown_set":
                args["body"] = {}
            result = await rpc.call_tool("mlspace_notebooks", args)
            assert result.isError and "workspace_id" in result.content[0].text
            assert not respx.calls


@respx.mock
async def test_workspace_preview_by_name_keeps_autofill():
    mcp = build_server(multi_settings(readonly=False, dry_run=True))
    async with session(mcp._mcp_server) as rpc:
        for ids in ({}, {"workspace_id": "A"}):
            result = await rpc.call_tool("mlspace_notebooks", {
                "action": "autoshutdown_delete", "target": "alpha", "confirm": True, **ids,
            })
            assert not result.isError
            preview = json.loads(result.content[0].text)
            assert preview["data"]["would_send"]["path"].endswith("/A")
            assert preview["request_context"]["target"] == "A"
        assert not respx.calls


@respx.mock
async def test_scope_errors_are_local_and_values_are_not_echoed():
    mcp = build_server(multi_settings())
    async with session(mcp._mcp_server) as rpc:
        for tool in (await rpc.list_tools()).tools:
            assert tool.inputSchema["additionalProperties"] is False, tool.name
        for name, args in [
            ("contexts", {"extra": "synthetic-private"}),
            ("jobs_overview", {"mine": True}),
            ("jobs_overview", {"author": " "}),
            ("jobs_overview", {"author": "null"}),
            ("jobs_overview", {"targets": "null"}),
            ("jobs_overview", {"target": "null"}),
            ("jobs_overview", {"job_author": ["a", "b"]}),
            ("jobs_overview", {"job_author": None}),
            ("jobs_overview", {"author": "a", "job_author": "synthetic-private"}),
            ("jobs_overview", {"target": "A", "targets": ["A", "B"]}),
            ("notebooks_overview", {"target": "A", "targets": ["B"]}),
            ("notebooks_overview", {"region": "synthetic-private"}),
            ("queue_inspect", {"queue_id": "q", "target": "A", "nodes": ["n"]}),
            ("jobs", {"target": "A", "action": "list", "region": "SR006", "job_author": []}),
            ("jobs", {"target": "A", "action": "list", "region": "SR006", "job_author": "[]"}),
            ("jobs", {"target": "A", "action": "list", "region": "SR006",
                      "author": "a", "job_author": ["b"]}),
            ("jobs", {"target": "A", "action": "list", "region": "SR006", "job_author": ["a", " "]}),
            ("jobs_v3", {"target": "A", "action": "list", "author": ["  "]}),
        ]:
            result = await rpc.call_tool("mlspace_" + name, args)
            assert result.isError, (name, args)
            assert "synthetic-private" not in str(result)
            assert not respx.calls, (name, args)


@respx.mock
async def test_aliases_never_broaden_scope_or_change_author_case():
    mcp = build_server(make_settings(workspaces=[
        {"id": k, "name": k.lower(), "project_name": "p", "api_key": "synthetic"} for k in ["A", "B"]
    ]))
    auth()
    respx.get(BASE_URL + "/public/v2/configs").respond(200, json={"regions": [{"key": "SR006"}]})
    respx.get(BASE_URL + "/public/v2/workspaces/v3/A/allocations").respond(200, json=[])
    jobs = respx.get(BASE_URL + "/public/v2/jobs").respond(200, json={"jobs": [], "count": 0})
    v3 = respx.get(BASE_URL + "/public/v3/jobs").respond(200, json={"jobs": [], "total": 0})
    nb = respx.get(BASE_URL + "/public/v2/notebooks/v2/notebooks").respond(200, json={"notebooks": []})
    async with session(mcp._mcp_server) as rpc:
        for name, args in [
            ("jobs_overview", {"target": "A", "job_author": [" User@example.test "]}),
            ("jobs_overview", {"targets": ["A"], "author": " User@example.test "}),
            ("jobs", {"target": "A", "action": "list", "region": "SR006", "author": "User@example.test"}),
            ("jobs", {"target": "A", "action": "list", "region": "SR006",
                      "job_author": '["User@example.test"]'}),
            ("jobs_v3", {"target": "A", "action": "list", "job_author": ["User@example.test"]}),
            ("notebooks_overview", {"target": "A"}),
        ]:
            result = await rpc.call_tool("mlspace_" + name, args)
            assert not result.isError, result
        assert nb.call_count == 1 and jobs.call_count == 4 and v3.call_count == 1
        assert v3.calls.last.request.url.params.get_list("author") == ["User@example.test"]
        for call in jobs.calls:
            assert call.request.url.params.get_list("job_author") == ["User@example.test"]
        assert all(c.request.headers["x-workspace-id"] == "A" for c in respx.calls[1:])


@respx.mock
async def test_structured_helpers_keep_the_same_json_text_and_partial_evidence():
    mcp = build_server(make_settings())
    auth()
    respx.get(BASE_URL + "/public/v2/configs").respond(200, json={"regions": [{"key": "SR006"}]})
    respx.get(BASE_URL + "/public/v2/workspaces/v3/ws-1/allocations").respond(403)
    jobs = respx.get(BASE_URL + "/public/v2/jobs").respond(
        200, json={"count": 1, "jobs": [{"job_name": "train"}]})
    respx.get(BASE_URL + "/public/v2/notebooks/v2/notebooks").respond(200, json={"notebooks": []})
    respx.get(url__regex=r".*/public/v2/queues/q.*").respond(403)
    async with session(mcp._mcp_server) as rpc:
        tools = {t.name: t for t in (await rpc.list_tools()).tools}
        for name in ("contexts", "jobs_overview", "notebooks_overview", "queue_inspect"):
            tool = tools["mlspace_" + name]
            args = {"queue_id": "q"} if name == "queue_inspect" else {}
            result = await rpc.call_tool(tool.name, args)
            assert not result.isError, result
            data = result.structuredContent
            assert data == json.loads(result.content[0].text)
            jsonschema.validate(data, tool.outputSchema)
            if name == "contexts":
                assert data["workspaces"][0]["id"] == "ws-1"
            elif name == "jobs_overview":
                assert data["items"][0]["data"]["job_name"] == "train"
                assert not data["complete"] and data["failures"][0]["retryable"] is False
                assert data["guidance"]["next_action"] == "report_partial_results"
                assert "Stop this search" in data["guidance"]["access_denied_advice"]
        assert jobs.call_count == 1
