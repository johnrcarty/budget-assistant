from datetime import date, datetime, timezone

import pytest
from fastapi.testclient import TestClient

from backend import simplefin
from backend.app import create_app
from backend.database import connect


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv('BUDGET_AUTH_MODE', 'local')
    monkeypatch.setenv('BUDGET_LOCAL_AUTH', 'true')
    monkeypatch.setenv('BUDGET_DEMO', '0')
    app = create_app(tmp_path, today=lambda zone: date(2026, 10, 7))
    with TestClient(app) as client:
        login = client.post('/api/auth/setup', json={
            'username': 'owner', 'display_name': 'Owner', 'password': 'a-good-long-password',
        })
        assert login.status_code == 201, login.text
        client.headers['Authorization'] = 'Bearer ' + login.json()['token']
        yield app, client


def item(client, name, month='2026-10', scope='household', group='Essentials'):
    result = client.post('/api/budget/items', params={'month': month, 'scope': scope},
                         json={'name': name, 'planned_cents': 10000, 'group_name': group})
    assert result.status_code == 201, result.text
    return result.json()


def transaction(client, scope='household', **changes):
    result = client.post('/api/transactions', params={'scope': scope}, json={
        'description': 'Store', 'amount_cents': -1000, 'date': '2026-10-05', **changes,
    })
    assert result.status_code == 201, result.text
    return result.json()['id']


def split(client, tx, allocations, scope='household'):
    return client.put(f'/api/transactions/{tx}/splits', params={'scope': scope}, json={
        'splits': [{'budget_item_id': item_id, 'amount_cents': cents} for item_id, cents in allocations],
    })


def test_replace_and_clear_split_preserves_transaction_identity_and_total(home):
    _, client = home
    food, pet = [item(client, name)['id'] for name in ('Food', 'Pets')]
    tx = transaction(client, category_id=food)
    saved = split(client, tx, [(food, 700), (pet, 300)])
    assert saved.status_code == 200, saved.text
    payload = saved.json()
    assert payload['id'] == tx and payload['amount_cents'] == -1000
    assert payload['category_id'] is None and payload['manual_category_lock']
    assert payload['splits_stale'] is False
    assert payload['splits'] == [
        {'budget_item_id': food, 'amount_cents': 700, 'budget_item_name': 'Food'},
        {'budget_item_id': pet, 'amount_cents': 300, 'budget_item_name': 'Pets'},
    ]
    assert client.get(f'/api/transactions/{tx}').json() == payload
    assert client.get('/api/transactions?month=2026-10').json() == [payload]
    assert client.get('/api/dashboard?month=2026-10').json()['spent_cents'] == 1000
    replaced = split(client, tx, [(pet, 550), (food, 450)])
    assert replaced.status_code == 200, replaced.text
    assert [(row['budget_item_id'], row['amount_cents']) for row in replaced.json()['splits']] == [(pet, 550), (food, 450)]
    cleared = split(client, tx, [])
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()['splits'] == []
    assert cleared.json()['category_id'] is None and cleared.json()['manual_category_lock']


@pytest.mark.parametrize(('method', 'path', 'body'), [
    ('patch', '/api/transactions/{tx}', {'category_id': 1}),
    ('patch', '/api/transactions/{tx}', {'amount_cents': -1200}),
    ('patch', '/api/transactions/{tx}', {'amount_cents': 1000}),
    ('patch', '/api/transactions/{tx}', {'date': '2026-11-01'}),
    ('patch', '/api/transactions/{tx}', {'account_id': 1}),
    ('patch', '/api/transactions/{tx}', {'account_name': 'Bank checking'}),
    ('patch', '/api/transactions/{tx}', {'provider_role_override': 'bank_transfer'}),
    ('post', '/api/transactions/{tx}/categorization/reset', None),
    ('post', '/api/budget/items/{item}/transactions/{tx}/link', {'replace_existing': True}),
    ('put', '/api/transactions/{tx}/income', {'entry_id': 1, 'replace_existing': True}),
])
def test_split_blocks_conflicting_transaction_mutations(home, method, path, body):
    _, client = home
    food, pet = [item(client, name)['id'] for name in ('Food', 'Pets')]
    account = client.post('/api/accounts', json={'name': 'Bank checking', 'kind': 'checking', 'balance_cents': 0})
    assert account.status_code == 201, account.text
    income = client.post('/api/income/entries?month=2026-10', json={'name': 'Pay', 'amount_cents': 1000})
    assert income.status_code == 201, income.text
    tx = transaction(client)
    saved = split(client, tx, [(food, 700), (pet, 300)]).json()
    response = client.request(method, path.format(tx=tx, item=food), json=body)
    assert response.status_code == 409, response.text
    assert client.get(f'/api/transactions/{tx}').json() == saved


