import { useRef, useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { api } from "../lib/api.js";
import { cents, money } from "../lib/format.js";
import { Button, Field, IconButton } from "./ui.jsx";
import "./TransactionSplitForm.css";

function savedRows(transaction) {
  const rows = (transaction.splits || []).map((entry, key) => ({
    key,
    item:
      transaction.splits_stale && !entry.budget_item_name
        ? ""
        : String(entry.budget_item_id ?? ""),
    amount: (entry.amount_cents / 100).toFixed(2),
  }));
  while (rows.length < 2) {
    rows.push({
      key: rows.length,
      item: rows.length === 0 ? String(transaction.category_id ?? "") : "",
      amount: "",
    });
  }
  return rows;
}

export default function TransactionSplitForm({
  transaction,
  groups,
  scope,
  onSaved,
  onCancel,
  onBusyChange,
}) {
  const [rows, setRows] = useState(() => savedRows(transaction));
  const nextKey = useRef(rows.length);
  const saving = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [confirmRemove, setConfirmRemove] = useState(false);
  const categories = groups.filter(
    (group) => group.active !== false && group.items.length > 0,
  );
  const available = new Set(
    categories.flatMap((group) => group.items.map((item) => String(item.id))),
  );
  const total = Math.abs(transaction.amount_cents);
  const allocated = rows.reduce((sum, row) => sum + cents(row.amount), 0);
  const remaining = total - allocated;
  const ids = rows.map((row) => row.item);
  const valid =
    remaining === 0 &&
    new Set(ids).size === rows.length &&
    rows.every((row) => available.has(row.item) && cents(row.amount) > 0);
  const hasSplit = !!transaction.splits?.length;

  function update(key, field, value) {
    setRows((current) =>
      current.map((row) =>
        row.key === key ? { ...row, [field]: value } : row,
      ),
    );
    setError("");
  }
  async function persist(splits) {
    if (saving.current) return;
    saving.current = true;
    setBusy(true);
    onBusyChange(true);
    setError("");
    try {
      const result = await api(
        `transactions/${transaction.id}/splits?${new URLSearchParams({ scope })}`,
        {
          method: "PUT",
          body: { splits },
        },
      );
      onSaved(result);
    } catch (failure) {
      setError(
        failure.outcomeUnknown
          ? "Could not confirm the save. Close and reopen the transaction to check the split."
          : failure.message,
      );
    } finally {
      onBusyChange(false);
      saving.current = false;
      setBusy(false);
    }
  }

  return (
    <form
      className="transaction-split-editor"
      onSubmit={(event) => {
        event.preventDefault();
        if (valid && !confirmRemove)
          persist(
            rows.map((row) => ({
              budget_item_id: Number(row.item),
              amount_cents: cents(row.amount),
            })),
          );
      }}
    >
      <fieldset disabled={busy}>
        <legend>Split among budget items</legend>
        {transaction.splits_stale && (
          <p role="status">
            This split needs review. No spending is assigned to its items until
            you save a valid split.
          </p>
        )}
        <p>
          Divide this {money(total)} charge across items in this month. The bank
          transaction stays as one entry.
        </p>
        {!confirmRemove &&
          rows.map((row, index) => (
            <div className="transaction-split-row" key={row.key}>
              <Field label={`Budget item ${index + 1}`}>
                <select
                  value={row.item}
                  required
                  onChange={(event) =>
                    update(row.key, "item", event.target.value)
                  }
                >
                  <option value="">Choose an item</option>
                  {row.item && !available.has(row.item) && (
                    <option value={row.item} disabled>
                      Unavailable item
                    </option>
                  )}
                  {categories.map((group) => (
                    <optgroup key={group.id ?? group.name} label={group.name}>
                      {group.items.map((item) => (
                        <option
                          key={item.id}
                          value={item.id}
                          disabled={
                            row.item !== String(item.id) &&
                            ids.includes(String(item.id))
                          }
                        >
                          {item.name}
                        </option>
                      ))}
                    </optgroup>
                  ))}
                </select>
              </Field>
              <Field label={`Amount ${index + 1}`}>
                <input
                  type="number"
                  min="0.01"
                  step="0.01"
                  inputMode="decimal"
                  required
                  value={row.amount}
                  onChange={(event) =>
                    update(row.key, "amount", event.target.value)
                  }
                />
              </Field>
              {rows.length > 2 && (
                <IconButton
                  type="button"
                  label={`Remove row ${index + 1}`}
                  onClick={() =>
                    setRows(rows.filter(({ key }) => key !== row.key))
                  }
                >
                  <Trash2 size={16} />
                </IconButton>
              )}
            </div>
          ))}
        {!confirmRemove && (
          <div className="transaction-split-actions">
            <Button
              type="button"
              variant="secondary"
              icon={Plus}
              disabled={rows.length >= Math.min(10, available.size)}
              onClick={() => {
                const key = nextKey.current++;
                setRows([...rows, { key, item: "", amount: "" }]);
              }}
            >
              Add another item
            </Button>
            <span role="status">
              {remaining < 0
                ? `${money(-remaining)} over`
                : `${money(remaining)} left to assign`}
            </span>
          </div>
        )}
        {error && (
          <p className="inline-error" role="alert">
            {error}
          </p>
        )}
        {confirmRemove ? (
          <>
            <p>
              Remove all split amounts? This transaction will be uncategorized.
            </p>
            <div className="transaction-split-actions">
              <Button
                type="button"
                variant="secondary"
                onClick={() => setConfirmRemove(false)}
              >
                Keep split
              </Button>
              <Button type="button" onClick={() => persist([])} busy={busy}>
                Confirm remove split
              </Button>
            </div>
          </>
        ) : (
          <div className="transaction-split-actions">
            {hasSplit && (
              <Button
                type="button"
                variant="ghost"
                onClick={() => setConfirmRemove(true)}
              >
                Remove split
              </Button>
            )}
            <Button type="button" variant="secondary" onClick={onCancel}>
              Cancel split edit
            </Button>
            <Button type="submit" busy={busy} disabled={!valid}>
              Save split
            </Button>
          </div>
        )}
      </fieldset>
    </form>
  );
}
