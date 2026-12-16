"""Exercise the actual MCP wire format, query scope, and compatibility with 1.0.1."""
from __future__ import annotations

import json

import jsonschema
import pytest
import respx
from conftest import AUTH_URL, BASE_URL, make_settings
from mcp.shared.memory import create_connected_server_and_client_session as session

from mlspace_mcp.server import build_server


@pytest.fixture
def api():
    with respx.mock() as mock:
        mock.post(AUTH_URL).respond(200, json={"token": {"access_token": "test", "expires_in": 3600}})
        yield mock


def server(multi=False, **kwargs):
    if multi:
        kwargs["workspaces"] = [{"id": x, "name": x.lower(), "project_name": "example", "api_key": "mock"} for x in ("A", "B")]
    return build_server(make_settings(**kwargs))._mcp_server


async def test_upgrade_keeps_default_catalog_and_explicit_allowlist():
    legacy = {"mlspace_" + suffix for suffix in ("inference", "async_inference", "dalle")}
    for readonly in (False, True):
        async with session(server(readonly=readonly)) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert len(tools) == 20 and legacy <= tools.keys()
            for name in legacy:
                schema = tools[name].inputSchema["properties"]["action"]
                actions = schema.get("enum", [schema.get("const")])
                assert ("predict" in actions) == (not readonly)
    async with session(server(enabled_domains="jobs")) as client:
        assert {t.name for t in (await client.list_tools()).tools} == {
            "mlspace_jobs", "mlspace_jobs_overview", "mlspace_contexts"
        }


@pytest.mark.parametrize("multi", [False, True])
@pytest.mark.parametrize("response_format", ["json", "markdown"])
async def test_typed_reads_keep_text_and_respect_envelope(api, multi, response_format):
    job = {"job_name": "demo", "region": "SR006", "status": "Running"}
    url = BASE_URL + "/public/v2/jobs"
    api.get(url).respond(200, json={"jobs": [job], "count": 1})
    api.get(url + "/demo").respond(200, json=job)
    api.get(url + "/demo/logs").respond(200, json={"api_key": "must-not-appear", "log": "x" * 6000})
    async with session(server(multi=multi, log_max_bytes=4096)) as client:
        tool = next(t for t in (await client.list_tools()).tools if t.name == "mlspace_jobs")
        assert tool.outputSchema and tool.outputSchema["type"] == "object"
        for action, arg in [
            ("get", {"job_name": "demo"}),
            ("list", {"region": "SR006", "include_page_info": True}),
            ("logs", {"region": "SR006", "job_name": "demo"}),
        ]:
            if multi:
                arg["target"] = "A"
            reply = await client.call_tool(tool.name, dict(arg, action=action, response_format=response_format))
            assert not reply.isError, reply
            structured = reply.structuredContent
            jsonschema.validate(structured, tool.outputSchema)
            typed = structured["result"]
            assert typed["action"] == action
            text = reply.content[0].text
            if action == "logs":
                assert len(text.encode()) <= 4096 and "must-not-appear" not in str(reply)
                assert typed["data"]["metadata"]["output_truncated"] is True
                assert typed["data"]["metadata"]["content_trust"] == "untrusted"
            def unpack(value):
                return json.loads(value.removeprefix("```json\n").removesuffix("\n```"))
            legacy = unpack(text)
            if multi:
                assert structured["request_context"] == legacy["request_context"]
                assert structured["resource_refs"] == legacy["resource_refs"]
                legacy = legacy["data"]
                if isinstance(legacy, str):
                    legacy = unpack(legacy)
            if action == "list":
                assert typed["page_info"] == legacy["page_info"]
                legacy = legacy["data"]
            assert typed["data"] == legacy


@pytest.mark.parametrize(("suffix", "author_key"), [("jobs", "job_author"), ("jobs_v3", "author")])
async def test_filter_checks_rows_without_breaking_pagination(api, suffix, author_key):
    version = "v3" if suffix == "jobs_v3" else "v2"
    items = [{"id": "first", author_key: "A"}, {"id": "hidden", author_key: "B"}, {"id": "unknown"}]
    api.get(f"{BASE_URL}/public/{version}/jobs").respond(200, json={"jobs": items, "total": 4})
    args = {"action": "list", author_key: ["A"], "include_page_info": True}
    if version == "v2":
        args["region"] = "SR006"
    async with session(server()) as client:
        response = await client.call_tool("mlspace_" + suffix, args)
    assert not response.isError and "hidden" not in str(response)
    result = response.structuredContent["result"]
    assert result["data"]["jobs"] == items[:1]
    assert result["data"]["_scope_issues"] == {"author_mismatch": 1, "missing_author": 1}
    info = result["page_info"]
    assert info["received"] == 3 and info["shown"] == 1
    assert info["next"]["offset"] == 3 and not info["complete"]


