from datetime import date, datetime, timezone

import pytest
from fastapi.testclient import TestClient

from backend import cash_flow_report
from backend.app import create_app
from backend.database import connect, initialize


HOUSEHOLD = (1, 0, 'household')


@pytest.fixture
def db(tmp_path):
    path = tmp_path / 'cash-flow.sqlite'
    initialize(path)
    with connect(path) as connection:
        connection.execute("INSERT INTO households(id,name,timezone) VALUES (1,'Home','America/New_York')")
        yield connection


def add_transaction(db, day, amount, *, identity=HOUSEHOLD, account=None, item=None,
                    pending=False, role='ordinary', override=None, income=None):
    return db.execute('''INSERT INTO transactions(household_id,owner_id,scope,date,description,amount_cents,
                         account_id,category_id,pending,provider_role,provider_role_override,income_entry_id)
                         VALUES (?,?,?,?,'Transaction',?,?,?,?,?,?,?)''',
                      (*identity, day, amount, account, item, pending, role, override, income)).lastrowid


@pytest.mark.parametrize(('range_name', 'start', 'end', 'income'), [
    ('30d', '2024-02-18', '2024-03-18', 224),
    ('90d', '2023-12-20', '2024-03-18', 252),
    ('ytd', '2024-01-01', '2024-03-18', 240),
    ('prior-year', '2023-01-01', '2023-12-31', 15),
    ('all-time', None, '2024-03-18', 511),
])
def test_range_includes_start_and_end_but_not_future(db, range_name, start, end, income):
    for day, amount in [
        ('2022-12-31', 256), ('2023-01-01', 1), ('2023-12-19', 2),
        ('2023-12-20', 4), ('2023-12-31', 8), ('2024-01-01', 16),
        ('2024-02-18', 32), ('2024-02-29', 64), ('2024-03-18', 128), ('2024-03-19', 512),
    ]:
        add_transaction(db, day, amount)

    report = cash_flow_report.build(db, HOUSEHOLD, date(2024, 3, 18), range_name)

    assert report == {
        'income_cents': income, 'spent_cents': 0, 'groups': [],
        'start_date': start, 'end_date': end, 'pending_included': False,
    }


def test_realized_income_and_net_spending_by_current_group(db):
    db.execute('''INSERT INTO budget_categories(id,household_id,owner_id,scope,name,name_key,color)
                  VALUES (1,1,0,'household','Essentials','essentials','#112233')''')
    db.executemany('''INSERT INTO budget_items(id,household_id,owner_id,scope,month,name,group_name,
                      budget_category_id,planned_cents) VALUES (?,1,0,'household',?,'Item',?,?,40000)''', [
        (1, '2023-12', 'Old group name', 1), (2, '2024-03', 'Essentials', 1),
        (3, '2024-03', 'Legacy group', None),
    ])
    db.execute('''INSERT INTO income_entries(id,household_id,owner_id,scope,month,name,amount_cents,kind)
                  VALUES (1,1,0,'household','2024-03','Salary plan',90000,'manual')''')
    day = '2024-03-18'
    add_transaction(db, day, 5500, income=1)
    add_transaction(db, day, 1000)
    add_transaction(db, day, -2400, item=1)
    add_transaction(db, day, -500, item=2)
    add_transaction(db, day, 400, item=2)
    add_transaction(db, day, 200, item=3)
    add_transaction(db, day, -700)
    add_transaction(db, day, -800, pending=True)
    add_transaction(db, day, 900, income=1, pending=True)

    report = cash_flow_report.build(db, HOUSEHOLD, date(2024, 3, 18), '30d')

    assert report['income_cents'] == 6500
    assert report['spent_cents'] == 3000
    assert report['groups'] == [
        {'name': 'Essentials', 'color': '#112233', 'spent_cents': 2500},
        {'name': 'Unassigned', 'spent_cents': 700},
        {'name': 'Legacy group', 'color': '#4f766b', 'spent_cents': -200},
    ]
    assert report['pending_included'] is False


