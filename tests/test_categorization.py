"""Rule engine, bank overlap, manual choices, and reviewed backfills."""
from datetime import datetime, timezone

from backend import simplefin
from backend.database import connect, initialize
from test_account_debt_history import home, feed


def target(client, actor, name='Coffee'):
    response = client.post('/api/budget/items?month=2026-10', headers=actor,
                           json={'name': name, 'group_name': 'Daily spending'})
    assert response.status_code == 201, response.text
    return response.json()


def rule(client, actor, item, **changes):
    response = client.post('/api/categorization/rules', headers=actor, json={
        'name': 'Coffee rule', 'merchant_text': 'coffee',
        'budget_item_id': item['id'], **changes})
    assert response.status_code == 201, response.text
    return response.json()


def purchase(client, actor, **changes):
    response = client.post('/api/transactions', headers=actor, json={
        'description': 'Coffee bar', 'amount_cents': -999,
        'date': '2026-10-02', **changes})
    assert response.status_code == 201, response.text
    return response.json()


def preview(client, actor, **options):
    response = client.post('/api/categorization/preview', headers=actor,
                           json={'month': '2026-10', **options})
    assert response.status_code == 200, response.text
    return response.json()


def ledger(client, actor, month='2026-10'):
    return client.get('/api/transactions', headers=actor,
                      params={'month': month}).json()


def test_rerun_selected_then_all_respects_priority_and_month(home):
    _, client, owner, _, _ = home
    first, second = target(client, owner, 'First'), target(client, owner, 'Second')
    leading = rule(client, owner, first)
    selected = rule(client, owner, second)
    coffee = purchase(client, owner)
    assert coffee['category_id'] == first['id']
    assert preview(client, owner)['matches'] == []  # Existing backfill still skips automatic entries.
    assert client.post('/api/budget/copy', headers=owner,
                       json={'from_month': '2026-10', 'to_month': '2026-11'}).status_code == 201
    november = purchase(client, owner, date='2026-11-02')
    assert november['category_id'] is not None

    options = {'mode': 'rerun', 'rule_ids': [selected['id']]}
    review = preview(client, owner, **options)
    assert [(r['transaction_id'], r['budget_item_id'], r['rule_id']) for r in review['matches']] == [
        (coffee['id'], second['id'], selected['id'])]
    assert ledger(client, owner)[0]['category_id'] == first['id']
    result = client.post('/api/categorization/apply', headers=owner,
                         json={'preview_token': review['preview_token'], **options})
    assert result.status_code == 200 and result.json()['applied'] == 1
    assert ledger(client, owner)[0]['category_id'] == second['id']
    assert ledger(client, owner, '2026-11')[0]['category_id'] == november['category_id']

    options = {'mode': 'rerun'}
    review = preview(client, owner, **options)
    assert [r['rule_id'] for r in review['matches']] == [leading['id']]
    result = client.post('/api/categorization/apply', headers=owner,
                         json={'preview_token': review['preview_token'], **options})
    assert result.status_code == 200 and result.json()['applied'] == 1
    assert ledger(client, owner)[0]['categorization_rule_id'] == leading['id']
    assert preview(client, owner, **options)['matches'] == []


def test_rerun_rejects_invalid_selections_and_binds_preview_to_exact_selection(home):
    _, client, owner, _, outsider = home
    item = target(client, owner)
    coffee = purchase(client, owner)
    leading = rule(client, owner, item)
    paused = rule(client, owner, item, active=False)
    other = rule(client, outsider, target(client, outsider))
    for ids in ([], [leading['id'], leading['id']], [True], [str(leading['id'])],
                [paused['id']], [other['id']], [99999]):
        response = client.post('/api/categorization/preview', headers=owner,
                               json={'month': '2026-10', 'mode': 'rerun', 'rule_ids': ids})
        assert response.status_code == 422, response.text

    options = {'mode': 'rerun', 'rule_ids': [leading['id']]}
    review = preview(client, owner, **options)
    assert [r['transaction_id'] for r in review['matches']] == [coffee['id']]
    token = {'preview_token': review['preview_token']}
    assert client.post('/api/categorization/apply', headers=owner,
                       json={**token, 'mode': 'rerun'}).status_code == 409  # Same result, different selection.
    assert client.post('/api/categorization/apply', headers=outsider,
                       json={**token, **options}).status_code == 404
    assert client.post('/api/categorization/apply?scope=personal', headers=owner,
                       json={**token, **options}).status_code == 404
    assert client.patch(f"/api/categorization/rules/{leading['id']}", headers=owner,
                        json={'active': False}).status_code == 200
    assert client.post('/api/categorization/apply', headers=owner,
                       json={**token, **options}).status_code == 409
    assert ledger(client, owner)[0]['category_id'] is None


