"""Bounded aggregate coverage; every provider response is a local fake."""
from types import SimpleNamespace

import pytest

from mlspace_mcp.errors import MLSpaceError
from mlspace_mcp.overview import aggregate
from mlspace_mcp.workspace_context import WorkspaceSelection, WorkspaceVisibility, select_target


class Clients:
    selected = (WorkspaceSelection('A', 'alpha', 'p'), WorkspaceSelection('B', 'beta', 'p'))
    environment = 'test-env'

    def __init__(self, respond):
        self.visibility = WorkspaceVisibility(self.selected)
        self.respond = respond
        self.calls = []

    def select(self, target):
        return select_target(self.selected, target)

    async def resolve(self, target):
        ws = self.select(target).id

        async def request(method, path, params=None, path_params=None, json_body=None):
            assert json_body is None
            if path_params:
                path = path.format(**path_params)
            assert method == 'GET'
            self.calls.append((ws, path, params or {}))
            result = self.respond(ws, path, params or {})
            if isinstance(result, Exception):
                raise result
            return result
        return SimpleNamespace(request=request)


def jobs(ws, path, params):
    if path.endswith('configs'):
        return {'regions': [{'key': 'SR004'}, {'key': 'new-region'}]}
    if path.endswith('/allocations'):
        return []
    off = params['offset']
    return {'count': 2, 'jobs': [{'id': f'{ws}-{params["region"]}-{off}', 'name': 'train'}]}


async def test_all_workspaces_dynamic_regions_and_server_capped_pages():
    clients = Clients(jobs)
    out = await aggregate(clients, 'jobs', page_size=20)
    assert out['complete'] and out['fetch_complete'] and not out['output_truncated']
    assert out['observed_count'] == 8
    assert {i['provenance']['workspace_id'] for i in out['items']} == {'A', 'B'}
    assert len(clients.calls) == 12
    assert all('job_author' not in params for _, _, params in clients.calls)


async def test_jobs_include_allocation_regions_missing_from_launch_catalog():
    def respond(ws, path, params):
        if path.endswith('/configs'):
            return {'regions': [{'key': 'SR006'}]}
        if path == f'/public/v2/workspaces/v3/{ws}/allocations':
            return [{'region_key': 'SR006'}, {'region_key': 'A100-MT'},
                    {'region_key': 'A100-MT'}, {'region_key': 'SR009'}]
        assert path == '/public/v2/jobs'
        assert params['status'] == ['Running', 'Pending']
        rows = [{'job_name': 'waiting-training', 'status': 'Pending'}] if params['region'] == 'A100-MT' else []
        return {'count': len(rows), 'jobs': rows}

    clients = Clients(respond)
    out = await aggregate(clients, 'jobs', targets=['A'], status=['Running', 'Pending'])
    assert [item['data']['job_name'] for item in out['items']] == ['waiting-training']
    assert out['complete'] and out['fetch_complete']
    assert out['items'][0]['resource_ref']['address']['region'] == 'A100-MT'
    assert [p['region'] for _, path, p in clients.calls if path == '/public/v2/jobs'] == [
        'SR006', 'A100-MT', 'SR009']
    assert any(scope['source'] == 'allocation_regions' for scope in out['checked_scope'])


@pytest.mark.parametrize('unavailable', ['configs', 'allocations'])
async def test_region_source_failure_retains_jobs_but_cannot_claim_complete(unavailable):
    def respond(ws, path, params):
        if path.endswith('/configs'):
            return PermissionError('private') if unavailable == 'configs' else {'regions': [{'key': 'SR006'}]}
        if path.endswith('/allocations'):
            return PermissionError('private') if unavailable == 'allocations' else [{'region_key': 'A100-MT'}]
        return {'count': 1, 'jobs': [{'job_name': 'visible-job', 'status': 'Pending'}]}

    out = await aggregate(Clients(respond), 'jobs', targets=['A'])
    assert len(out['items']) == 1
    assert not out['complete'] and not out['fetch_complete']
    assert out['failures'] and 'private' not in str(out)


@pytest.mark.parametrize('allocations', [{}, [None], [{'region_key': None}], [{'region_key': ' '}]] )
async def test_malformed_allocation_regions_keep_catalog_observations_partial(allocations):
    def respond(ws, path, params):
        if path.endswith('/allocations'):
            return allocations
        return jobs(ws, path, params)

    out = await aggregate(Clients(respond), 'jobs', targets=['A'])
    assert out['observed_count'] == 4
    assert not out['complete'] and not out['fetch_complete']
    assert any(f['source'] == 'allocation_regions' for f in out['failures'])


async def test_allocations_supply_regions_when_launch_catalog_is_empty():
    def respond(ws, path, params):
        if path.endswith('/configs'):
            return {'regions': []}
        if path.endswith('/allocations'):
            return [{'region_key': 'A100-MT'}]
        return {'count': 1, 'jobs': [{'job_name': 'pending-job'}]}

    out = await aggregate(Clients(respond), 'jobs', targets=['A'])
    assert out['complete'] and out['observed_count'] == 1


