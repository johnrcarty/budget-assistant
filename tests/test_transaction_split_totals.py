from datetime import date

import pytest
from fastapi import HTTPException

from backend import cash_flow_report, categories, item_details
from backend.app import budget_totals
from backend.database import connect, initialize


HOME = (1, 0, 'household')
PERSONAL = (1, 1, 'personal')
TODAY = date(2024, 3, 18)
MONTH = '2024-03'


@pytest.fixture
def db(tmp_path):
    path = tmp_path / 'split-totals.sqlite'
    initialize(path)
    with connect(path) as connection:
        connection.execute("INSERT INTO households(id,name,timezone) VALUES (1,'Home','UTC')")
        connection.execute("INSERT INTO users(id,household_id,username,display_name) VALUES (1,1,'owner','Owner')")
        yield connection


def add_item(db, name, group, *, month=MONTH, identity=HOME, lineage=None):
    return db.execute('''INSERT INTO budget_items(household_id,owner_id,scope,month,name,group_name,lineage_id)
                         VALUES (?,?,?,?,?,?,?)''', (*identity, month, name, group, lineage)).lastrowid


def add_transaction(db, amount, *, item=None, pending=False, day='2024-03-12', identity=HOME,
                    account=None, role='ordinary'):
    return db.execute('''INSERT INTO transactions(household_id,owner_id,scope,description,date,amount_cents,category_id,
                         pending,account_id,provider_role) VALUES (?,?,?,'Test merchant',?,?,?,?,?,?)''',
                      (*identity, day, amount, item, pending, account, role)).lastrowid


def split(db, transaction, *portions):
    db.executemany('''INSERT INTO transaction_splits(transaction_id,position,budget_item_id,live_item_id,amount_cents)
                      VALUES (?,?,?,?,?)''',
                   ((transaction, position, item, item, amount)
                    for position, (item, amount) in enumerate(portions)))


def test_monthly_categories_count_only_their_signed_allocations(db):
    groceries = add_item(db, 'Groceries', 'Food')
    prior_fuel = add_item(db, 'Fuel', 'Car', month='2024-02')
    current_fuel = add_item(db, 'Fuel', 'Car')
    private_item = add_item(db, 'Private item', 'Private category', identity=PERSONAL)
    private_other = add_item(db, 'Other private item', 'Private category', identity=PERSONAL)
    purchase = add_transaction(db, -1000, pending=True)
    split(db, purchase, (groceries, 650), (current_fuel, 350))
    add_transaction(db, 100, item=groceries)
    add_transaction(db, -300, item=prior_fuel)
    private = add_transaction(db, -9000, identity=PERSONAL)
    split(db, private, (private_item, 6500), (private_other, 2500))
    add_transaction(db, -120, item=current_fuel)

    groups = {row['name']: row for row in categories.categories_for(db, HOME, MONTH, '2024-03-01', '2024-04-01')}

    assert set(groups) == {'Saved', 'Food', 'Car'}
    assert groups['Food']['spent_cents'] == groups['Food']['items'][0]['spent_cents'] == 550
    assert groups['Car']['spent_cents'] == 770
    assert groups['Car']['items'][0]['spent_cents'] == 470
    assert groups['Car']['historical_item_spent_cents'] == 300
    assert budget_totals(db, HOME, MONTH, TODAY)['spent_cents'] == 1320


def test_item_detail_links_parent_with_only_its_signed_portion(db):
    groceries = add_item(db, 'Groceries', 'Food')
    fuel = add_item(db, 'Fuel', 'Car')
    purchase = add_transaction(db, -1000, pending=True)
    split(db, purchase, (groceries, 650), (fuel, 350))
    credit = add_transaction(db, 100, item=groceries)
    regular = add_transaction(db, -120, item=groceries)

    detail = item_details.details(db, HOME, groceries, TODAY)

    assert [(row['id'], row['amount_cents'], row['category_id'], row['is_split'])
            for row in detail['linked_transactions']] == [
        (regular, -120, groceries, False), (credit, 100, groceries, False), (purchase, -650, groceries, True),
    ]
    assert detail['item']['spent_cents'] == 670
    assert detail['item']['pending_cents'] == 650


