"""MCP credential lifecycle and separation from normal app credentials."""
import hashlib
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.database import connect
from backend.mcp_tokens import authenticate_mcp


TOKEN_URL = '/api/integrations/mcp-tokens'
MANAGE = {'X-Budget-MCP-Manage': '1'}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv('BUDGET_AUTH_MODE', 'local')
    monkeypatch.setenv('BUDGET_LOCAL_AUTH', 'true')
    monkeypatch.setenv('BUDGET_DEMO', '0')
    app = create_app(tmp_path)
    with TestClient(app) as client:
        login = client.post('/api/auth/setup', json={
            'username': 'owner', 'display_name': 'Owner', 'password': 'a-good-long-password',
            'household_name': 'Test household', 'timezone': 'UTC',
        })
        assert login.status_code == 201
        client.headers['Authorization'] = 'Bearer ' + login.json()['token']
        yield app, client, login.json()['user']['id']


def create_token(client, **changes):
    response = client.post(TOKEN_URL, headers=MANAGE,
                           json={'label': '  Budget client  ', 'scope': 'household', **changes})
    assert response.status_code == 201
    return response


def test_create_returns_secret_once_and_persists_only_its_hash(home):
    app, client, _ = home
    response = create_token(client)
    assert response.headers['Cache-Control'] == 'no-store'
    created = response.json()
    secret = created.pop('token')
    assert secret.startswith('ba_mcp_') and len(secret) >= 50
    assert created['label'] == 'Budget client'
    assert (created['scope'], created['access']) == ('household', 'read')
    start, end = (datetime.fromisoformat(created[key]) for key in ('created_at', 'expires_at'))
    assert start.utcoffset() == end.utcoffset() == timedelta(0)
    assert end - start == timedelta(days=90)
    assert client.get(TOKEN_URL).json() == [created]
    with connect(app.state.db_path) as db:
        row = db.execute('SELECT * FROM mcp_tokens WHERE id=?', (created['id'],)).fetchone()
        assert row['token_hash'] == hashlib.sha256(secret.encode()).hexdigest()
        assert secret not in tuple(row)
        assert db.execute('SELECT COUNT(*) FROM machine_tokens').fetchone()[0] == 0


@pytest.mark.parametrize('changes', [
    {'scope': None}, {'scope': 'both'}, {'access': 'admin'}, {'label': ' '},
    {'expires_in_days': 0}, {'expires_in_days': 366}, {'expires_in_days': True},
])
def test_creation_rejects_invalid_grants(home, changes):
    _, client, _ = home
    response = client.post(TOKEN_URL, headers=MANAGE, json={'label': 'Test', 'scope': 'personal', **changes})
    assert response.status_code == 422
    assert client.get(TOKEN_URL).json() == []


def test_scope_must_be_explicit(home):
    _, client, _ = home
    assert client.post(TOKEN_URL, headers=MANAGE, json={'label': 'Test'}).status_code == 422


def test_creation_can_choose_expiration(home):
    _, client, _ = home
    token = create_token(client, expires_in_days=1).json()
    assert datetime.fromisoformat(token['expires_at']) - datetime.fromisoformat(token['created_at']) == timedelta(days=1)


def test_create_requires_non_simple_management_header(home):
    _, client, _ = home
    for headers in ({}, {'Origin': 'https://other.invalid'}, {'X-Budget-MCP-Manage': '0'}):
        response = client.post(TOKEN_URL, headers=headers, json={'label': 'Test', 'scope': 'personal'})
        assert response.status_code == 403
    assert client.get(TOKEN_URL).json() == []


@pytest.fixture
def probe(home):
    app, _, _ = home
    path = '/test-only/mcp-auth'
    app.add_api_route(path, authenticate_mcp, methods=['POST'], response_model=None)
    return path


@pytest.mark.parametrize('scope', ['household', 'personal'])
@pytest.mark.parametrize('access', ['read', 'write'])
def test_mcp_bearer_resolves_exact_grant(home, probe, scope, access):
    app, client, user_id = home
    with connect(app.state.db_path) as db:
        household_id = db.execute('SELECT household_id FROM users WHERE id=?', (user_id,)).fetchone()[0]
    secret = create_token(client, scope=scope, access=access).json()['token']
    result = client.post(probe, headers={'Authorization': 'Bearer ' + secret})
    assert result.status_code == 200
    assert result.json() == {'user_id': user_id, 'household_id': household_id, 'scope': scope, 'access': access}


