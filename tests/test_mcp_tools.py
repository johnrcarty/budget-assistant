"""Contract tests for the curated MCP catalog, independent of MCP transport."""
import asyncio
from datetime import date

import httpx
import pytest
from pydantic import ValidationError


def call(name, arguments, result=None):
    from backend.mcp_tools import TOOLS

    invocations = []

    async def invoke(method, path, query, body):
        invocations.append((method, path, query, body))
        return {'ok': True} if result is None else result

    return asyncio.run(TOOLS[name].call(arguments, invoke)), invocations


def test_mark_bill_paid_targets_one_occurrence():
    assert call('mark_bill_paid', {'bill_id': 12}) == (
        {'ok': True}, [('PATCH', '/api/bills/12', {}, {'paid': True})],
    )


@pytest.mark.parametrize('bill_id', [0, -1, True, 1.0, '1', '1/../2', 2**63])
def test_mark_bill_paid_demands_a_positive_sqlite_integer_id(bill_id):
    with pytest.raises(ValidationError):
        call('mark_bill_paid', {'bill_id': bill_id})


@pytest.mark.parametrize('field', ['paid', 'scope', 'method', 'path', 'url'])
def test_mark_bill_paid_rejects_unexpected_fields(field):
    with pytest.raises(ValidationError):
        call('mark_bill_paid', {'bill_id': 12, field: False})


@pytest.mark.parametrize('name,arguments,path,query', [
    ('get_dashboard', {'month': '2026-10'}, '/api/dashboard', {'month': '2026-10'}),
    ('list_budget_items', {}, '/api/budget/items', {}),
    ('list_budget_categories', {}, '/api/budget/categories', {}),
    ('get_budget_item_details', {'item_id': 3}, '/api/budget/items/3/details', {}),
    ('get_transaction', {'transaction_id': 7}, '/api/transactions/7', {}),
    ('list_accounts', {'month': '2026-10'}, '/api/accounts', {'month': '2026-10'}),
    ('get_income', {'month': '2026-10'}, '/api/income', {'month': '2026-10'}),
])
def test_read_routes(name, arguments, path, query):
    assert call(name, arguments) == ({'ok': True}, [('GET', path, query, None)])


def test_transaction_pagination_only_forwards_supported_query_parameters():
    rows = [{'id': n} for n in (5, 4, 3, 2, 1)]
    assert call('list_transactions', {
        'month': '2026-10', 'include_transfers': True, 'offset': 1, 'limit': 2,
    }, rows) == (
        {'items': rows[1:3], 'total': 5, 'next_offset': 3},
        [('GET', '/api/transactions', {'month': '2026-10', 'include_transfers': True}, None)],
    )


def test_bill_pagination_is_bounded_by_default():
    rows = [{'id': n} for n in range(51)]
    assert call('list_bills', {}, rows) == (
        {'items': rows[:50], 'total': 51, 'next_offset': 50},
        [('GET', '/api/bills', {}, None)],
    )
    assert call('list_bills', {'offset': 50}, rows)[0] == {
        'items': rows[50:], 'total': 51, 'next_offset': None,
    }


@pytest.mark.parametrize('arguments', [
    {'month': '2026-13'}, {'month': '0000-01'}, {'month': '9999-12'}, {'month': None},
    {'include_transfers': 'true'}, {'offset': -1}, {'limit': 0}, {'limit': 201}, {'limit': True},
])
def test_transaction_list_rejects_invalid_query_or_pagination(arguments):
    with pytest.raises(ValidationError):
        call('list_transactions', arguments)