async def test_overview_keeps_good_rows_and_counts_raw_offsets(api):
    api.get(BASE_URL + "/public/v2/configs").respond(200, json={"regions": [{"key": "SR006"}]})
    api.get(BASE_URL + "/public/v2/workspaces/v3/ws-1/allocations").respond(200, json=[])
    jobs = BASE_URL + "/public/v2/jobs"
    rows = [{"job_name": "first", "job_author": "A"},
            {"job_name": "hidden", "job_author": "B"},
            {"job_name": "unconfirmed"}]
    first = api.get(jobs, params={"offset": 0}).respond(200, json={"jobs": rows, "count": 4})
    last = api.get(jobs, params={"offset": 3}).respond(200, json={
        "jobs": [{"job_name": "last", "job_author": "A"}], "count": 4})
    async with session(server()) as client:
        r = await client.call_tool("mlspace_jobs_overview", {"author": "A", "page_size": 3})
    assert not r.isError and "hidden" not in str(r) and "unconfirmed" not in str(r)
    result = r.structuredContent
    assert not result["complete"] and not result["guidance"]["can_confirm_absence"]
    assert [x["data"]["job_name"] for x in result["items"]] == ["first", "last"]
    assert (result["observed_count"], result["valid_count"], result["invalid_count"]) == (4, 2, 2)
    assert {x["reason"] for x in result["failures"]} == {"author_mismatch", "missing_author"}
    for route in (first, last):
        assert route.calls.last.request.url.params.get_list("job_author") == ["A"]


async def test_mismatched_source_is_visible_but_not_proof_of_coverage(api):
    api.get(BASE_URL + "/public/v2/configs").respond(200, json={"regions": [{"key": "SR006"}]})
    api.get(BASE_URL + "/public/v2/workspaces/v3/A/allocations").respond(200, json=[])
    api.get(BASE_URL + "/public/v2/jobs").respond(200, json={"count": 1, "jobs": [
        {"job_name": "shared", "region": "SR004", "workspace_id": "B"}]})
    async with session(server(multi=True)) as client:
        r = await client.call_tool("mlspace_jobs_overview", {"targets": ["A"]})
    data = r.structuredContent
    assert not data["complete"] and not data["guidance"]["can_confirm_uniqueness"]
    assert {x["reason"] for x in data["failures"]} == {"workspace_mismatch", "region_mismatch"}
    assert data["items"][0]["resource_ref"]["target"] == "B"
    assert data["items"][0]["provenance"]["request_workspace_id"] == "A"


@respx.mock
async def test_name_search_guidance_before_http():
    async with session(server()) as client:
        reply = await client.call_tool("mlspace_jobs_overview", {"search": "private-job"})
        assert reply.isError and not respx.calls
        assert "match items locally" in str(reply) and "private-job" not in str(reply)


async def test_v3_nested_status_and_platform_author(api):
    url = BASE_URL + "/public/v3/jobs"
    job = {"id": "J", "cluster": "SR006", "name": "demo", "status": {"phase": "Running"},
           "platform": {"author": "A", "namespace": "ns"}}
    other = dict(job, id="hidden", platform={"author": "B"})
    api.get(url).respond(200, json={"jobs": [job, other], "total": 2})
    api.get(url + "/J").respond(200, json=dict(job, status={"phase": "Running", "details": []}))
    async with session(server()) as client:
        listed = await client.call_tool("mlspace_jobs_v3", {"action": "list", "author": ["A"]})
        assert not listed.isError and "hidden" not in str(listed)
        assert listed.structuredContent["result"]["data"]["jobs"] == [job]
        got = await client.call_tool("mlspace_jobs_v3", {"action": "get", "job_id": "J"})
        assert got.structuredContent["result"]["data"]["status"]["phase"] == "Running"


@pytest.mark.parametrize("field", ["jobs", "items", "results", "data"])
async def test_old_job_list_wrappers_keep_filters_and_visible_refs(api, field):
    rows = [
        {"job_name": "ok", "region": "SR006", "job_author": "alice"},
        {"job_name": "foreign", "region": "SR006", "job_author": "bob"},
    ]
    api.get(BASE_URL + "/public/v2/jobs").respond(200, json={field: rows})
    async with session(server(multi=True)) as client:
        reply = await client.call_tool("mlspace_jobs", {
            "action": "list", "target": "A", "region": "SR006",
            "job_author": ["alice"], "include_page_info": True,
        })
    assert not reply.isError and "foreign" not in str(reply)
    old = json.loads(reply.content[0].text)
    assert old["data"]["data"][field] == rows[:1]
    assert old["data"]["page_info"]["received"] == 2
    assert reply.structuredContent["result"]["data"]["jobs"] == rows[:1]
    assert [ref["address"]["job_name"] for ref in old["resource_refs"]] == ["ok"]


async def test_ambiguous_lists_are_not_echoed(api):
    api.get(BASE_URL + "/public/v2/jobs").respond(200, json={"jobs": [], "items": [{"job_name": "foreign"}]})
    async with session(server()) as client:
        reply = await client.call_tool("mlspace_jobs", {
            "action": "list", "region": "SR006", "job_author": ["alice"],
        })
        assert reply.isError and "foreign" not in str(reply)
