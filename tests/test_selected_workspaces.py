"""Protocol checks for the workspace selection made by setup."""

import json

import pytest
import respx
from conftest import AUTH_URL, BASE_URL, make_settings
from mcp.shared.memory import create_connected_server_and_client_session as session
from test_workspace_context import multi_settings

from mlspace_mcp.server import build_server


def auth():
    respx.post(AUTH_URL).respond(200, json={"token": {"access_token": "test", "expires_in": 3600}})


@respx.mock
@pytest.mark.parametrize("multi", [False, True])
async def test_both_catalogues_are_local_and_only_show_saved_workspaces(multi):
    settings = multi_settings() if multi else make_settings(api_key="")
    async with session(build_server(settings)) as rpc:
        contexts = await rpc.call_tool("mlspace_contexts", {})
        expected = contexts.structuredContent["workspaces"]
        assert [w["id"] for w in expected] == (["A", "B"] if multi else ["ws-1"])
        for target in (None, expected[0]["name"]):
            args = {"action": "list"}
            if target:
                args["target"] = target
            result = await rpc.call_tool("mlspace_workspaces", args)
            assert not result.isError
            data = json.loads(result.content[0].text)
            assert data["workspaces"] == (expected[:1] if target else expected)
            assert data["scope"] == "selected_only" and data["account_total"] is None
        bad = await rpc.call_tool("mlspace_workspaces", {"action": "list", "target": "outside"})
        assert bad.isError and not respx.calls


@respx.mock
async def test_customer_filter_can_narrow_but_never_expand_catalogue():
    auth()
    route = respx.get(BASE_URL + "/public/v2/workspaces/v3/", params={"customer_id": "client"}).respond(
        200, json={"workspaces": [{"id": "outside", "name": "Hidden"}, {"id": "ws-1"}],
                   "total": 2, "other": "Hidden"})
    async with session(build_server(make_settings())) as rpc:
        result = await rpc.call_tool("mlspace_workspaces", {"action": "list", "customer_id": "client"})
    assert route.called and not result.isError and "Hidden" not in str(result)
    data = json.loads(result.content[0].text)
    assert data["workspaces"] == [{"id": "ws-1", "name": "ws-1", "project_name": ""}]
    assert "total" not in data and data["account_total"] is None


@respx.mock
@pytest.mark.parametrize("multi", [False, True])
async def test_scalar_ids_must_match_the_request_workspace_before_http(multi):
    settings = multi_settings() if multi else make_settings(api_key="")
    async with session(build_server(settings)) as rpc:
        for tool, action, extra in [
            ("workspaces", "get", {}),
            ("workspaces", "get_api_key", {"confirm": True, "reveal_secret": True}),
            ("workspaces", "status", {}),
            ("workspaces", "users", {}),
            ("workspaces", "allocations", {}),
            ("workspaces", "allocation_queues", {"allocation_id": "alloc"}),
            ("notebooks", "autoshutdown_get", {}),
            ("queues", "list", {"allocation_id": "alloc"}),
        ]:
            args = {"action": action, "workspace_id": "B", **extra}
            if multi:
                args["target"] = "alpha"
            out = await rpc.call_tool("mlspace_" + tool, args)
            assert out.isError and "workspace_id" in out.content[0].text, (tool, action)
            assert not respx.calls


@respx.mock
@pytest.mark.parametrize("dry_run", [True, False])
async def test_scope_in_body_and_array_filters_checked_before_dispatch(dry_run):
    async with session(build_server(multi_settings(readonly=False, dry_run=dry_run))) as rpc:
        for tool, args in [
            ("queues", {"action": "assign_workspace", "queue_id": "q",
                        "body": {"workspace_ids": ["A", "outside"]}}),
            ("queues", {"action": "awaiting_launch_resources", "queue_id": "q",
                        "workspace_ids": ["B", "outside"], "priority": "low", "limit": 1, "offset": 0}),
            ("data_transfer", {"action": "create_connector", "body": {"workspace_id": "B"}}),
        ]:
            result = await rpc.call_tool("mlspace_" + tool, {"target": "A", **args})
            assert result.isError and "workspace_id" in result.content[0].text
        assert not respx.calls