@pytest.mark.parametrize('name,method,path,params,query,body', [
    ('add_budget_item', 'POST', '/api/budget/items', {'month': '2026-10'}, {'month': '2026-10'},
     {'name': 'Utilities', 'budget_category_id': 2, 'planned_cents': 3210}),
    ('update_budget_item', 'PATCH', '/api/budget/items/3', {'item_id': 3}, {}, {'planned_cents': 4500}),
    ('add_budget_category', 'POST', '/api/budget/categories', {}, {}, {'name': 'Housing'}),
    ('update_budget_category', 'PATCH', '/api/budget/categories/2', {'category_id': 2}, {}, {'color': '#000000'}),
    ('set_budget_item_payment', 'PATCH', '/api/budget/items/3/payment', {'item_id': 3}, {}, {'paid': True}),
    ('add_bill', 'POST', '/api/bills', {}, {}, {'name': 'Water', 'due_date': '2026-10-11', 'amount_cents': 4000}),
    ('update_bill', 'PATCH', '/api/bills/4', {'bill_id': 4}, {}, {'autopay': False}),
    ('add_transaction', 'POST', '/api/transactions', {}, {},
     {'description': 'Water', 'date': '2026-10-11', 'amount_cents': -4000, 'category_id': 3}),
    ('update_transaction', 'PATCH', '/api/transactions/5', {'transaction_id': 5}, {}, {'amount_cents': -3700}),
    ('add_income_entry', 'POST', '/api/income/entries', {'month': '2026-10'}, {'month': '2026-10'},
     {'name': 'Paycheck', 'amount_cents': 100000}),
    ('update_income_entry', 'PATCH', '/api/income/entries/6', {'entry_id': 6}, {}, {'date': None}),
    ('add_account', 'POST', '/api/accounts', {}, {}, {'name': 'Wallet', 'balance_cents': 1200, 'kind': 'other'}),
    ('update_account', 'PATCH', '/api/accounts/7', {'account_id': 7}, {}, {'name': 'Cash'}),
    ('link_transaction_to_budget_item', 'POST', '/api/budget/items/3/transactions/5/link',
     {'item_id': 3, 'transaction_id': 5}, {}, {'replace_existing': True}),
    ('link_transaction_to_income', 'PUT', '/api/transactions/5/income',
     {'transaction_id': 5}, {}, {'entry_id': 6}),
    ('create_income_from_transaction', 'PUT', '/api/transactions/5/income',
     {'transaction_id': 5, 'month': '2026-10'}, {'month': '2026-10'},
     {'create_entry': {'name': 'Paycheck', 'amount_cents': 100000}, 'idempotency_key': 'paycheck-202610'}),
])
def test_write_routes_preserve_only_provided_body_fields(name, method, path, params, query, body):
    assert call(name, dict(params, body=body)) == ({'ok': True}, [(method, path, query, body)])


@pytest.mark.parametrize('name,arguments', [
    ('update_bill', {'bill_id': 4, 'body': {'name': 'Water', 'paid': True}}),
    ('update_bill', {'bill_id': 4, 'body': {'recurrence': 'none'}}),
    ('update_bill', {'bill_id': 4, 'body': {}}),
    ('update_bill', {'bill_id': 4, 'body': {'name': None}}),
    ('add_bill', {'body': {'name': 'Water', 'amount_cents': 4000, 'due_date': '2026-02-29'}}),
    ('add_bill', {'body': {'name': 'Water', 'amount_cents': '4000', 'due_date': '2026-10-11'}}),
    ('add_bill', {'body': {'name': 'Water', 'amount_cents': 4000, 'due_date': '2026-10-11', 'paid': False}}),
    ('add_budget_item', {'body': {'name': '  ', 'budget_category_id': 1}}),
    ('add_budget_item', {'body': {'name': 'Utilities', 'budget_category_id': 2**63}}),
    ('add_budget_item', {'body': {'name': 'Utilities', 'budget_category_id': True}}),
    ('set_budget_item_payment', {'item_id': 3, 'body': {'paid': 1}}),
    ('update_transaction', {'transaction_id': 5, 'body': {'category_id': '3'}}),
    ('update_transaction', {'transaction_id': 5, 'body': {'amount_cents': 123.0}}),
    ('add_income_entry', {'body': {'name': 'Paycheck', 'amount_cents': 1, 'replace_legacy': True}}),
    ('add_income_entry', {'body': {'name': 'Paycheck', 'amount_cents': 1, 'scope': 'personal'}}),
    ('add_account', {'body': {'name': 'Wallet', 'source': 'simplefin'}}),
    ('update_account', {'account_id': 7, 'body': {'currency': 'EUR'}}),
    ('link_transaction_to_income', {'transaction_id': 5, 'body': {'entry_id': None}}),
    ('create_income_from_transaction', {'transaction_id': 5, 'body': {'create_entry': {
        'name': 'Paycheck', 'amount_cents': 1, 'replace_legacy': True,
    }}}),
])
def test_invalid_write_is_rejected_before_invocation(name, arguments):
    from backend.mcp_tools import TOOLS

    async def must_not_invoke(*args):
        pytest.fail('Invalid input reached the API')

    with pytest.raises(ValidationError):
        asyncio.run(TOOLS[name].call(arguments, must_not_invoke))


