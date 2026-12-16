"""Protocol-level checks for the MLSpace 3.2.7 migration. No external requests."""

from __future__ import annotations

import json

import pytest
import respx
from conftest import AUTH_URL, BASE_URL, make_settings
from mcp.shared.memory import create_connected_server_and_client_session as session

from mlspace_mcp.server import build_server


@pytest.fixture
def api():
    with respx.mock(assert_all_called=False) as mock:
        mock.post(AUTH_URL).respond(200, json={"token": {"access_token": "mock"}})
        yield mock


def server(**kw):
    return build_server(make_settings(readonly=kw.pop("readonly", False), namespace="lab", **kw))


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
async def test_redirect_is_error_not_empty_success(api, code):
    route = api.get(BASE_URL + "/public/v2/jobs/foo").respond(code, headers={"Location": "/other"})
    async with session(server()) as client:
        result = await client.call_tool("mlspace_jobs", {"action": "get", "job_name": "foo"})
    assert result.isError and str(code) in result.content[0].text
    assert route.call_count == 1 and len(api.calls) == 2


async def test_snapshot_log_and_reject_irrelevant_filter(api):
    logs = api.get(BASE_URL + "/public/v2/jobs/foo/logs").respond(200, text="ok")
    async with session(server()) as client:
        for args in [{"job_name": "foo"}, {"wrong_filter": "x"}, {"verbose": False}]:
            result = await client.call_tool(
                "mlspace_jobs", {"action": "list", "region": "SR006", **args}
            )
            assert result.isError and not api.calls
        result = await client.call_tool(
            "mlspace_jobs", {"action": "logs", "job_name": "foo", "region": "SR006"}
        )
        assert not result.isError, result
    assert logs.calls.last.request.url.params["stream"] == "false"


async def test_readonly_blocks_predict_even_in_compatibility_mode(api):
    async with session(
        server(readonly=True, enabled_domains="inference,dalle,async_inference")
    ) as client:
        ts = [t for t in (await client.list_tools()).tools if t.name != "mlspace_contexts"]
        assert len(ts) == 3
        for t in ts:
            assert t.annotations.readOnlyHint
            assert "predict" not in t.inputSchema["properties"]["action"].get("enum", [])
            assert (await client.call_tool(t.name, {"action": "predict"})).isError
    assert not api.calls


async def test_explicit_force_requires_confirmation_before_any_http(api):
    route = api.post(BASE_URL + "/public/v2/queues/q/nodes").respond(200, json={"success": True})
    async with session(server()) as client:
        args = {
            "action": "add_nodes",
            "queue_id": "q",
            "body": {"nodes": ["unit"], "force_withdrawal": True},
        }
        r = await client.call_tool("mlspace_queues", args)
        assert r.isError and "confirm" in r.content[0].text and not api.calls
        assert not (await client.call_tool("mlspace_queues", dict(args, confirm=True))).isError
        args["body"]["force_withdrawal"] = False
        assert not (await client.call_tool("mlspace_queues", args)).isError
    assert route.call_count == 2


async def test_multipart_body_and_honest_dry_run(api):
    url = BASE_URL + "/public/v2/build-image/jobs"
    build = api.post(url).respond(200, json={"job_name": "image"})
    args = {
        "action": "run",
        "body": {"from_image": "example.com/x:v1", "requirements": "demo==1.0\n"},
    }
    async with session(server(dry_run=True)) as client:
        assert (
            await client.call_tool("mlspace_build_image", {"action": "run", "body": {}})
        ).isError
        r = await client.call_tool("mlspace_build_image", args)
        assert not r.isError and "multipart/form-data" in r.content[0].text
        assert "demo==1.0" not in r.content[0].text and not api.calls
    async with session(server()) as client:
        assert not (await client.call_tool("mlspace_build_image", args)).isError
    req = build.calls.last.request
    assert req.headers["content-type"].startswith("multipart/form-data; boundary=")
    assert b'name="from_image"' in req.content and b"example.com/x:v1" in req.content
    assert b'name="requirements"; filename="requirements.txt"' in req.content
    assert b"demo==1.0\n" in req.content


async def test_notebook_users_region_and_ref(api):
    route = api.get(BASE_URL + "/public/v2/notebooks/v2/lab/foo/users").respond(200, json=[])
    async with session(server()) as c:
        args = {"action": "users_list", "notebook_name": "foo"}
        assert (await c.call_tool("mlspace_notebooks", args)).isError
        assert not api.calls
        ctx = json.loads((await c.call_tool("mlspace_contexts", {})).content[0].text)
        ref = {
            "version": 1,
            "environment": ctx["environment"],
            "kind": "notebook",
            "target": "ws-1",
            "address": {"notebook_name": "foo", "namespace": "lab", "region": "SR006"},
        }
        assert (
            await c.call_tool("mlspace_notebooks", dict(args, resource_ref=ref, region="SR008"))
        ).isError
        assert not api.calls
        assert not (await c.call_tool("mlspace_notebooks", dict(args, resource_ref=ref))).isError
    assert route.calls.last.request.url.params["region"] == "SR006"