def test_item_history_counts_allocations_across_months_for_same_lineage(db):
    lineage = item_details.create_lineage(db, HOME)
    february = add_item(db, 'Groceries', 'Food', month='2024-02', lineage=lineage)
    march = add_item(db, 'Groceries', 'Food', lineage=lineage)
    february_fuel = add_item(db, 'Fuel', 'Car', month='2024-02')
    purchase = add_transaction(db, -1000, pending=True, day='2024-02-12')
    split(db, purchase, (february, 650), (february_fuel, 350))
    add_transaction(db, 100, item=march)

    history = item_details.details(db, HOME, march, TODAY)['history']

    assert [(row['month'], row['spent_cents'], row['pending_cents']) for row in history[-2:]] == [
        ('2024-02', 650, 650), ('2024-03', -100, 0),
    ]


@pytest.mark.parametrize('stale', [False, True])
@pytest.mark.parametrize('unlink', [False, True])
def test_item_assignment_requires_clearing_split_first(db, stale, unlink):
    groceries = add_item(db, 'Groceries', 'Food')
    fuel = add_item(db, 'Fuel', 'Car')
    purchase = add_transaction(db, -1000)
    split(db, purchase, (groceries, 650), (fuel, 350))
    if stale:
        db.execute('UPDATE transactions SET amount_cents=-1100 WHERE id=?', (purchase,))

    with pytest.raises(HTTPException, match='Clear the split') as error:
        item_details.link_transaction(db, HOME, groceries, purchase, replace_existing=True, unlink=unlink)

    assert error.value.status_code == 409
    assert db.execute('SELECT category_id FROM transactions WHERE id=?', (purchase,)).fetchone()['category_id'] is None


def test_cash_flow_counts_posted_split_portions_only_inside_range(db):
    groceries = add_item(db, 'Groceries', 'Food')
    fuel = add_item(db, 'Fuel', 'Car')
    private_item = add_item(db, 'Private item', 'Private category', identity=PERSONAL)
    private_other = add_item(db, 'Other private item', 'Private category', identity=PERSONAL)
    cad = db.execute('''INSERT INTO accounts(household_id,owner_id,scope,name,currency)
                        VALUES (?,?,?,'Canadian checking','CAD')''', HOME).lastrowid
    for tx in [
        add_transaction(db, -1000),
        add_transaction(db, -1000, pending=True),
        add_transaction(db, -1000, day='2024-03-19'),
        add_transaction(db, -1000, account=cad),
        add_transaction(db, -1000, role='bank_transfer'),
    ]:
        split(db, tx, (groceries, 650), (fuel, 350))
    private = add_transaction(db, -1000, identity=PERSONAL)
    split(db, private, (private_item, 750), (private_other, 250))
    add_transaction(db, 150, item=groceries)
    add_transaction(db, 250)

    report = cash_flow_report.build(db, HOME, TODAY, '30d')

    assert report['income_cents'] == 250
    assert report['spent_cents'] == 850
    assert [(row['name'], row['spent_cents']) for row in report['groups']] == [('Food', 500), ('Car', 350)]


def test_deleted_split_item_does_not_reassign_spending_to_reused_id(db):
    groceries = add_item(db, 'Groceries', 'Food')
    fuel = add_item(db, 'Fuel', 'Car')
    purchase = add_transaction(db, -1000)
    split(db, purchase, (groceries, 650), (fuel, 350))
    db.execute('DELETE FROM budget_items WHERE id=?', (fuel,))
    replacement = add_item(db, 'Something else', 'Other')
    assert replacement == fuel

    report = cash_flow_report.build(db, HOME, TODAY, '30d')

    assert report['spent_cents'] == 1000
    assert report['groups'] == [{'name': 'Unassigned', 'spent_cents': 1000}]
    assert item_details.details(db, HOME, groceries, TODAY)['linked_transactions'] == []
    assert item_details.details(db, HOME, replacement, TODAY)['linked_transactions'] == []