def test_catalog_schemas_are_closed_at_every_input_object():
    from backend.mcp_tools import TOOLS

    prohibited = {'scope', 'household_id', 'owner_id', 'user_id', 'url', 'method', 'path'}
    for name, tool in TOOLS.items():
        schema = tool.input_schema
        assert tool.description
        assert tool.read_only == name.startswith(('get_', 'list_', 'search_'))
        assert schema['type'] == 'object'
        for definition in [schema, *schema.get('$defs', {}).values()]:
            assert definition['type'] == 'object'
            assert definition['additionalProperties'] is False
            assert not (definition.get('properties', {}).keys() & prohibited)


def test_catalog_works_against_real_budget_endpoints(tmp_path, monkeypatch):
    from backend.app import create_app
    from backend.mcp_tools import TOOLS

    monkeypatch.setenv('BUDGET_DATA_DIR', str(tmp_path / 'default'))
    monkeypatch.setenv('BUDGET_AUTH_MODE', 'local')
    monkeypatch.setenv('BUDGET_LOCAL_AUTH', 'true')
    monkeypatch.setenv('BUDGET_DEMO', '0')
    app = create_app(tmp_path / 'test', today=lambda _: date(2026, 10, 7))

    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
            setup = await client.post('/api/auth/setup', json={
                'username': 'owner', 'display_name': 'Owner', 'password': 'a-good-long-password',
            })
            assert setup.status_code == 201, setup.text
            client.headers['Authorization'] = 'Bearer ' + setup.json()['token']

            async def invoke(method, path, query, body):
                response = await client.request(method, path, params={**query, 'scope': 'personal'}, json=body)
                assert response.is_success, response.text
                return response.json()

            async def run(name, **arguments):
                return await TOOLS[name].call(arguments, invoke)

            category = await run('add_budget_category', body={'name': 'Housing'})
            item = await run('add_budget_item', body={
                'name': 'Water', 'planned_cents': 4000, 'budget_category_id': category['id'],
            })
            paid_item = await run('set_budget_item_payment', item_id=item['id'], body={'paid': True})
            assert paid_item['due']['paid']
            withdrawal = await run('add_transaction', body={
                'description': 'Water payment', 'amount_cents': -4000, 'date': '2026-10-07',
            })
            await run('link_transaction_to_budget_item', item_id=item['id'], transaction_id=withdrawal['id'], body={})
            linked = await run('get_transaction', transaction_id=withdrawal['id'])
            assert linked['category_id'] == item['id']

            bill = await run('add_bill', body={
                'name': 'Internet', 'due_date': '2026-10-11', 'amount_cents': 6500, 'recurrence': 'monthly',
            })
            assert not (await run('update_bill', bill_id=bill['id'], body={'amount_cents': 6600}))['paid']
            assert (await run('mark_bill_paid', bill_id=bill['id']))['paid']
            page = await run('list_bills')
            assert any(row['due_date'] == '2026-11-11' and not row['paid'] for row in page['items'])
            assert not (await client.get('/api/bills', params={'scope': 'household'})).json()

            deposit = await run('add_transaction', body={
                'description': 'Paycheck', 'amount_cents': 123456, 'date': '2026-10-07',
            })
            kwargs = dict(transaction_id=deposit['id'], body={
                'create_entry': {'name': 'Paycheck', 'amount_cents': 123456},
                'idempotency_key': 'october-paycheck',
            })
            receipt = await run('create_income_from_transaction', **kwargs)
            assert receipt['income_entry_id']
            assert (await run('create_income_from_transaction', **kwargs))['income_entry_id'] == receipt['income_entry_id']
            income = await run('get_income')
            assert len(income['entries']) == 1
            assert income['total_actual_received_cents'] == 123456

    asyncio.run(scenario())