def test_split_allows_metadata_and_same_month_date_edits(home):
    _, client = home
    food, pet = [item(client, name)['id'] for name in ('Food', 'Pets')]
    tx = transaction(client)
    saved = split(client, tx, [(food, 700), (pet, 300)]).json()
    updated = client.patch(f'/api/transactions/{tx}', json={'description': 'New name', 'date': '2026-10-06'})
    assert updated.status_code == 200, updated.text
    assert updated.json()['splits'] == saved['splits'] and not updated.json()['splits_stale']


def test_invalid_replacement_leaves_original_split_intact(home):
    _, client = home
    food, pet = [item(client, name)['id'] for name in ('Food', 'Pets')]
    archived = item(client, 'Vintage', group='Archive')
    category = client.patch(f"/api/budget/categories/{archived['budget_category_id']}", json={'active': False})
    assert category.status_code == 200, category.text
    earlier = item(client, 'Earlier', month='2026-09')['id']
    private = item(client, 'Private', scope='personal')['id']
    tx = transaction(client)
    saved = split(client, tx, [(food, 700), (pet, 300)]).json()
    for allocations, expected in [
        ([(food, 700), (pet, 301)], 422),
        ([(food, 0), (pet, 1000)], 422),
        ([(food, '700'), (pet, 300)], 422),
        ([(True, 700), (pet, 300)], 422),
        ([(food, -1), (pet, 1001)], 422),
        ([(food, 700), (food, 300)], 422),
        ([(food, 700), (archived['id'], 300)], 422),
        ([(food, 700), (earlier, 300)], 422),
        ([(food, 700), (private, 300)], 404),
        ([(food, 700), (999, 300)], 404),
        ([(food, 100)] * 11, 422),
    ]:
        attempt = split(client, tx, allocations)
        assert attempt.status_code == expected, attempt.text
        assert client.get(f'/api/transactions/{tx}').json() == saved


def test_only_ordinary_usd_expenses_are_eligible(home):
    app, client = home
    food, pet = [item(client, name)['id'] for name in ('Food', 'Pets')]
    account = client.post('/api/accounts', json={'name': 'Euro checking', 'kind': 'checking',
                                                'balance_cents': 0, 'currency': 'EUR'})
    assert account.status_code == 201, account.text
    foreign_currency_tx = transaction(client)
    # Model a historical row; new non-USD transactions are already disallowed.
    with connect(app.state.db_path) as db:
        db.execute('UPDATE transactions SET account_id=? WHERE id=?', (account.json()['id'], foreign_currency_tx))
    transactions = [foreign_currency_tx, transaction(client, amount_cents=1000), transaction(client, amount_cents=0),
                    transaction(client, provider_role_override='bank_transfer')]
    for tx in transactions:
        result = split(client, tx, [(food, 700), (pet, 300)])
        assert result.status_code == 422, result.text


def test_splits_are_private_to_transaction_owner(home):
    _, client = home
    registered = client.post('/api/members', json={
        'username': 'member', 'display_name': 'Member', 'password': 'another-long-password',
    })
    assert registered.status_code == 201, registered.text
    login = client.post('/api/auth/login', json={'username': 'member', 'password': 'another-long-password'})
    member = {'Authorization': 'Bearer ' + login.json()['token']}
    food, pet = [item(client, name, scope='personal')['id'] for name in ('Private Food', 'Private Pets')]
    tx = transaction(client, scope='personal')
    result = split(client, tx, [(food, 700), (pet, 300)], scope='personal')
    assert result.status_code == 200, result.text
    url = f'/api/transactions/{tx}'
    assert client.get(url).status_code == 404
    assert client.get(url + '?scope=personal', headers=member).status_code == 404
    assert client.put(url + '/splits?scope=personal', headers=member, json={'splits': []}).status_code == 404
    assert client.get('/api/transactions?scope=personal&month=2026-10', headers=member).json() == []
    assert client.get(url + '?scope=personal').json() == result.json()