def test_rerun_preserves_manual_choices_income_links_transfers_and_unresolved_assignments(home):
    _, client, owner, _, _ = home
    old, new = target(client, owner, 'Old'), target(client, owner, 'New')
    rule(client, owner, old, direction='any')
    automatic = purchase(client, owner, description='Coffee bar')
    unresolved = purchase(client, owner, description='Coffee kiosk')
    manual = purchase(client, owner, category_id=old['id'])
    cleared = purchase(client, owner, category_id=None)
    transfer = purchase(client, owner, provider_role_override='bank_transfer')
    receipt = purchase(client, owner, amount_cents=100)
    income = client.post('/api/income/entries?month=2026-10', headers=owner,
                         json={'name': 'Receipt', 'amount_cents': 100, 'date': '2026-10-02'}).json()
    assert client.put(f"/api/transactions/{receipt['id']}/income", headers=owner,
                      json={'entry_id': income['id'], 'replace_existing': True}).status_code == 200
    selected = rule(client, owner, new, merchant_text='Coffee bar', direction='any')
    options = {'mode': 'rerun', 'rule_ids': [selected['id']]}
    review = preview(client, owner, **options)
    assert [r['transaction_id'] for r in review['matches']] == [automatic['id']]
    assert [r['transaction_id'] for r in review['skipped']] == [unresolved['id']]
    assert review['counts']['protected_manual'] == 3
    result = client.post('/api/categorization/apply', headers=owner,
                         json={'preview_token': review['preview_token'], **options})
    assert result.status_code == 200 and result.json()['applied'] == 1
    response = client.get('/api/transactions?month=2026-10&include_transfers=true', headers=owner)
    assert response.status_code == 200
    after = {r['id']: r for r in response.json()}
    assert after[automatic['id']]['category_id'] == new['id']
    for row in (unresolved, manual, cleared, transfer):
        assert after[row['id']]['category_id'] == row['category_id']
        assert after[row['id']]['category_source'] == row['category_source']
    assert after[receipt['id']]['income_entry_id'] == income['id']
    assert after[receipt['id']]['category_id'] is None


def test_doordash_preview_identifies_missing_destination_and_retargeting_works(home):
    _, client, owner, _, _ = home
    delivery = client.post('/api/budget/items?month=2026-09', headers=owner,
                           json={'name': 'Delivery', 'group_name': 'Food'}).json()
    restaurants = target(client, owner, 'Restaurants')
    saved = rule(client, owner, delivery, name='DoorDash', merchant_text='DoorDash')
    transaction = purchase(client, owner, description='POS DEBIT DD *DOORDASH 855-431', pending=True)
    assert transaction['category_id'] is None
    skipped = next(r for r in preview(client, owner)['skipped'] if r['transaction_id'] == transaction['id'])
    assert (skipped['reason'], skipped.get('rule_name')) == ('target_missing_in_month', 'DoorDash')
    response = client.patch(f"/api/categorization/rules/{saved['id']}?month=2026-10",
                            headers=owner, json={'budget_item_id': restaurants['id']})
    assert response.json()['target_available']
    assert preview(client, owner)['matches'][0]['budget_item_id'] == restaurants['id']