async def test_invalid_workspace_path_retains_healthy_workspace_observations():
    clients = Clients(jobs)
    clients.selected = (WorkspaceSelection('A', 'alpha', 'p'),
                        WorkspaceSelection('bad/id', 'invalid', 'p'))
    out = await aggregate(clients, 'jobs')
    assert any(i['provenance']['workspace_id'] == 'A' for i in out['items'])
    assert not out['complete'] and not out['fetch_complete']
    assert any(f['target'] == 'bad/id' and f['source'] == 'allocation_regions'
               for f in out['failures'])
    assert not any('/bad/id/' in path for _, path, _ in clients.calls)


@pytest.mark.parametrize('problem', ['denied', 'timeout', 'regions', 'repeat', 'shape', 'count'])
async def test_incomplete_never_becomes_complete_zero(problem):
    def respond(ws, path, params):
        if ws == 'A':
            return jobs(ws, path, params)
        if problem == 'denied':
            return PermissionError('secret must not leak')
        if problem == 'timeout':
            return TimeoutError()
        if path.endswith('configs'):
            return {} if problem == 'regions' else jobs(ws, path, params)
        if problem == 'shape':
            return {'count': 0}
        if problem == 'count':
            return {'count': 0, 'jobs': [{'id': 'bad'}]}
        return {'count': 20, 'jobs': [{'id': 'same'}]}
    out = await aggregate(Clients(respond), 'jobs')
    assert not out['complete'] and not out['fetch_complete'] and out['failures']
    assert 'total' not in out and 'secret' not in str(out)


async def test_budget_output_limit_and_invalid_scope_are_visible():
    out = await aggregate(Clients(jobs), 'jobs', max_requests=2)
    assert not out['fetch_complete']
    out = await aggregate(Clients(jobs), 'jobs', max_items=1)
    assert out['fetch_complete'] and out['output_truncated'] and not out['complete']
    assert out['observed_count'] == 8 and len(out['items']) == 1
    clients = Clients(jobs)
    with pytest.raises(MLSpaceError, match='not configured'):
        await aggregate(clients, 'jobs', targets=['A', 'unconfigured'])
    assert clients.calls == []


async def test_notebooks_until_empty_keep_paused_and_status():
    def respond(ws, path, params):
        off = params['offset']
        return {'notebooks': [{'uid': f'{ws}-{off}', 'status': 'paused',
                              'instanceType': 'a100.8gpu'}] if off < 2 else []}
    clients = Clients(respond)
    out = await aggregate(clients, 'notebooks', page_size=100)
    assert out['complete'] and out['observed_count'] == 4
    assert all(i['data']['status'] == 'paused' for i in out['items'])
    assert len(clients.calls) == 6


async def test_explicit_author_only_jobs():
    clients = Clients(jobs)
    out = await aggregate(clients, 'jobs', author='human@example.test')
    assert out['filtering_basis'] == {'author': 'human@example.test', 'basis': 'explicit_user_filter'}
    assert all(p['job_author'] == ['human@example.test'] for _, path, p in clients.calls
               if path.endswith('/jobs'))


async def test_status_normalization_refs_and_secret_exclusion():
    def respond(ws, path, params):
        if path.endswith('configs'):
            return {'regions': [{'key': 'SR004'}]}
        if path.endswith('/allocations'):
            return []
        assert params['status'] == ['Running', 'Pending']
        return {'count': 1, 'jobs': [{'uid': f'{ws}-job', 'job_name': 'train',
            'status': 'Running', 's3_credentials': {'secret': 'forbidden-secret'},
            'env': {'name': 'forbidden-env'}}]}
    out = await aggregate(Clients(respond), 'jobs', status=['running', 'Pending'])
    assert out['requested_scope']['status'] == ['Running', 'Pending']
    assert out['complete'] and 'forbidden' not in str(out)
    assert out['items'][0]['resource_ref']['address'] == {'job_name': 'train', 'region': 'SR004'}


async def test_page_and_byte_budgets_disclosed():
    out = await aggregate(Clients(jobs), 'jobs', max_pages=1)
    assert not out['fetch_complete'] and any(f['reason'] == 'page_budget_exhausted' for f in out['failures'])
    def respond(ws, path, params):
        return {'notebooks': [{'uid': ws, 'name': 'x' * 210_000}] if params['offset'] == 0 else []}
    out = await aggregate(Clients(respond), 'notebooks')
    assert out['fetch_complete'] and not out['complete'] and out['output_truncated']
    assert out['observed_count'] == 2 and out['items'] == []


@pytest.mark.parametrize('domain,names', [
    ('jobs', {'mlspace_jobs_overview'}),
    ('notebooks', {'mlspace_notebooks_overview'}),
    ('queues', {'mlspace_queue_inspect'}),
    ('resources', set()),
])
async def test_helper_registration_respects_enabled_domains(domain, names):
    from conftest import make_settings

    from mlspace_mcp.server import build_server
    mcp = build_server(make_settings(enabled_domains=domain))
    tools = await mcp.list_tools()
    helper_names = {'mlspace_jobs_overview', 'mlspace_notebooks_overview', 'mlspace_queue_inspect'}
    assert {t.name for t in tools} & helper_names == names
    assert all(t.annotations.readOnlyHint for t in tools if t.name in names)