@pytest.mark.parametrize("action,method", [("users_set", "PUT"), ("users_revoke", "DELETE")])
async def test_users_writes_send_region(api, action, method):
    route = api.request(method, BASE_URL + "/public/v2/notebooks/v2/lab/foo/users").respond(204)
    async with session(server()) as c:
        args = {
            "action": action,
            "notebook_name": "foo",
            "body": {"user_ids": ["unit"]},
            "confirm": True,
        }
        assert (await c.call_tool("mlspace_notebooks", args)).isError
        assert not api.calls
        assert not (await c.call_tool("mlspace_notebooks", dict(args, region="SR006"))).isError
    req = route.calls.last.request
    assert req.url.params["region"] == "SR006" and json.loads(req.content) == args["body"]


async def test_jobs_v3_roundtrip(api):
    url = BASE_URL + "/public/v3/jobs"
    get = api.get(url).respond(200, json={"total": 1, "jobs": [{"id": "j"}]})
    create = api.post(url).respond(202, json={"id": "j"})
    api.get(url + "/j/params").respond(200, json={"environment": {"KEY": "hidden-value"}})
    api.get(url + "/j/status-history").respond(200, json={"id": "j", "status_history": []})
    api.get(url + "/j").respond(200, json={"id": "j", "status": "accepted"})
    restart = api.post(url + "/j/restart").respond(202, json={"id": "next-id"})
    body = {
        "cluster": "SR006",
        "image": "example.com/demo:v1",
        "script": "pwd",
        "workers": {"instance_type": "gpu"},
    }
    async with session(server()) as c:
        tool = "mlspace_jobs_v3"
        assert (
            await c.call_tool(tool, {"action": "create", "body": dict(body, script=" ")})
        ).isError
        assert not api.calls
        assert not (await c.call_tool(tool, {"action": "create", "body": body})).isError
        assert json.loads(create.calls.last.request.content) == body
        assert not (
            await c.call_tool(
                tool, {"action": "list", "status": ["a", "b"], "author": ["x", "y"], "offset": 0}
            )
        ).isError
        query = get.calls.last.request.url.params
        assert query.get_list("status") == ["a", "b"] and query.get_list("author") == ["x", "y"]
        for action in ("get", "status_history", "get_params", "restart"):
            r = await c.call_tool(tool, {"action": action, "job_id": "j"})
            assert not r.isError and "hidden-value" not in r.content[0].text
        assert "next-id" in r.content[0].text and not restart.calls.last.request.content


async def test_playgrounds_logs_and_patch(api):
    url = BASE_URL + "/public/v2/playgrounds/v1"
    listing = api.get(url).respond(200, json={"playgrounds": [], "count": 0})
    logs = api.get(url + "/app/logs/download").respond(200, text="line 1\nline 2")
    api.get(url + "/app").respond(
        200, json={"envs": [{"value": "hide-me"}], "s3_credentials": ["hide-it"]}
    )
    patch = api.patch(url + "/app").respond(200, json={"playground_id": "app"})
    async with session(server()) as c:
        tool = "mlspace_playgrounds"
        assert (await c.call_tool(tool, {"action": "delete", "playground_id": "app"})).isError
        assert not api.calls
        assert not (await c.call_tool(tool, {"action": "list", "limit": 500})).isError
        assert listing.calls.last.request.url.params["limit"] == "100"
        args = {"playground_id": "app"}
        result = await c.call_tool(tool, dict(args, action="get"))
        assert not result.isError and "hide-" not in result.content[0].text
        result = await c.call_tool(tool, dict(args, action="logs", asc=False))
        assert not result.isError and "line 2" in result.content[0].text
        assert logs.calls.last.request.url.params["asc"] == "false"
        result = await c.call_tool(tool, dict(args, action="update", body={"description": "demo"}))
        assert not result.isError and json.loads(patch.calls.last.request.content) == {
            "description": "demo"
        }


async def test_signed_snapshot_result(api):
    url = BASE_URL + "/public/v2/snapshots"
    api.post(url).respond(202, json={"id": "s", "status": "pending"})
    api.get(url + "/s/status").respond(
        200, json={"result": "https://example.com/private-link", "status": "ready"}
    )
    async with session(server()) as c:
        tool = "mlspace_snapshots"
        result = await c.call_tool(tool, {"action": "create", "body": {"cluster_key": "SR006"}})
        assert not result.isError and "pending" in result.content[0].text
        args = {"action": "status", "snapshot_id": "s"}
        r = await c.call_tool(tool, args)
        assert not r.isError and "private-link" not in r.content[0].text
        assert (await c.call_tool(tool, dict(args, reveal_secret=True))).isError
        r = await c.call_tool(tool, dict(args, reveal_secret=True, confirm=True))
        assert not r.isError and "private-link" in r.content[0].text