@respx.mock
async def test_selected_ids_in_queue_filter_are_preserved():
    settings = multi_settings()
    settings.workspaces[0].api_key = settings.api_key
    auth()
    route = respx.get(BASE_URL + "/public/v2/queues/q/awaiting-launch-resources").respond(
        200, json={"items": [], "count": 0})
    async with session(build_server(settings)) as rpc:
        result = await rpc.call_tool("mlspace_queues", {
            "target": "alpha", "action": "awaiting_launch_resources", "queue_id": "q",
            "priority": "low", "limit": 1, "offset": 0, "workspace_ids": ["A", "B"]})
    assert not result.isError
    req = route.calls.last.request
    assert req.headers["x-workspace-id"] == "A"
    assert req.url.params.get_list("workspace_ids") == ["A", "B"]


@respx.mock
async def test_invalid_inventory_selection_cannot_start_partial_lookup():
    async with session(build_server(multi_settings())) as rpc:
        for tool in ["jobs_overview", "notebooks_overview", "queue_inspect"]:
            args = {"targets": ["A", "outside"]}
            if tool == "queue_inspect":
                args.update(target="A", queue_id="q")
            result = await rpc.call_tool("mlspace_" + tool, args)
            assert result.isError and "configured" in result.content[0].text
            assert not respx.calls


@respx.mock
async def test_namespace_override_cannot_change_workspace():
    settings = make_settings(namespace="trusted", readonly=False, dry_run=True)
    async with session(build_server(settings)) as rpc:
        for tool in ("notebooks", "tensorboards"):
            result = await rpc.call_tool("mlspace_" + tool, {
                "action": "create", "namespace": "elsewhere", "body": {}})
            assert result.isError and "namespace" in result.content[0].text
            assert not respx.calls


@respx.mock
async def test_organization_link_to_unselected_workspace_is_local_error():
    async with session(build_server(multi_settings(readonly=False, dry_run=True))) as rpc:
        result = await rpc.call_tool("mlspace_queues", {
            "action": "assign", "queue_id": "q", "target": "alpha",
            "body": {"org_structure": {"id": "outside", "type": "workspace"}}})
        assert result.isError and "org_structure" in result.content[0].text
        assert not respx.calls


@respx.mock
async def test_foreign_rows_hidden_in_both_channels_and_overview_without_losing_offset():
    settings = multi_settings()
    settings.workspaces[0].api_key = settings.api_key
    auth()
    respx.get(BASE_URL + "/public/v2/configs").respond(200, json={"regions": [{"key": "SR006"}]})
    respx.get(BASE_URL + "/public/v2/workspaces/v3/A/allocations").respond(200, json=[])
    respx.get(BASE_URL + "/public/v2/jobs").respond(200, json={"count": 2, "jobs": [
        {"job_name": "connected", "workspace_id": "A"},
        {"job_name": "concealed", "workspace_id": "outside"},
    ]})
    async with session(build_server(settings)) as rpc:
        for fmt in ("json", "markdown"):
            result = await rpc.call_tool("mlspace_jobs", {
                "target": "A", "action": "list", "limit": 2, "region": "SR006",
                "include_page_info": True, "response_format": fmt})
            assert not result.isError and "concealed" not in str(result) and "outside" not in str(result)
            typed = result.structuredContent
            assert [r["target"] for r in typed["resource_refs"]] == ["A"]
            page = typed["result"]["page_info"]
            assert not page["complete"] and page["shown"] == 1 and page["received"] == 2
            assert page["next"]["offset"] == 2
        result = await rpc.call_tool("mlspace_jobs_overview", {"targets": ["A"]})
        assert not result.isError and "concealed" not in str(result) and "outside" not in str(result)
        data = result.structuredContent
        assert len(data["items"]) == 1 and not data["complete"]
        assert not data["guidance"]["can_confirm_absence"]
        assert data["checked_scope"][-1]["next_offset"] == 2


@respx.mock
async def test_queue_assignments_do_not_disclose_other_workspaces():
    auth()
    respx.get(BASE_URL + "/public/v2/allocations/a/assignments").respond(200, json=[
        {"org_structure": {"type": "workspace", "id": "outside"}, "name": "concealed"},
        {"org_structure": {"type": "workspace", "id": "ws-1"}, "name": "connected"},
    ])
    async with session(build_server(make_settings())) as rpc:
        reply = await rpc.call_tool("mlspace_allocations", {"action": "list_assignments", "allocation_id": "a"})
    assert not reply.isError and "concealed" not in str(reply) and "outside" not in str(reply)
    data = json.loads(reply.content[0].text)
    assert not data["complete"] and data["items"][0]["name"] == "connected"