def test_rule_matches_any_alias_or_all_conditions(home):
    _, client, owner, _, _ = home
    restaurants = target(client, owner, 'Restaurants')
    saved = rule(client, owner, restaurants, merchant_text='DoorDash', condition_mode='any',
                 extra_conditions=[{'merchant_text': 'Door Dash', 'match_type': 'contains'},
                                   {'merchant_text': 'DD', 'match_type': 'exact'}])
    for name in ('POS DD *DOORDASH', 'POS DOOR DASH', 'dd'):
        assert purchase(client, owner, description=name)['category_id'] == restaurants['id']
    assert purchase(client, owner, description='DD unrelated')['category_id'] is None
    assert purchase(client, owner, description='POS DOOR DASH', amount_cents=100)['category_id'] is None
    response = client.patch(f"/api/categorization/rules/{saved['id']}", headers=owner,
                            json={'condition_mode': 'all', 'extra_conditions': [{'merchant_text': 'market'}]})
    assert response.status_code == 200
    assert response.json()['condition_mode'] == 'all'
    assert purchase(client, owner, description='POS DOORDASH')['category_id'] is None
    assert purchase(client, owner, description='POS DOORDASH MARKET')['category_id'] == restaurants['id']


def test_existing_single_condition_rule_survives_schema_upgrade(home):
    app, client, owner, _, _ = home
    item = target(client, owner)
    saved = rule(client, owner, item)
    with connect(app.state.db_path) as db:
        db.execute('ALTER TABLE categorization_rules DROP COLUMN extra_conditions')
        db.execute('ALTER TABLE categorization_rules DROP COLUMN condition_mode')
    initialize(app.state.db_path)
    initialize(app.state.db_path)
    result = client.get('/api/categorization/rules?month=2026-10', headers=owner).json()[0]
    assert (result['id'], result['condition_mode'], result['extra_conditions']) == (saved['id'], 'all', [])
    assert purchase(client, owner)['category_id'] == item['id']


def test_literal_normalization_priority_direction_and_exact_account_filter(home):
    _, client, owner, _, _ = home
    a, b = target(client, owner, 'First'), target(client, owner, 'Second')
    account = client.post('/api/accounts', headers=owner,
                          json={'name': 'Checking'}).json()['id']
    broad = rule(client, owner, a)
    exact = rule(client, owner, b, merchant_text=' COFFEE   BAR ',
                 match_type='exact', account_id=account)
    assert purchase(client, owner, account_id=account,
                    description='Coffee\tbar')['category_id'] == a['id']
    reordered = client.post('/api/categorization/rules/reorder', headers=owner,
                            json={'rule_ids': [exact['id'], broad['id']]})
    assert reordered.status_code == 200
    selected = purchase(client, owner, account_id=account)
    assert selected['category_id'] == b['id']
    assert selected['category_source'] == 'automatic'
    assert purchase(client, owner)['category_id'] == a['id']
    assert purchase(client, owner, amount_cents=100)['category_id'] is None
    rule(client, owner, b, merchant_text='.*MARKET.*', direction='inflow')
    assert purchase(client, owner, description='MARKET',
                    amount_cents=100)['category_id'] is None
    assert purchase(client, owner, description='.*market.*',
                    amount_cents=100)['category_id'] == b['id']
    assert client.delete(f"/api/categorization/rules/{exact['id']}",
                         headers=owner).status_code == 204
    preserved = next(row for row in ledger(client, owner)
                     if row['id'] == selected['id'])
    assert preserved['category_id'] == b['id']
    assert preserved['category_source'] == 'automatic'
    assert preserved['categorization_rule_id'] is None


