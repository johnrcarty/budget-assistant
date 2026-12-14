from test_account_debt_history import home


def test_ranged_cash_flow_endpoint_validates_scope_and_range(home):
    _, client, owner, _, _ = home
    path = '/api/reports/cash-flow'
    assert client.get(path, params={'range': '90d'}).status_code == 401
    assert client.get(path, headers=owner, params={'range': 'last-week'}).status_code == 422
    assert client.get(path, headers=owner, params={'range': '30d', 'scope': 'all'}).status_code == 422
    for period in ('30d', '90d', 'ytd', 'prior-year', 'all-time'):
        result = client.get(path, headers=owner, params={'range': period, 'scope': 'personal'})
        assert result.status_code == 200
        assert result.json()['income_cents'] == result.json()['spent_cents'] == 0
        assert result.json()['groups'] == []
