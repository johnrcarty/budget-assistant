import asyncio
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from backend.app import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('BUDGET_AUTH_MODE', 'ingress')
    monkeypatch.setenv('BUDGET_LOCAL_AUTH', 'false')
    monkeypatch.setenv('BUDGET_INGRESS_PROXY', 'testclient')
    monkeypatch.setenv('BUDGET_DEMO', '0')
    with TestClient(create_app(tmp_path, today=lambda _: date(2026, 10, 7))) as http:
        yield http


ALICE = {'X-Remote-User-Id': 'alice'}
BOB = {'X-Remote-User-Id': 'bob'}


def token(client, owner, scope='household', access='write'):
    r = client.post('/api/integrations/mcp-tokens',
                    headers=owner | {'X-Budget-MCP-Manage': '1'},
                    json={'label': 'Test agent', 'scope': scope, 'access': access})
    assert r.status_code == 201, r.text
    return r.json()


def rpc(client, secret=None, method='tools/list', params=None, *, headers=None):
    request_headers = {'Accept': 'application/json, text/event-stream'} | (headers or {})
    if secret:
        request_headers['Authorization'] = 'Bearer ' + secret
    return client.post('/api/mcp', headers=request_headers, json={
        'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params or {},
    })


def run(client, credential, name, **arguments):
    response = rpc(client, credential['token'], 'tools/call', {'name': name, 'arguments': arguments})
    assert response.status_code == 200, response.text
    return response.json()['result']


def test_mcp_requires_its_own_bearer_even_through_trusted_ingress(client):
    assert rpc(client, headers=ALICE).status_code == 401
    ha = client.post('/api/integrations/ha-token', headers=ALICE).json()['token']
    assert rpc(client, ha).status_code == 401
    credential = token(client, ALICE)
    bearer = {'Authorization': 'Bearer ' + credential['token']}
    assert client.get('/api/bills', headers=bearer).status_code == 401
    assert client.get('/api/ha/bills', headers=bearer).status_code == 401
    assert rpc(client, credential['token'], headers={'Origin': 'https://untrusted.invalid'}).status_code == 403
    init = rpc(client, credential['token'], 'initialize', {
        'protocolVersion': '2025-11-25', 'capabilities': {}, 'clientInfo': {'name': 'test-agent', 'version': '1'},
    })
    assert init.status_code == 200
    assert init.json()['result']['serverInfo']['name'] == 'Budget Assistant'


def test_read_token_lists_no_write_tools_and_rejects_direct_write_calls(client):
    read = token(client, ALICE, access='read')
    tools = rpc(client, read['token']).json()['result']['tools']
    assert 'list_bills' in {tool['name'] for tool in tools}
    assert all(tool['annotations']['readOnlyHint'] for tool in tools)
    assert run(client, read, 'mark_bill_paid', bill_id=123)['isError']


def test_mark_paid_reuses_bill_occurrences_and_cannot_cross_personal_ownership(client):
    def create(owner, name):
        response = client.post('/api/bills?scope=personal', headers=owner, json={
            'name': name, 'amount_cents': 1234, 'due_date': '2026-10-07', 'recurrence': 'monthly',
        })
        assert response.status_code == 201
        return response.json()['id']

    mine, theirs = create(ALICE, 'My bill'), create(BOB, 'Other bill')
    credential = token(client, ALICE, 'personal')
    result = run(client, credential, 'list_bills')
    assert 'My bill' in str(result) and 'Other bill' not in str(result)
    assert run(client, credential, 'mark_bill_paid', bill_id=theirs)['isError']
    assert run(client, credential, 'mark_bill_paid', bill_id=mine, scope='household')['isError']
    assert not run(client, credential, 'mark_bill_paid', bill_id=mine).get('isError')
    mine_after = client.get('/api/bills?scope=personal', headers=ALICE).json()
    theirs_after = client.get('/api/bills?scope=personal', headers=BOB).json()
    assert next(b for b in mine_after if b['id'] == mine)['paid']
    assert not next(b for b in theirs_after if b['id'] == theirs)['paid']
    deleted = client.delete(f"/api/integrations/mcp-tokens/{credential['id']}",
                            headers=ALICE | {'X-Budget-MCP-Manage': '1'})
    assert deleted.status_code == 204
    assert rpc(client, credential['token']).status_code == 401


def test_mcp_uses_existing_fastapi_scope_and_validates_request_size(client):
    credential = token(client, ALICE)
    assert rpc(client, credential['token'], 'tools/call', {
        'name': 'get_dashboard', 'arguments': {'month': 'x' * (130 * 1024)},
    }).status_code == 413
    result = run(client, credential, 'get_dashboard', month='2026-10')
    assert 'income_cents' in str(result) and not result.get('isError')


