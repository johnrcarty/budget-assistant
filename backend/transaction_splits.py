"""Manual expense allocations; the bank ledger remains the source of truth."""
from fastapi import HTTPException


# Correlate on the parent so a scoped report need not aggregate splits for
# other transactions or households. Archived categories retain their history.
_VALID_SPLIT = '''t.amount_cents<0 AND COALESCE(t.provider_role_override,t.provider_role)='ordinary'
    AND t.category_id IS NULL AND t.income_entry_id IS NULL
    AND (t.account_id IS NULL OR EXISTS (
      SELECT 1 FROM accounts a WHERE a.id=t.account_id AND a.household_id=t.household_id
        AND a.owner_id=t.owner_id AND a.scope=t.scope AND a.currency='USD'
        AND a.kind IN ('checking','savings','credit')
    ))
    AND -t.amount_cents=(SELECT SUM(x.amount_cents) FROM transaction_splits x
      LEFT JOIN budget_items i ON i.id=x.live_item_id AND i.household_id=t.household_id
        AND i.owner_id=t.owner_id AND i.scope=t.scope AND i.month=substr(t.date,1,7)
      WHERE x.transaction_id=t.id
      GROUP BY x.transaction_id HAVING COUNT(i.id)=COUNT(*))'''


def install_views(db):
    # Installed after additive migrations, since these reference newer columns.
    db.execute(f'''CREATE VIEW IF NOT EXISTS budget_transaction_allocations AS
        SELECT t.*,
          CASE WHEN s.position IS NOT NULL THEN s.budget_item_id
               WHEN NOT EXISTS (SELECT 1 FROM transaction_splits x WHERE x.transaction_id=t.id)
               THEN t.category_id END AS allocation_item_id,
          COALESCE(-s.amount_cents,t.amount_cents) AS allocation_cents
        FROM transactions t LEFT JOIN transaction_splits s ON s.transaction_id=t.id
          AND ({_VALID_SPLIT})''')


def has_splits(db, transaction_id):
    return db.execute('SELECT 1 FROM transaction_splits WHERE transaction_id=? LIMIT 1', (transaction_id,)).fetchone() is not None


def replace(db, transaction, splits):
    transaction_id = transaction['id']
    if not splits:
        db.execute('DELETE FROM transaction_splits WHERE transaction_id=?', (transaction_id,))
        return

    identity = tuple(transaction[key] for key in ('household_id', 'owner_id', 'scope'))
    if transaction['income_entry_id'] is not None:
        raise HTTPException(409, 'Unlink this transaction from income before splitting it')
    if transaction['amount_cents'] >= 0 or (transaction['provider_role_override'] or transaction['provider_role']) != 'ordinary':
        raise HTTPException(422, 'Only ordinary expenses can be split')
    if transaction['account_id'] is not None and not db.execute('''SELECT 1 FROM accounts
        WHERE id=? AND household_id=? AND owner_id=? AND scope=? AND currency='USD'
          AND kind IN ('checking','savings','credit')''', (transaction['account_id'], *identity)).fetchone():
        raise HTTPException(422, 'Only USD expenses from a transaction account can be split')

    ids = [allocation.budget_item_id for allocation in splits]
    if len(set(ids)) != len(ids):
        raise HTTPException(422, 'Choose a different budget item for each split')
    if sum(allocation.amount_cents for allocation in splits) != -transaction['amount_cents']:
        raise HTTPException(422, 'Split amounts must add up to the expense total')
    for item_id in ids:
        item = db.execute('''SELECT i.month,c.active FROM budget_items i
            LEFT JOIN budget_categories c ON c.id=i.budget_category_id AND c.household_id=i.household_id
              AND c.owner_id=i.owner_id AND c.scope=i.scope
            WHERE i.id=? AND i.household_id=? AND i.owner_id=? AND i.scope=?''', (item_id, *identity)).fetchone()
        if item is None:
            raise HTTPException(404, 'Budget item not found')
        if item['month'] != transaction['date'][:7] or not item['active']:
            raise HTTPException(422, 'Choose an active budget item in the transaction month')

    db.execute('DELETE FROM transaction_splits WHERE transaction_id=?', (transaction_id,))
    db.execute("""UPDATE transactions SET category_id=NULL,category_source='manual',categorization_rule_id=NULL
        WHERE id=?""", (transaction_id,))
    db.executemany('''INSERT INTO transaction_splits(transaction_id,position,budget_item_id,live_item_id,amount_cents)
        VALUES (?,?,?,?,?)''', [(transaction_id, pos, row.budget_item_id, row.budget_item_id, row.amount_cents)
                               for pos, row in enumerate(splits)])


def payloads(db, transaction_ids):
    """Batch-enrich already scoped parent IDs within the caller's snapshot."""
    by_id = {}
    for start in range(0, len(transaction_ids), 500):
        batch = transaction_ids[start:start + 500]
        ids = ','.join('?' for _ in batch)
        for row in db.execute(f'''SELECT s.transaction_id,s.budget_item_id,s.amount_cents,i.name,
                NOT COALESCE(({_VALID_SPLIT}),0) AS stale
            FROM transaction_splits s JOIN transactions t ON t.id=s.transaction_id
            LEFT JOIN budget_items i ON i.id=s.live_item_id AND i.household_id=t.household_id
              AND i.owner_id=t.owner_id AND i.scope=t.scope
            WHERE s.transaction_id IN ({ids}) ORDER BY s.transaction_id,s.position''', batch):
            result = by_id.setdefault(row['transaction_id'], {'splits': [], 'splits_stale': bool(row['stale'])})
            allocation = {key: row[key] for key in ('budget_item_id', 'amount_cents')}
            if row['name'] is not None:
                allocation['budget_item_name'] = row['name']
            result['splits'].append(allocation)
    return by_id


def require_unsplit(db, transaction_id):
    if has_splits(db, transaction_id):
        raise HTTPException(409, 'Clear the split allocations before changing this assignment')


def guard_transaction_edit(transaction, updates):
    if (updates.get('category_id') is not None
        or any(updates.get(key, transaction[key]) != transaction[key]
               for key in ('amount_cents', 'provider_role_override', 'account_id'))
        or str(updates.get('date', transaction['date']))[:7] != transaction['date'][:7]):
        raise HTTPException(409, 'Clear the split allocations before changing the category, amount, month, account, or role')
    # Supplying the same imported amount as part of a metadata edit must not
    # create a new manual amount override or freeze future provider corrections.
    updates.pop('amount_cents', None)