def ledger(path, tx):
    with connect(path) as db:
        return [(row['allocation_item_id'], row['allocation_cents']) for row in db.execute('''
            SELECT allocation_item_id,allocation_cents FROM budget_transaction_allocations
            WHERE id=? ORDER BY allocation_item_id''', (tx,))]


def test_pending_import_resettles_without_overwriting_bank_amount_or_saved_splits(home):
    app, client = home
    owner_id = client.get('/api/me').json()['id']
    purchase = {'id': 'imported', 'amount': '-10.00', 'description': 'Pending purchase', 'pending': True,
                'posted': int(datetime(2026, 10, 4, 12, tzinfo=timezone.utc).timestamp())}
    feed = {'accounts': [{'conn_id': 'bank', 'id': 'account', 'name': 'Bank', 'currency': 'USD',
                         'balance': '100.00', 'transactions': [purchase]}]}
    simplefin.import_accounts(app.state.db_path, owner_id, 'household', feed)
    [imported] = client.get('/api/transactions?month=2026-10').json()
    tx = imported['id']
    assert imported['pending'] and ledger(app.state.db_path, tx) == [(None, -1000)]
    food, pet = [item(client, name)['id'] for name in ('Food', 'Pets')]
    saved = split(client, tx, [(food, 700), (pet, 300)])
    assert saved.status_code == 200, saved.text
    assert ledger(app.state.db_path, tx) == [(food, -700), (pet, -300)]

    edited = client.patch(f'/api/transactions/{tx}', json={'description': 'Purchase', 'amount_cents': -1000})
    assert edited.status_code == 200, edited.text
    purchase.update(amount='-12.00', description='Settled purchase', pending=False)
    simplefin.import_accounts(app.state.db_path, owner_id, 'household', feed)
    [updated] = client.get('/api/transactions?month=2026-10').json()
    assert updated['id'] == tx and updated['amount_cents'] == -1200 and not updated['pending']
    assert updated['splits'] == saved.json()['splits'] and updated['splits_stale']
    assert updated['category_id'] is None and updated['manual_category_lock']
    assert ledger(app.state.db_path, tx) == [(None, -1200)]

    repaired = split(client, tx, [(food, 900), (pet, 300)])
    assert repaired.status_code == 200, repaired.text
    assert not repaired.json()['splits_stale']
    assert ledger(app.state.db_path, tx) == [(food, -900), (pet, -300)]
    assert client.delete(f'/api/transactions/{tx}').status_code == 204
    simplefin.import_accounts(app.state.db_path, owner_id, 'household', feed)
    assert client.get('/api/transactions?month=2026-10').json() == []
    with connect(app.state.db_path) as db:
        assert db.execute('SELECT COUNT(*) FROM transaction_splits WHERE transaction_id=?', (tx,)).fetchone()[0] == 0


def test_deleted_item_keeps_saved_split_stale_even_after_id_reuse(home):
    app, client = home
    food, pet = [item(client, name)['id'] for name in ('Food', 'Pets')]
    tx = transaction(client)
    saved = split(client, tx, [(food, 700), (pet, 300)])
    assert saved.status_code == 200, saved.text
    assert client.delete(f'/api/budget/items/{pet}').status_code == 204
    assert item(client, 'Another item')['id'] == pet
    stale = client.get(f'/api/transactions/{tx}').json()
    assert stale['splits_stale'] and stale['splits'][1] == {'budget_item_id': pet, 'amount_cents': 300}
    assert ledger(app.state.db_path, tx) == [(None, -1000)]
    assert split(client, tx, []).json()['splits_stale'] is False