def test_preview_stale_rules_new_rows_one_time_and_explicit_manual_clear_reset(home):
    app, client, owner, _, _ = home
    item = target(client, owner)
    old = purchase(client, owner)
    assigned = purchase(client, owner, category_id=item['id'])
    kept = purchase(client, owner, category_id=None)
    saved = rule(client, owner, item)
    assert next(row for row in ledger(client, owner)
                if row['id'] == old['id'])['category_id'] is None
    p = preview(client, owner)
    assert {row['transaction_id'] for row in p['matches']} == {old['id']}
    assert p['counts']['protected_manual'] == 2
    assert client.patch(f"/api/categorization/rules/{saved['id']}",
                        headers=owner, json={'merchant_text': 'other'}).status_code == 200
    assert client.post('/api/categorization/apply', headers=owner,
                       json={'preview_token': p['preview_token']}).status_code == 409
    client.patch(f"/api/categorization/rules/{saved['id']}", headers=owner,
                 json={'merchant_text': 'coffee'})
    p = preview(client, owner)
    purchase(client, owner, description='An unrelated new receipt')
    assert client.post('/api/categorization/apply', headers=owner,
                       json={'preview_token': p['preview_token']}).status_code == 409
    p = preview(client, owner)
    applied = client.post('/api/categorization/apply', headers=owner,
                          json={'preview_token': p['preview_token']})
    assert applied.status_code == 200 and applied.json()['applied'] == 1
    assert client.post('/api/categorization/apply', headers=owner,
                       json={'preview_token': p['preview_token']}).status_code == 409
    reset = client.post(f"/api/transactions/{kept['id']}/categorization/reset", headers=owner)
    assert reset.status_code == 200 and reset.json()['category_id'] == item['id']
    assert reset.json()['category_source'] == 'automatic'
    assert client.post(f"/api/transactions/{assigned['id']}/categorization/reset",
                       headers=owner).status_code == 409
    with connect(app.state.db_path) as db:
        assert db.execute('SELECT amount_cents,date,pending FROM transactions WHERE id=?',
                          (old['id'],)).fetchone()[:] == (-999, '2026-10-02', 0)
        assert db.execute('SELECT COUNT(*) FROM bills').fetchone()[0] == 0


def test_bank_overlap_month_repair_preserves_override_manual_clear_and_exclusion(home):
    app, client, owner, _, _ = home
    item = target(client, owner)
    payload = feed()
    payload['accounts'][0]['transactions'][0]['pending'] = True
    simplefin.import_accounts(app.state.db_path, 1, 'household', payload)
    rule(client, owner, item, merchant_text='fixture')
    simplefin.import_accounts(app.state.db_path, 1, 'household', payload)
    old = ledger(client, owner)[0]
    assert old['category_id'] == item['id'] and old['category_source'] == 'automatic'
    assert client.patch(f"/api/transactions/{old['id']}", headers=owner,
                        json={'amount_cents': -321}).status_code == 200
    with connect(app.state.db_path) as db:
        external = db.execute('SELECT external_id FROM transactions WHERE id=?',
                              (old['id'],)).fetchone()[0]
    incoming = payload['accounts'][0]['transactions'][0]
    incoming.update(posted=int(datetime(2026, 11, 1, 15, tzinfo=timezone.utc).timestamp()),
                    pending=False, amount='200.00')
    simplefin.import_accounts(app.state.db_path, 1, 'household', payload)
    missing = ledger(client, owner, '2026-11')[0]
    assert missing['category_id'] is None and missing['amount_cents'] == -321
    assert client.post('/api/budget/copy', headers=owner,
                       json={'from_month': '2026-10', 'to_month': '2026-11'}).status_code == 201
    november = client.get('/api/budget/items?month=2026-11', headers=owner).json()[0]['id']
    simplefin.import_accounts(app.state.db_path, 1, 'household', payload)
    moved = ledger(client, owner, '2026-11')[0]
    assert moved['id'] == old['id'] and moved['category_id'] == november
    assert moved['amount_cents'] == -321 and moved['pending'] is False
    assert client.patch(f"/api/transactions/{old['id']}", headers=owner,
                        json={'category_id': None}).json()['manual_category_lock']
    simplefin.import_accounts(app.state.db_path, 1, 'household', payload)
    assert ledger(client, owner, '2026-11')[0]['category_id'] is None
    with connect(app.state.db_path) as db:
        row = db.execute('SELECT external_id,amount_override_cents FROM transactions WHERE id=?',
                         (old['id'],)).fetchone()
        assert row[:] == (external, -321)
    assert client.delete(f"/api/transactions/{old['id']}", headers=owner).status_code == 204
    simplefin.import_accounts(app.state.db_path, 1, 'household', payload)
    assert ledger(client, owner, '2026-11') == []
    with connect(app.state.db_path) as db:
        assert db.execute('SELECT COUNT(*) FROM transaction_exclusions').fetchone()[0] == 1