async def test_concurrent_workspaces_stay_within_request_parallelism():
    import asyncio
    clients = Clients(jobs)
    active = 0
    peak = 0
    resolve = clients.resolve
    async def slow_resolve(target):
        client = await resolve(target)
        request = client.request
        async def measured(*args, **kwargs):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            try:
                return await request(*args, **kwargs)
            finally:
                active -= 1
        client.request = measured
        return client
    clients.resolve = slow_resolve
    out = await aggregate(clients, 'jobs')
    assert out['complete'] and 1 < peak <= 4


async def test_oversized_scope_metadata_is_explicitly_truncated():
    def respond(ws, path, params):
        if path.endswith('configs'):
            return {'regions': [{'key': 'r' * 300_000}]}
        if path.endswith('/allocations'):
            return []
        return {'count': 0, 'jobs': []}
    import json
    out = await aggregate(Clients(respond), 'jobs')
    assert out['fetch_complete'] and out['output_truncated'] and not out['complete']
    assert len(json.dumps(out).encode()) <= 250_000
    assert out['omitted_output']


@pytest.mark.parametrize('kind', ['jobs', 'notebooks'])
async def test_invalid_records_cannot_hide_later_pages_or_confirm_absence(kind):
    def respond(ws, path, params):
        if path.endswith('/configs'):
            return {'regions': [{'key': 'SR006'}]}
        if path.endswith('/allocations'):
            return []
        pages = {0: [None, {}], 2: [{'name': '  ', 'token': 'private'}, {'id': 'ok'}],
                 4: [{'name': 'last'}], 5: []}
        return {'count': 5, kind: pages[params['offset']]}

    clients = Clients(respond)
    out = await aggregate(clients, kind, page_size=2, targets=['A'])
    offsets = [p['offset'] for _, _, p in clients.calls if 'offset' in p]
    assert offsets == ([0, 2, 4] if kind == 'jobs' else [0, 2, 4, 5])
    assert [i['data'] for i in out['items']] == [{'id': 'ok'}, {'name': 'last'}]
    assert (out['observed_count'], out['valid_count'], out['invalid_count']) == (5, 2, 3)
    assert not out['fetch_complete'] and not out['complete'] and 'private' not in str(out)
    assert {f['reason'] for f in out['failures']} == {'invalid_items'}
    assert out['guidance'] == {'next_action': 'report_partial_results',
                               'can_confirm_absence': False, 'can_confirm_uniqueness': False}


async def test_repeated_bad_pages_stop_before_budget_is_exhausted():
    clients = Clients(lambda *_: {'notebooks': [{}]})
    out = await aggregate(clients, 'notebooks', targets=['A'])
    assert not out['complete'] and len(clients.calls) == 2
    assert out['failures'][-1]['reason'] == 'repeated_items'


@pytest.mark.parametrize(('status', 'retryable'), [(403, False), (404, False), (503, True)])
async def test_one_denied_workspace_keeps_other_results_without_repeating(status, retryable):
    from mlspace_mcp.errors import MLSpaceError

    def respond(ws, path, params):
        if ws == 'B':
            return MLSpaceError('private', status=status)
        return {'notebooks': [] if params['offset'] else [{'name': 'train'}]}

    clients = Clients(respond)
    out = await aggregate(clients, 'notebooks')
    assert sum(ws == 'B' for ws, _, _ in clients.calls) == 1
    assert [i['data']['name'] for i in out['items']] == ['train']
    assert out['guidance']['next_action'] == 'report_partial_results'
    assert out['failures'][0]['http_status'] == status
    assert out['failures'][0]['retryable'] is retryable
    assert 'private' not in str(out)


async def test_output_limits_distinguish_narrowing_from_failed_collection():
    out = await aggregate(Clients(jobs), 'jobs', targets=['A'], max_items=1)
    assert out['output_truncated'] and out['fetch_complete'] and not out['complete']
    assert out['guidance']['next_action'] == 'narrow_scope'
    assert not out['guidance']['can_confirm_uniqueness']


@pytest.mark.parametrize('owner', ['B', None])
async def test_observed_owner_is_separate_from_the_request_context(owner):
    def respond(ws, path, params):
        row = {'uid': 'book', 'workspace_id': owner}
        return {'notebooks': [row] if not params['offset'] else []}

    result = await aggregate(Clients(respond), 'notebooks', targets=['A'])
    item, = result['items']
    assert item['provenance']['request_workspace_id'] == 'A'
    assert item['provenance']['workspace_id'] == owner
    if owner is None:
        assert 'resource_ref' not in item
    else:
        assert item['resource_ref']['target'] == owner