async def test_node_quota_and_filters(api):
    url = BASE_URL + "/public/v2/queues/q"
    put = api.put(url + "/node-count").respond(202, json={"success": True})
    pending = api.get(url + "/awaiting-launch-resources").respond(200, json={"items": []})
    spaces = [{"id": w, "name": w, "project_name": "p", "api_key": "test"} for w in ("w1", "w2")]
    async with session(server(workspaces=spaces)) as c:
        tool = "mlspace_queues"
        args = dict(queue_id="q", target="w1", action="set_node_count", body={"node_count": 0})
        assert (await c.call_tool(tool, args)).isError
        for n in [-1, True, "2"]:
            assert (
                await c.call_tool(tool, dict(args, body={"node_count": n}, confirm=True))
            ).isError
        page = dict(
            queue_id="q",
            action="awaiting_launch_resources",
            offset=0,
            limit=10,
            priority="high",
            type="Job",
            authors=["a", "b"],
            gpu_count_min=2,
            target="w1",
            workspace_ids=["w1", "w2"],
        )
        assert (await c.call_tool(tool, dict(page, gpu_count_max=1))).isError
        assert not api.calls
        assert not (await c.call_tool(tool, dict(args, confirm=True))).isError
        assert json.loads(put.calls.last.request.content) == {"node_count": 0}
        assert not (await c.call_tool(tool, page)).isError
        query = pending.calls.last.request.url.params
        assert query.get_list("authors") == ["a", "b"] and query.get_list("workspace_ids") == [
            "w1",
            "w2",
        ]


async def test_405_preserves_error_and_does_not_switch_catalog(api):
    route = api.get(BASE_URL + "/public/v2/instance_types/SR006/available").respond(
        405, json={"detail": "not allowed"}
    )
    async with session(server()) as c:
        r = await c.call_tool(
            "mlspace_resources", dict(action="instance_types", region="SR006", allocation_name="a")
        )
        assert r.isError and "405" in r.content[0].text
    assert route.call_count == 1 and len(api.calls) == 2


async def test_pagination_is_opt_in_and_does_not_invent_totals(api):
    url = BASE_URL + "/public/v3/jobs"
    data = {"total": 3, "jobs": [{"id": "1"}, {"id": "2"}]}
    api.get(url).respond(200, json=data)
    api.get(BASE_URL + "/public/v2/notebooks/v3/notebooks").respond(200, json={"notebooks": []})
    async with session(server()) as c:
        tool = "mlspace_jobs_v3"
        args = {"action": "list", "limit": 2}
        r = await c.call_tool(tool, args)
        assert json.loads(r.content[0].text) == data
        r = await c.call_tool(tool, dict(args, include_page_info=True))
        output = json.loads(r.content[0].text)
        assert output["data"] == data
        page = output["page_info"]
        assert (
            page["has_more"] and not page["complete"] and page["next"] == {"offset": 2, "limit": 2}
        )
        r = await c.call_tool("mlspace_notebooks", {"action": "list_v3", "include_page_info": True})
        page = json.loads(r.content[0].text)["page_info"]
        assert page["has_more"] is None and not page["complete"] and page["next"] is None


def test_pagination_is_conservative_with_inconsistent_or_truncated_pages():
    from mlspace_mcp.formatting import page_metadata

    rows = {"data": [1, 2], "total_count": 2}
    assert page_metadata(rows, {"page": 1, "page_size": 2}, 5)["complete"]
    assert not page_metadata(rows, {"page": 2, "page_size": 2}, 5)["complete"]
    assert not page_metadata(rows, {"page": 1, "page_size": 2}, 1)["complete"]
    assert page_metadata([1], {"page": 1, "page_size": 2}, 2)["has_more"] is None
    assert page_metadata({"jobs": [1], "total": 0}, {"limit": 1}, 5)["has_more"] is None


@pytest.mark.parametrize(
    "code,detail,hint",
    [
        (405, "PAYG operation not allowed", "PAYG restriction"),
        (409, "Queues not activated", "queue activation"),
        (422, "only multiuser", "access mode"),
    ],
)
def test_platform_guidance_only_when_response_identifies_cause(code, detail, hint):
    import httpx

    from mlspace_mcp.errors import error_from_response

    error = error_from_response(httpx.Response(code, json={"detail": detail}))
    assert error.status == code and hint in error.hint
    other = error_from_response(httpx.Response(code, json={"detail": "unrelated"}))
    assert hint not in (other.hint or "")


@pytest.mark.parametrize(
    "method,url,expected",
    [
        ("GET", "https://api.ai.cloud.ru/public/v3/jobs?limit=2", True),
        ("GET", "https://api.ai.cloud.ru/public/v2/notebooks/v2/notebook/abc", True),
        ("POST", "https://api.ai.cloud.ru/public/v2/service_auth", True),
        ("POST", "https://api.ai.cloud.ru/public/v3/jobs", False),
        (
            "GET",
            "https://api.ai.cloud.ru/public/v2/docker_registry/v1/users/generate_password",
            False,
        ),
        ("GET", "https://example.com/public/v3/jobs", False),
        ("GET", "http://api.ai.cloud.ru/public/v3/jobs", False),
    ],
)
def test_live_smoke_allowlist(method, url, expected):
    import httpx
    from smoke_readonly import permitted

    assert permitted(httpx.Request(method, url)) is expected
