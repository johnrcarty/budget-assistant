"""Explicit MCP allowlist. The caller supplies authorization and fixed API scope."""

import json
from collections.abc import Awaitable, Callable
from copy import copy
from dataclasses import dataclass
from typing import Annotated, Any, get_args

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, create_model, model_validator
from pydantic_core import PydanticUndefined

from . import models

Invoke = Callable[[str, str, dict[str, Any], dict[str, Any] | None], Awaitable[Any]]
RecordId = Annotated[int, Field(ge=1, le=2**63 - 1)]


class Arguments(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class BillId(Arguments):
    bill_id: RecordId


def _calendar_month(value: str) -> str:
    if value == '9999-12' or value.startswith('0000-'):
        raise ValueError('Choose a calendar month with a valid following month')
    return value


class MonthQuery(Arguments):
    month: Annotated[
        str, Field(pattern=r'^[0-9]{4}-(0[1-9]|1[0-2])$', description='YYYY-MM; omit for the current month.'),
        AfterValidator(_calendar_month),
    ] = Field(default_factory=str)


class ItemId(Arguments):
    item_id: RecordId


class TransactionId(Arguments):
    transaction_id: RecordId


class AccountId(Arguments):
    account_id: RecordId


class Page(Arguments):
    limit: int = Field(default=50, ge=1, le=200, description='Maximum rows to return.')
    offset: int = Field(default=0, ge=0, description='Use next_offset from the previous page.')


class TransactionQuery(MonthQuery, Page):
    include_transfers: bool = False


class TransactionSearch(Arguments):
    query: str | None = Field(None, min_length=1, max_length=200,
                              description='Literal text in the merchant description or account name.')
    start_date: str | None = Field(None, pattern=r'^\d{4}-\d{2}-\d{2}$', description='Inclusive YYYY-MM-DD.')
    end_date: str | None = Field(None, pattern=r'^\d{4}-\d{2}-\d{2}$', description='Inclusive YYYY-MM-DD.')
    account_id: RecordId | None = None
    include_transfers: bool = False
    limit: int = Field(50, ge=1, le=200)
    offset: int = Field(0, ge=0, le=2**63 - 1, description='Use next_offset from the previous page.')

    @model_validator(mode='after')
    def require_filter(self):
        if any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError('Omit filters that are not needed instead of submitting null')
        if not (self.query or self.start_date or self.end_date or self.account_id):
            raise ValueError('Provide search text, a date bound, or an account ID')
        return self


class RuleMerchantCondition(models.MerchantCondition, Arguments):
    pass


class RuleBody(models.CategorizationRule, Arguments):
    account_id: RecordId | None = None
    budget_item_id: RecordId
    extra_conditions: list[RuleMerchantCondition] = Field(default_factory=list, max_length=9)


class PatchBody(Arguments):
    model_config = ConfigDict(json_schema_extra={'minProperties': 1})

    @model_validator(mode='after')
    def require_change(self):
        if not self.model_fields_set:
            raise ValueError('Provide at least one field to update')
        return self


def _body(
    api_model: type[BaseModel], *allowed: str, patch: bool = False,
    required: tuple[str, ...] = (), nullable: tuple[str, ...] = (),
    nested: dict[str, type[Arguments]] | None = None,
) -> type[Arguments]:
    """Keep backend field constraints, but explicitly opt in to fields and nulls."""
    fields: dict[str, Any] = {}
    for key in allowed:
        info = copy(api_model.model_fields[key])
        annotation = info.annotation
        if annotation is None:
            raise TypeError(f'Missing annotation for {api_model.__name__}.{key}')
        variants = get_args(annotation)
        if type(None) in variants and key not in nullable:
            annotation, = (variant for variant in variants if variant is not type(None))
        if key.endswith('_id'):
            annotation = RecordId | None if key in nullable else RecordId
        if nested and key in nested:
            annotation = nested[key]
        if key in required:
            info.default = PydanticUndefined
        elif info.default is None and key not in nullable:
            # Optional to supply, not nullable on the wire; don't emit a null default.
            info.default = PydanticUndefined
            info.default_factory = lambda: None
        fields[key] = (annotation, info)
    suffix = ''.join(key.title().replace('_', '') for key in allowed)
    return create_model(f'Mcp{api_model.__name__}{suffix}', __base__=PatchBody if patch else Arguments, **fields)


@dataclass(frozen=True)
class Tool:
    description: str
    method: str
    path: str
    arguments_model: type[Arguments]
    path_fields: tuple[str, ...] = ()
    body_model: type[BaseModel] | None = None
    mark_paid: bool = False

    @property
    def read_only(self) -> bool:
        return self.method == 'GET'

    @property
    def input_schema(self) -> dict[str, Any]:
        return self.arguments_model.model_json_schema()

    async def call(self, arguments: dict[str, Any], invoke: Invoke) -> Any:
        # Strict JSON mode validates wire types while accepting ISO date strings.
        try:
            encoded = json.dumps(arguments, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError('Tool arguments must be a JSON object') from exc
        validated = self.arguments_model.model_validate_json(encoded, strict=True)
        fields = validated.model_dump(exclude_unset=True)
        path = self.path.format(**{key: fields.pop(key) for key in self.path_fields})
        body = {'paid': True} if self.mark_paid else fields.pop('body', None)
        if self.body_model is not None:
            body = self.body_model.model_validate(body, strict=True).model_dump(mode='json', exclude_unset=True)
        if isinstance(validated, Page):
            # Neither list API supports pagination. Bound the MCP response only.
            fields.pop('offset', None)
            fields.pop('limit', None)
            rows = await invoke(self.method, path, fields, body)
            end = validated.offset + validated.limit
            return {'items': rows[validated.offset:end], 'total': len(rows),
                    'next_offset': end if end < len(rows) else None}
        return await invoke(self.method, path, fields, body)


def _write(
    name: str, description: str, method: str, path: str, api_model: type[BaseModel], body: type[Arguments],
    *, path_fields: tuple[str, ...] = (), query: type[Arguments] = Arguments,
) -> tuple[str, Tool]:
    fields: dict[str, Any] = {'body': (body, ...)}
    fields.update({key: (RecordId, ...) for key in path_fields})
    arguments = create_model(
        ''.join(part.capitalize() for part in name.split('_')) + 'Input',
        __base__=query, **fields,
    )
    return name, Tool(description, method, path, arguments, path_fields, api_model)


_income_entry = _body(models.IncomeEntry, 'name', 'amount_cents', 'date', nullable=('date',))
_debt_details = ('debt_type', 'original_balance_cents', 'apr_basis_points', 'opened_date',
                 'term_months', 'notes', 'accrued_interest_cents', 'accrued_interest_as_of')
_loan_group = _body(models.StudentLoanGroup, 'name', 'borrower', 'servicer', 'currency', 'valuation_mode',
                    'reported_account_id', 'child_account_ids', nullable=('reported_account_id',))


TOOLS: dict[str, Tool] = {
    'get_dashboard': Tool(
        'Get monthly budget totals, category groups, bill summary and recent transactions.',
        'GET', '/api/dashboard', MonthQuery,
    ),
    'list_budget_items': Tool(
        'List a month’s budget items, planned cents, and due dates.',
        'GET', '/api/budget/items', MonthQuery,
    ),
    'list_budget_categories': Tool(
        'List budget categories and their monthly totals.',
        'GET', '/api/budget/categories', MonthQuery,
    ),
    'get_budget_item_details': Tool(
        'Get one monthly budget item’s payment status, linked transactions, and spending history.',
        'GET', '/api/budget/items/{item_id}/details', ItemId, ('item_id',),
    ),
    'list_bills': Tool(
        'List bill occurrences, unpaid first. Use each occurrence ID to record its payment. Returns a page.',
        'GET', '/api/bills', Page,
    ),
    'list_transactions': Tool(
        'List one month’s transactions, newest first. Bank transfers are excluded by default. Returns a page.',
        'GET', '/api/transactions', TransactionQuery,
    ),
    'search_transactions': Tool(
        'Search transaction inbox descriptions or accounts across months. Supports inclusive date bounds and account ID. '
        'Transfers and sweeps are excluded by default. Returns newest matching records and next_offset.',
        'GET', '/api/transactions/search', TransactionSearch,
    ),
    'get_transaction': Tool(
        'Get a single transaction and its budget or income assignment.',
        'GET', '/api/transactions/{transaction_id}', TransactionId, ('transaction_id',),
    ),
    'list_accounts': Tool(
        'List active accounts with balances, currencies, and payment schedule summaries.',
        'GET', '/api/accounts', MonthQuery,
    ),
    'list_categorization_rules': Tool(
        'List the scoped rules in priority order with the destination status for the selected month.',
        'GET', '/api/categorization/rules', MonthQuery,
    ),
    'get_account_history': Tool(
        'Read one account’s balance observations and its net worth history.',
        'GET', '/api/accounts/{account_id}/history', AccountId, ('account_id',),
    ),
    'list_student_loan_groups': Tool(
        'List student loan groups, their counted balance source, and individual member loans.',
        'GET', '/api/student-loan-groups', MonthQuery,
    ),
    'get_income': Tool(
        'Get one month’s planned income, recurring sources, and actual received amounts.',
        'GET', '/api/income', MonthQuery,
    ),
    'mark_bill_paid': Tool(
        'Mark one bill occurrence paid using its ID from list_bills. Does not send a payment.',
        'PATCH', '/api/bills/{bill_id}', BillId, ('bill_id',), models.BillPatch, mark_paid=True,
    ),
    **dict([
        _write('add_categorization_rule', 'Create a scoped rule for an active budget item in the selected month. '
               'Use condition_mode any (OR) for merchant aliases or all (AND) for required conditions. '
               'Does not apply the rule to existing transactions. Check existing rules before adding a duplicate.',
               'POST', '/api/categorization/rules', models.CategorizationRule, RuleBody, query=MonthQuery),
        _write('add_budget_item', 'Add a budget item to an existing category for the selected month.',
               'POST', '/api/budget/items', models.BudgetItem,
               _body(models.BudgetItem, 'name', 'budget_category_id', 'planned_cents', required=('budget_category_id',)),
               query=MonthQuery),
        _write('update_budget_item', 'Edit one budget item’s name, category or planned cents.',
               'PATCH', '/api/budget/items/{item_id}', models.BudgetPatch,
               _body(models.BudgetPatch, 'name', 'budget_category_id', 'planned_cents', patch=True),
               path_fields=('item_id',)),
        _write('add_budget_category', 'Add a named budget category, optionally with a hex color.',
               'POST', '/api/budget/categories', models.BudgetCategory,
               _body(models.BudgetCategory, 'name', 'color')),
        _write('update_budget_category', 'Rename or recolor a budget category.',
               'PATCH', '/api/budget/categories/{category_id}', models.BudgetCategoryPatch,
               _body(models.BudgetCategoryPatch, 'name', 'color', patch=True), path_fields=('category_id',)),
        _write('set_budget_item_payment', 'Record whether one monthly budget item is paid. Does not send a payment.',
               'PATCH', '/api/budget/items/{item_id}/payment', models.ItemPayment,
               _body(models.ItemPayment, 'paid'), path_fields=('item_id',)),
        _write('add_bill', 'Add an unpaid bill reminder, optionally with monthly recurrence.',
               'POST', '/api/bills', models.Bill,
               _body(models.Bill, 'name', 'amount_cents', 'due_date', 'autopay', 'recurrence')),
        _write('update_bill', 'Edit a bill reminder without changing payment status or ending recurrence. '
               'The API may carry changes forward to later unpaid occurrences.',
               'PATCH', '/api/bills/{bill_id}', models.BillPatch,
               _body(models.BillPatch, 'name', 'amount_cents', 'due_date', 'autopay', patch=True),
               path_fields=('bill_id',)),
        _write('add_transaction', 'Record a manual transaction: negative cents for outflows, positive for inflows. '
               'category_id is the monthly budget item ID, not a budget category ID.',
               'POST', '/api/transactions', models.Transaction,
               _body(models.Transaction, 'description', 'amount_cents', 'date', 'account_name', 'account_id',
                     'category_id', 'pending')),
        _write('update_transaction', 'Edit one transaction. Editing an imported amount preserves it as a manual override. '
               'Use the link tools to change its budget or income assignment.',
               'PATCH', '/api/transactions/{transaction_id}', models.TransactionPatch,
               _body(models.TransactionPatch, 'description', 'amount_cents', 'date', 'account_name', 'account_id',
                     'pending', patch=True), path_fields=('transaction_id',)),
        _write('add_income_entry', 'Add a planned income entry. Its expected date, if set, determines the month.',
               'POST', '/api/income/entries', models.IncomeEntry, _income_entry, query=MonthQuery),
        _write('update_income_entry', 'Edit one planned income entry. An explicit null date clears the expected date.',
               'PATCH', '/api/income/entries/{entry_id}', models.IncomeEntryPatch,
               _body(models.IncomeEntryPatch, 'name', 'amount_cents', 'date', patch=True, nullable=('date',)),
               path_fields=('entry_id',)),
        _write('add_account', 'Create a manually tracked account. Does not connect to a bank.',
               'POST', '/api/accounts', models.Account,
               _body(models.Account, 'name', 'institution', 'kind', 'balance_cents', 'currency', *_debt_details)),
        _write('update_account', 'Edit one account’s labels, recorded balance, or debt details. '
               'A later bank sync can refresh a connected balance. Does not change its bank connection.',
               'PATCH', '/api/accounts/{account_id}', models.AccountPatch,
               _body(models.AccountPatch, 'name', 'institution', 'balance_cents', *_debt_details,
                     patch=True, nullable=_debt_details), path_fields=('account_id',)),
        _write('set_account_payment_schedule', 'Set or stop an individual debt account’s payment schedule. '
               'Amount is per payment. Biweekly means every 14 days from the anchor date. '
               'Set active=false to stop future payments. Does not send money; can generate budget items and bill reminders.',
               'PUT', '/api/accounts/{account_id}/payment-schedule', models.DebtPaymentSchedule,
               _body(models.DebtPaymentSchedule, 'amount_cents', 'cadence', 'anchor_date', 'day1', 'day2',
                     'active', 'effective_from'), path_fields=('account_id',), query=MonthQuery),
        _write('add_student_loan_group', 'Group student loans for one borrower and servicer. '
               'Choose individual_loans for a roll-up or servicer_total to count a separate reported balance once.',
               'POST', '/api/student-loan-groups', models.StudentLoanGroup, _loan_group, query=MonthQuery),
        _write('update_student_loan_group', 'Replace the group details and full member list. Read the existing group first. '
               'Preserve existing members unless asked to detach them; choose the authoritative balance source explicitly.',
               'PUT', '/api/student-loan-groups/{group_id}', models.StudentLoanGroup, _loan_group,
               path_fields=('group_id',), query=MonthQuery),
        _write('link_transaction_to_budget_item', 'Manually categorize a transaction to a same-month budget item. '
               'Rules cannot overwrite this assignment. Set replace_existing only to deliberately move a prior assignment; use an empty body otherwise.',
               'POST', '/api/budget/items/{item_id}/transactions/{transaction_id}/link', models.ItemTransactionLink,
               _body(models.ItemTransactionLink, 'replace_existing'), path_fields=('item_id', 'transaction_id')),
        _write('link_transaction_to_income', 'Assign a positive deposit to an existing planned income entry. '
               'Set replace_existing only to deliberately replace a prior assignment.',
               'PUT', '/api/transactions/{transaction_id}/income', models.IncomeTransactionAssignment,
               _body(models.IncomeTransactionAssignment, 'entry_id', 'replace_existing', required=('entry_id',)),
               path_fields=('transaction_id',)),
        _write('create_income_from_transaction', 'Add a planned income entry and link a positive deposit to it. '
               'Reuse the same idempotency key when retrying this exact request.',
               'PUT', '/api/transactions/{transaction_id}/income', models.IncomeTransactionAssignment,
               _body(models.IncomeTransactionAssignment, 'create_entry', 'idempotency_key', 'replace_existing',
                     required=('create_entry', 'idempotency_key'), nested={'create_entry': _income_entry}),
               path_fields=('transaction_id',), query=MonthQuery),
    ]),
}
