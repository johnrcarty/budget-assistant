import { useEffect, useRef, useState } from "react";
import { Copy, KeyRound, Plus } from "lucide-react";
import { api } from "../lib/api.js";
import { Button, Field } from "./ui.jsx";
import "./McpTokenSettings.css";

const tokenPath = "integrations/mcp-tokens";
const manageHeaders = { "X-Budget-MCP-Manage": "1" };
const dateFormat = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
  timeStyle: "short",
});

function tokenMetadata({ id, label, scope, access, created_at, expires_at }) {
  return { id, label, scope, access, created_at, expires_at };
}

function TokenTime({ value }) {
  const date = new Date(value);
  return value && !Number.isNaN(date.getTime()) ? (
    <time dateTime={value}>{dateFormat.format(date)}</time>
  ) : (
    "Not specified"
  );
}

export default function McpTokenSettings() {
  const [tokens, setTokens] = useState(null);
  const [listError, setListError] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const [pending, setPending] = useState(null);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [label, setLabel] = useState("");
  const [revealed, setRevealed] = useState(null);
  const labelInput = useRef(null);
  const tokenInput = useRef(null);
  const restoreLabelFocus = useRef(false);

  useEffect(() => {
    let active = true;
    api(tokenPath, { cache: "no-store" })
      .then((rows) => {
        if (active) setTokens(rows.map(tokenMetadata));
      })
      .catch(() => {
        if (active) setListError(true);
      });
    return () => {
      active = false;
    };
  }, [reloadKey]);

  useEffect(() => {
    if (revealed) {
      tokenInput.current?.focus();
    } else if (restoreLabelFocus.current) {
      restoreLabelFocus.current = false;
      labelInput.current?.focus();
    }
  }, [revealed]);

  function refreshTokens() {
    setTokens(null);
    setListError(false);
    setReloadKey((key) => key + 1);
  }

  async function createToken(event) {
    event.preventDefault();
    if (pending || revealed || tokens === null || !label.trim()) return;
    const form = event.currentTarget;
    const values = new FormData(form);
    const scope = values.get("scope");
    const access = values.get("access");
    setPending({ type: "create" });
    setError("");
    setStatus("");
    try {
      const result = await api(tokenPath, {
        method: "POST",
        headers: manageHeaders,
        cache: "no-store",
        body: { label: label.trim(), scope, access },
      });
      if (typeof result?.token !== "string" || !result.token) {
        setError(
          "The token could not be shown. Check the list and revoke any new token before trying again.",
        );
        refreshTokens();
        return;
      }
      const metadata = tokenMetadata(result);
      setRevealed({
        id: metadata.id,
        token: result.token,
        expires_at: metadata.expires_at,
      });
      setTokens((rows) => [metadata, ...rows]);
      setLabel("");
      form.reset();
    } catch (error) {
      if (error.outcomeUnknown) {
        setError(
          "Couldn't confirm creation. Check the refreshed list and revoke any new token before trying again.",
        );
        refreshTokens();
      } else {
        setError(
          "Couldn't create the MCP token. Check your session and try again.",
        );
      }
    } finally {
      setPending(null);
    }
  }

  async function revokeToken(record) {
    if (
      pending ||
      !window.confirm(
        `Revoke “${record.label}”? Clients using this token will lose access.`,
      )
    )
      return;
    setPending({ type: "revoke", id: record.id });
    setError("");
    setStatus("");
    try {
      await api(`${tokenPath}/${encodeURIComponent(record.id)}`, {
        method: "DELETE",
        headers: manageHeaders,
      });
      setTokens((rows) => rows.filter((row) => row.id !== record.id));
      if (revealed?.id === record.id) setRevealed(null);
      setStatus("Token revoked.");
    } catch (error) {
      setError(
        error.outcomeUnknown
          ? "Couldn't confirm revocation. Check the refreshed token list."
          : "Couldn't revoke the token. Check the refreshed token list before trying again.",
      );
      if (revealed?.id === record.id) setRevealed(null);
      refreshTokens();
    } finally {
      setPending(null);
    }
  }

  async function copyToken() {
    try {
      await navigator.clipboard.writeText(revealed.token);
      setStatus("Token copied.");
    } catch {
      tokenInput.current?.focus();
      tokenInput.current?.select();
      setStatus("Clipboard unavailable. Copy the selected token manually.");
    }
  }

  return (
    <section
      className="card setting-card mcp-token-settings"
      aria-labelledby="mcp-tokens-title"
    >
      <div className="setting-icon">
        <KeyRound size={22} aria-hidden="true" />
      </div>
      <p className="eyebrow">CLIENT INTEGRATIONS</p>
      <h2 id="mcp-tokens-title">MCP client tokens</h2>
      <p>
        Connect an MCP client to <code>/api/mcp</code> on your BudgetAssistant
        server. Send the token in the{" "}
        <code>Authorization: Bearer &lt;token&gt;</code> header, never in the
        URL.
      </p>
      <p>
        Each token has a fixed scope: the household budget or your personal
        budget. Read &amp; write access can edit financial records in that
        scope. No token can initiate bank transfers.
      </p>

      <form className="mcp-token-form" onSubmit={createToken}>
        <Field label="Token label">
          <input
            ref={labelInput}
            type="text"
            name="label"
            placeholder="e.g. Desktop MCP client"
            value={label}
            maxLength={100}
            required
            disabled={Boolean(pending || revealed)}
            onChange={(event) => setLabel(event.target.value)}
          />
        </Field>
        <div className="form-grid">
          <Field label="Budget scope">
            <select
              name="scope"
              defaultValue="household"
              disabled={Boolean(pending || revealed)}
            >
              <option value="household">Household</option>
              <option value="personal">Personal</option>
            </select>
          </Field>
          <Field label="Access">
            <select
              name="access"
              defaultValue="read"
              disabled={Boolean(pending || revealed)}
            >
              <option value="read">Read only</option>
              <option value="write">Read &amp; write</option>
            </select>
          </Field>
        </div>
        <div>
          <Button
            type="submit"
            icon={Plus}
            busy={pending?.type === "create"}
            disabled={
              Boolean(pending || revealed) || tokens === null || !label.trim()
            }
          >
            Create MCP token
          </Button>
        </div>
      </form>

      {revealed && (
        <div className="token-box mcp-token-reveal">
          <p id="mcp-token-help">
            Copy and save this token now. It won’t be shown again after you
            dismiss it or leave Settings. Expires{" "}
            <TokenTime value={revealed.expires_at} />.
          </p>
          <Field label="New MCP token">
            <textarea
              ref={tokenInput}
              readOnly
              value={revealed.token}
              rows={2}
              spellCheck={false}
              autoComplete="off"
              aria-describedby="mcp-token-help"
            />
          </Field>
          <div className="header-actions">
            <Button
              type="button"
              variant="secondary"
              icon={Copy}
              onClick={copyToken}
            >
              Copy token
            </Button>
            <Button
              type="button"
              variant="secondary"
              onClick={() => {
                restoreLabelFocus.current = true;
                setRevealed(null);
                setStatus("");
              }}
            >
              Done
            </Button>
          </div>
        </div>
      )}
      {status && (
        <p className="small" role="status">
          {status}
        </p>
      )}
      {error && (
        <p className="inline-error" role="alert">
          {error}
        </p>
      )}

      <div className="mcp-token-list">
        <h3>Your tokens</h3>
        {listError ? (
          <>
            <p className="inline-error" role="alert">
              Couldn't load your MCP tokens.
            </p>
            <Button type="button" variant="secondary" onClick={refreshTokens}>
              Retry
            </Button>
          </>
        ) : tokens === null ? (
          <p className="muted small" role="status">
            Loading tokens…
          </p>
        ) : tokens.length === 0 ? (
          <p className="muted small">No MCP tokens yet.</p>
        ) : (
          <ul className="member-list">
            {tokens.map((record) => (
              <li className="member-row" key={record.id}>
                <div>
                  <strong>{record.label}</strong>
                  <small>
                    {record.scope === "personal" ? "Personal" : "Household"}
                    {" · "}
                    {record.access === "write" ? "Read & write" : "Read only"}
                  </small>
                  <small>
                    Created <TokenTime value={record.created_at} />
                  </small>
                  <small>
                    {Date.parse(record.expires_at) <= Date.now()
                      ? "Expired"
                      : "Expires"}{" "}
                    <TokenTime value={record.expires_at} />
                  </small>
                </div>
                <Button
                  type="button"
                  variant="secondary"
                  aria-label={`Revoke ${record.label}`}
                  busy={pending?.type === "revoke" && pending.id === record.id}
                  disabled={Boolean(pending)}
                  onClick={() => revokeToken(record)}
                >
                  Revoke
                </Button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