def test_mcp_search_filters_before_pagination_and_stays_in_scope(client):
    credential = token(client, ALICE, access='read')
    for owner, scope, description, when in (
        (ALICE, 'household', 'APPLE.COM/BILL lower', '2026-09-30'),
        (ALICE, 'household', 'Apple.com/bill upper', '2026-10-02'),
        (ALICE, 'household', 'Apple outside range', '2026-10-03'),
        (ALICE, 'household', 'Unrelated', '2026-10-02'),
        (BOB, 'personal', 'Apple private', '2026-10-02'),
    ):
        response = client.post(f'/api/transactions?scope={scope}', headers=owner,
                               json={'description': description, 'date': when, 'amount_cents': -1200})
        assert response.status_code == 201
    params = dict(query='apple', start_date='2026-09-30', end_date='2026-10-02', limit=1)
    page = run(client, credential, 'search_transactions', **params)
    assert not page.get('isError'), page
    page = page['structuredContent']
    assert page['total'] == 2 and page['next_offset'] == 1
    assert page['items'][0]['description'] == 'Apple.com/bill upper'
    second = run(client, credential, 'search_transactions', **params, offset=1)['structuredContent']
    assert second['items'][0]['description'] == 'APPLE.COM/BILL lower' and second['next_offset'] is None
    assert run(client, credential, 'search_transactions', query='%')['structuredContent']['total'] == 0
    assert run(client, credential, 'search_transactions', start_date='2026-10-03', end_date='2026-10-02')['isError']
    assert run(client, credential, 'search_transactions', query='apple', scope='personal')['isError']


def test_mcp_creates_or_rule_without_backfill_and_manual_assignment_is_protected(client):
    write = token(client, ALICE)
    read = token(client, ALICE, access='read')
    group = run(client, write, 'add_budget_category', body={'name': 'Food'})['structuredContent']
    item = run(client, write, 'add_budget_item', month='2026-10', body={
        'name': 'Delivery', 'budget_category_id': group['id'],
    })['structuredContent']
    args = dict(month='2026-10', body={
        'name': 'Delivery aliases', 'merchant_text': 'DoorDash', 'condition_mode': 'any',
        'extra_conditions': [{'merchant_text': 'Door Dash'}], 'budget_item_id': item['id'],
    })
    old = run(client, write, 'add_transaction', body={
        'description': 'POS Door Dash', 'date': '2026-10-01', 'amount_cents': -1300,
    })['structuredContent']
    assert run(client, read, 'add_categorization_rule', **args)['isError']
    saved = run(client, write, 'add_categorization_rule', **args)
    assert not saved.get('isError'), saved
    rules = run(client, read, 'list_categorization_rules', month='2026-10')['structuredContent']['items']
    assert len(rules) == 1 and rules[0]['name'] == 'Delivery aliases' and rules[0]['target_available']
    assert run(client, read, 'get_transaction', transaction_id=old['id'])['structuredContent']['category_id'] is None
    assert not run(client, write, 'link_transaction_to_budget_item', transaction_id=old['id'], item_id=item['id'], body={}).get('isError')
    manual = run(client, read, 'get_transaction', transaction_id=old['id'])['structuredContent']
    assert manual['category_id'] == item['id'] and manual['category_source'] == 'manual'
    new = run(client, write, 'add_transaction', body={
        'description': 'POS Door Dash', 'date': '2026-10-02', 'amount_cents': -1300,
    })['structuredContent']
    assert new['category_id'] == item['id'] and new['category_source'] == 'automatic'


def test_official_mcp_client_discovers_tools_and_uses_the_same_data_as_rest(tmp_path, monkeypatch):
    monkeypatch.setenv('BUDGET_AUTH_MODE', 'ingress')
    monkeypatch.setenv('BUDGET_LOCAL_AUTH', 'false')
    monkeypatch.setenv('BUDGET_INGRESS_PROXY', 'testclient')
    monkeypatch.setenv('BUDGET_DEMO', '0')
    app = create_app(tmp_path, today=lambda _: date(2026, 10, 7))

    async def check():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=('testclient', 1)),
                                         base_url='http://budget.test') as http:
                response = await http.post('/api/integrations/mcp-tokens',
                                           headers=ALICE | {'X-Budget-MCP-Manage': '1'},
                                           json={'label': 'SDK test', 'scope': 'household', 'access': 'read'})
                assert response.status_code == 201
                http.headers['Authorization'] = 'Bearer ' + response.json()['token']
                async with streamable_http_client('http://budget.test/api/mcp', http_client=http) as (reader, writer, _):
                    async with ClientSession(reader, writer) as session:
                        assert (await session.initialize()).serverInfo.name == 'Budget Assistant'
                        assert 'get_dashboard' in {tool.name for tool in (await session.list_tools()).tools}
                        result = await session.call_tool('get_dashboard', {'month': '2026-10'})
                        rest = await http.get('/api/dashboard?month=2026-10', headers=ALICE)
                        assert not result.isError
                        assert result.structuredContent['income_cents'] == rest.json()['income_cents']

    asyncio.run(check())