def test_mcp_accepts_only_its_own_bearer_header(home, probe):
    _, client, _ = home
    secret = create_token(client).json()['token']
    ha_token = client.post('/api/integrations/ha-token').json()['token']
    for headers, params in (
        ({}, {}),  # The fixture's normal JWT is not an MCP credential.
        ({'Authorization': ''}, {'token': secret, 'access_token': secret}),
        ({'Authorization': 'Basic ' + secret}, {}),
        ({'Authorization': 'Bearer ' + ha_token}, {}),
        ({'Authorization': 'Bearer ba_mcp_' + 'A' * 43}, {}),
    ):
        response = client.post(probe, headers=headers, params=params)
        assert response.status_code == 401
        assert response.headers['WWW-Authenticate'] == 'Bearer'


def test_mcp_rejects_expired_credentials(home, probe):
    app, client, _ = home
    issued = create_token(client).json()
    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    with connect(app.state.db_path) as db:
        db.execute('UPDATE mcp_tokens SET expires_at=? WHERE id=?', (past, issued['id']))
    assert client.post(probe, headers={'Authorization': 'Bearer ' + issued['token']}).status_code == 401


def test_mcp_rejects_credential_after_household_membership_changes(home, probe):
    app, client, user_id = home
    secret = create_token(client).json()['token']
    with connect(app.state.db_path) as db:
        other_id = db.execute("INSERT INTO households(name,timezone) VALUES ('Other','UTC')").lastrowid
        db.execute('UPDATE users SET household_id=? WHERE id=?', (other_id, user_id))
    assert client.post(probe, headers={'Authorization': 'Bearer ' + secret}).status_code == 401


def test_delete_requires_management_header_and_invalidates_bearer(home, probe):
    _, client, _ = home
    issued = create_token(client).json()
    token_url = f"{TOKEN_URL}/{issued['id']}"
    bearer = {'Authorization': 'Bearer ' + issued['token']}
    assert client.delete(token_url).status_code == 403
    assert client.post(probe, headers=bearer).status_code == 200
    deleted = client.delete(token_url, headers=MANAGE)
    assert deleted.status_code == 204 and not deleted.content
    assert client.get(TOKEN_URL).json() == []
    assert client.post(probe, headers=bearer).status_code == 401


def test_same_household_member_cannot_list_or_revoke_owners_token(home, probe):
    _, client, _ = home
    credentials = {'username': 'member', 'password': 'a-good-long-password'}
    assert client.post('/api/members', json=credentials | {'display_name': 'Member'}).status_code == 201
    issued = create_token(client).json()
    login = client.post('/api/auth/login', json=credentials)
    assert login.status_code == 200
    member = {'Authorization': 'Bearer ' + login.json()['token']}
    assert client.get(TOKEN_URL, headers=member).json() == []
    assert client.delete(f"{TOKEN_URL}/{issued['id']}", headers=member | MANAGE).status_code == 404
    assert client.post(probe, headers={'Authorization': 'Bearer ' + issued['token']}).status_code == 200


def test_management_rejects_mcp_ha_and_missing_credentials(home):
    _, client, _ = home
    issued = create_token(client).json()
    ha_token = client.post('/api/integrations/ha-token').json()['token']
    for authorization in ('Bearer ' + issued['token'], 'Bearer ' + ha_token, ''):
        headers = {'Authorization': authorization, **MANAGE}
        assert client.get(TOKEN_URL, headers=headers).status_code == 401
        assert client.post(TOKEN_URL, headers=headers, json={'label': 'Test', 'scope': 'household'}).status_code == 401
        assert client.delete(f"{TOKEN_URL}/{issued['id']}", headers=headers).status_code == 401


def test_settings_does_not_disclose_mcp_credentials(home):
    _, client, _ = home
    issued = create_token(client).json()
    settings = client.get('/api/settings')
    assert settings.status_code == 200
    if any(value in settings.text for value in (issued['token'], issued['label'], 'mcp_tokens', 'token_hash')):
        pytest.fail('Settings response disclosed MCP token data')
