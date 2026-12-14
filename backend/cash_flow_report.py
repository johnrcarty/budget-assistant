"""Read-only cash flow across an exact household or personal scope."""

from datetime import date, timedelta
from typing import Literal


CashFlowRange = Literal['30d', '90d', 'ytd', 'prior-year', 'all-time']


def _bounds(today: date, range_name: CashFlowRange) -> tuple[date | None, date]:
    if range_name in ('30d', '90d'):
        start = today - timedelta(days=29 if range_name == '30d' else 89)
    elif range_name == 'ytd':
        start = date(today.year, 1, 1)
    elif range_name == 'prior-year':
        return date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
    elif range_name == 'all-time':
        start = None
    else:
        raise ValueError(f'Unsupported cash-flow range: {range_name}')
    return start, today


def build(db, identity, today: date, range_name: CashFlowRange) -> dict:
    """Aggregate posted cash flow; categorized credits offset the group's spending."""
    start, end = _bounds(today, range_name)
    params = (*identity, (end + timedelta(days=1)).isoformat())
    date_start = 'AND t.date>=?' if start else ''
    if start:
        params += (start.isoformat(),)

    rows = db.execute(f'''WITH activity AS (
        SELECT t.allocation_cents AS amount_cents, i.id AS item_id, COALESCE(c.name,i.group_name) AS group_name,
               COALESCE(c.color,i.color) AS color
        FROM budget_transaction_allocations t
        LEFT JOIN budget_items i ON i.id=t.allocation_item_id AND i.household_id=t.household_id
            AND i.owner_id=t.owner_id AND i.scope=t.scope
        LEFT JOIN budget_categories c ON c.id=i.budget_category_id AND c.household_id=i.household_id
            AND c.owner_id=i.owner_id AND c.scope=i.scope
        WHERE t.household_id=? AND t.owner_id=? AND t.scope=? AND t.date<? {date_start}
            AND t.pending=0
            AND COALESCE(t.provider_role_override,t.provider_role)='ordinary'
            AND (t.account_id IS NULL OR EXISTS (
                SELECT 1 FROM accounts a WHERE a.id=t.account_id AND a.household_id=t.household_id
                    AND a.owner_id=t.owner_id AND a.scope=t.scope AND a.currency='USD'
            ))
    )
    SELECT COALESCE(group_name,'Unassigned') AS name, MIN(color) AS color,
           SUM(CASE WHEN item_id IS NULL AND amount_cents>0 THEN amount_cents ELSE 0 END) AS income_cents,
           SUM(CASE WHEN item_id IS NOT NULL OR amount_cents<0 THEN -amount_cents ELSE 0 END) AS spent_cents
    FROM activity
    GROUP BY COALESCE(group_name,'Unassigned')
    ORDER BY spent_cents DESC, name COLLATE NOCASE, name''', params)

    income_cents = spent_cents = 0
    groups = []
    for row in rows:
        income_cents += row['income_cents']
        spent_cents += row['spent_cents']
        if row['spent_cents']:
            group = {'name': row['name'], 'spent_cents': row['spent_cents']}
            if row['color']:
                group['color'] = row['color']
            groups.append(group)
    return {
        'income_cents': income_cents, 'spent_cents': spent_cents, 'groups': groups,
        'start_date': start.isoformat() if start else None, 'end_date': end.isoformat(),
        'pending_included': False,
    }