def test_date_patch_and_item_drawer_explicit_actions_preserve_manual_provenance(home):
    _, client, owner, _, _ = home
    item = target(client, owner)
    rule(client, owner, item)
    row = purchase(client, owner)
    assert client.post('/api/budget/copy', headers=owner,
                       json={'from_month': '2026-10', 'to_month': '2026-11'}).status_code == 201
    november = client.get('/api/budget/items?month=2026-11', headers=owner).json()[0]['id']
    changed = client.patch(f"/api/transactions/{row['id']}", headers=owner,
                           json={'date': '2026-11-01'})
    assert changed.status_code == 200 and changed.json()['category_id'] == november
    assert changed.json()['amount_cents'] == -999 and changed.json()['category_source'] == 'automatic'
    linked = client.post(f"/api/budget/items/{november}/transactions/{row['id']}/link",
                         headers=owner, json={})
    assert linked.status_code == 200
    assert linked.json()['linked_transactions'][0]['category_source'] == 'manual'
    assert client.delete(f"/api/budget/items/{november}/transactions/{row['id']}/link",
                         headers=owner).status_code == 200
    assert ledger(client, owner, '2026-11')[0]['manual_category_lock']
    created = client.post(f"/api/budget/items/{item['id']}/transactions", headers=owner,
                          json={'description': 'Coffee linked', 'amount_cents': -1,
                                'date': '2026-10-02'})
    assert created.status_code == 201
    assert created.json()['linked_transactions'][0]['category_source'] == 'manual'
    manual = purchase(client, owner, category_id=item['id'])
    assert client.patch(f"/api/transactions/{manual['id']}", headers=owner,
                        json={'date': '2026-11-01'}).status_code == 422


def test_first_matching_archived_missing_target_is_skipped_without_creating_plans(home):
    app, client, owner, _, _ = home
    first, fallback = target(client, owner, 'First'), target(client, owner, 'Fallback')
    leading = rule(client, owner, first)
    rule(client, owner, fallback)
    assert client.patch(f"/api/budget/categories/{first['budget_category_id']}",
                        headers=owner, json={'active': False}).status_code == 200
    assert purchase(client, owner)['category_id'] is None
    p = preview(client, owner)
    assert p['matches'] == [] and p['skipped'][0]['reason'] == 'target_category_archived'
    client.patch(f"/api/categorization/rules/{leading['id']}", headers=owner,
                 json={'active': False})
    # Both items share one category, so restoring it makes the fallback available.
    client.patch(f"/api/budget/categories/{first['budget_category_id']}", headers=owner,
                 json={'active': True})
    assert purchase(client, owner)['category_id'] == fallback['id']
    assert purchase(client, owner, date='2026-11-02')['category_id'] is None
    with connect(app.state.db_path) as db:
        assert db.execute('SELECT COUNT(*) FROM budget_items').fetchone()[0] == 2
        assert db.execute('SELECT COUNT(*) FROM bills').fetchone()[0] == 0


def test_models_reject_blank_and_coerced_order_ids_and_non_budget_account_filters(home):
    _, client, owner, _, _ = home
    item = target(client, owner)
    assert client.post('/api/categorization/rules', headers=owner, json={
        'name': 'Blank', 'merchant_text': '   ', 'budget_item_id': item['id']}).status_code == 422
    for ids in ([True], ['1'], [-1]):
        assert client.post('/api/categorization/rules/reorder', headers=owner,
                           json={'rule_ids': ids}).status_code == 422
    for body in ({'name': 'Loan', 'kind': 'loan'}, {'name': 'EUR', 'currency': 'EUR'}):
        account = client.post('/api/accounts', headers=owner, json=body).json()['id']
        assert client.post('/api/categorization/rules', headers=owner, json={
            'name': 'Invalid account', 'merchant_text': 'coffee',
            'budget_item_id': item['id'], 'account_id': account}).status_code == 422