def test_only_ordinary_activity_in_usd_or_without_an_account(db):
    db.executemany('''INSERT INTO accounts(id,household_id,owner_id,scope,name,currency,archived)
                      VALUES (?,1,0,'household','Account',?,?)''', [(1, 'USD', 1), (2, 'CAD', 0)])
    day = '2024-03-18'
    add_transaction(db, day, 500, account=1)
    add_transaction(db, day, -800, account=1)
    add_transaction(db, day, 900, account=2)
    add_transaction(db, day, -1000, account=2)
    add_transaction(db, day, -500, role='bank_transfer')
    add_transaction(db, day, 250, role='bank_transfer', override='ordinary')
    add_transaction(db, day, 700, override='bank_transfer')
    edited = add_transaction(db, day, -200)
    db.execute('UPDATE transactions SET amount_cents=-300, amount_override_cents=-300 WHERE id=?', (edited,))

    report = cash_flow_report.build(db, HOUSEHOLD, date(2024, 3, 18), 'all-time')

    assert report['income_cents'] == 750
    assert report['spent_cents'] == 1100
    assert report['groups'] == [{'name': 'Unassigned', 'spent_cents': 1100}]


def test_route_uses_household_today_and_does_not_include_shared_personal_activity(tmp_path, monkeypatch):
    monkeypatch.setenv('BUDGET_AUTH_MODE', 'local')
    monkeypatch.setenv('BUDGET_LOCAL_AUTH', 'true')
    monkeypatch.setenv('BUDGET_DEMO', '0')
    utc_now = datetime(2024, 3, 19, 2, tzinfo=timezone.utc)
    app = create_app(tmp_path, today=lambda zone: utc_now.astimezone(zone).date())
    route = '/api/reports/cash-flow'
    with TestClient(app) as client:
        assert client.get(route, params={'range': 'all-time'}).status_code == 401
        login = client.post('/api/auth/setup', json={
            'username': 'owner', 'display_name': 'Owner', 'password': 'a-good-long-password',
            'household_name': 'Test household', 'timezone': 'America/New_York',
        })
        assert login.status_code == 201
        client.headers['Authorization'] = 'Bearer ' + login.json()['token']
        with connect(app.state.db_path) as db:
            owner = db.execute("SELECT id,household_id FROM users WHERE username='owner'").fetchone()
            household = owner['household_id']
            member = db.execute('''INSERT INTO users(username,display_name,household_id,share_personal_totals)
                                   VALUES ('member','Member',?,1)''', (household,)).lastrowid
            another_household = db.execute("INSERT INTO households(name,timezone) VALUES ('Other','UTC')").lastrowid
            private_scope = (household, member, 'personal')
            private_item = db.execute('''INSERT INTO budget_items(household_id,owner_id,scope,month,name,group_name)
                                         VALUES (?,?,?,'2024-03','Private item','Private group')''', private_scope).lastrowid
            private_account = db.execute('''INSERT INTO accounts(household_id,owner_id,scope,name)
                                            VALUES (?,?,?,'Private account')''', private_scope).lastrowid
            home_scope = (household, 0, 'household')
            local_day = '2024-03-18'
            add_transaction(db, local_day, -3000, identity=private_scope, item=private_item)
            add_transaction(db, local_day, -2000, identity=(another_household, 0, 'household'))
            add_transaction(db, local_day, -1000, identity=(household, owner['id'], 'personal'))
            add_transaction(db, local_day, -40, identity=home_scope, item=private_item)
            add_transaction(db, local_day, -2500, identity=home_scope, account=private_account)
            add_transaction(db, '2024-03-19', -15, identity=home_scope)

        response = client.get(route, params={'scope': 'household', 'range': 'all-time'})
        assert response.status_code == 200
        assert response.json() == {
            'end_date': local_day, 'start_date': None, 'pending_included': False,
            'income_cents': 0, 'spent_cents': 40, 'groups': [{'name': 'Unassigned', 'spent_cents': 40}],
        }
        response = client.get(route, params={'scope': 'personal', 'range': 'all-time'})
        assert response.status_code == 200
        assert response.json()['spent_cents'] == 1000
        assert client.get(route, params={'range': 'last-month'}).status_code == 422
