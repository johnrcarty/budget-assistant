import { useEffect, useState } from "react";
import { ArrowUpRight } from "lucide-react";
import { api } from "../lib/api.js";
import { money, monthLabel } from "../lib/format.js";
import { Button } from "./ui.jsx";
import Sankey from "./Sankey.jsx";
import "./CashFlowCard.css";

const periods = [
  ["month", "Month"],
  ["30d", "30d"],
  ["90d", "90d"],
  ["ytd", "YTD"],
  ["prior-year", "Prior year"],
  ["all-time", "All time"],
];
const dateFormat = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
  timeZone: "UTC",
});
const formatDate = (value) => dateFormat.format(new Date(`${value}T00:00:00Z`));

function RangeChart({ scope, period, revision }) {
  const [state, setState] = useState({});
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const abort = new AbortController();
    setState({});
    api(`reports/cash-flow?${new URLSearchParams({ scope, range: period })}`, {
      signal: abort.signal,
    }).then(
      (report) => {
        if (!abort.signal.aborted) setState({ report });
      },
      (error) => {
        if (!abort.signal.aborted) setState({ error: error.message });
      },
    );
    return () => abort.abort();
  }, [scope, period, attempt, revision]);

  if (state.error)
    return (
      <div className="cash-flow-status" role="alert">
        {state.error}{" "}
        <Button variant="ghost" onClick={() => setAttempt(attempt + 1)}>
          Retry
        </Button>
      </div>
    );
  if (!state.report)
    return (
      <p className="cash-flow-status" role="status">
        Loading cash flow…
      </p>
    );

  const { start_date, end_date, groups, income_cents, spent_cents } =
    state.report;
  const credits = groups.filter((group) => group.spent_cents < 0);
  return (
    <>
      <p className="cash-flow-status">
        {start_date ? `${formatDate(start_date)} – ` : "Through "}
        {formatDate(end_date)}
        {" · "}Posted activity in this budget (USD)
      </p>
      <Sankey groups={groups} income={income_cents} spent actual />
      {credits.length > 0 && (
        <details className="cash-flow-status sankey-breakdown">
          <summary>
            Refund adjustments · {money(spent_cents)} net spending
          </summary>
          <p>Categories with net refunds aren’t drawn as spending ribbons.</p>
          <dl>
            {credits.map((group) => (
              <div key={group.name}>
                <dt>{group.name}</dt>
                <dd>{money(group.spent_cents)}</dd>
              </div>
            ))}
          </dl>
        </details>
      )}
    </>
  );
}

export default function CashFlowCard({
  scope,
  month,
  income,
  groups,
  spent,
  onMode,
  onBudget,
  revision,
}) {
  const [period, setPeriod] = useState("month");
  const monthly = period === "month";
  return (
    <section className="card flow-card" aria-label="Cash flow">
      <div className="card-heading">
        <div>
          <p className="eyebrow">FOLLOW THE FLOW</p>
          <h2>Where your money goes</h2>
        </div>
        {monthly && (
          <div className="mini-toggle">
            <button
              className={!spent ? "active" : ""}
              aria-pressed={!spent}
              onClick={() => onMode(false)}
            >
              Plan
            </button>
            <button
              className={spent ? "active" : ""}
              aria-pressed={spent}
              onClick={() => onMode(true)}
            >
              Activity
            </button>
          </div>
        )}
      </div>
      <div
        className="cash-flow-periods"
        role="group"
        aria-label="Cash flow date range"
      >
        {periods.map(([value, label]) => (
          <button
            type="button"
            key={value}
            aria-pressed={period === value}
            onClick={() => setPeriod(value)}
          >
            {label}
          </button>
        ))}
      </div>
      {monthly ? (
        <>
          <p className="cash-flow-status">{monthLabel(month)}</p>
          <Sankey income={income} groups={groups} spent={spent} />
        </>
      ) : (
        <RangeChart
          key={`${scope}:${period}`}
          scope={scope}
          period={period}
          revision={revision}
        />
      )}
      <div className="flow-footer">
        <span>
          <span className="legend-dot" />
          {monthly
            ? spent
              ? "Expected income → spending so far"
              : "Income → your plan → every purpose"
            : "Income received → spending by category"}
        </span>
        <button className="text-button" onClick={onBudget}>
          Shape your budget <ArrowUpRight size={14} />
        </button>
      </div>
    </section>
  );
}
