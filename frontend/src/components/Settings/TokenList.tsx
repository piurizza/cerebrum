import {
  type FormEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useState,
} from "react";
import {
  createAccountToken,
  errorMessage,
  listAccountTokens,
  revokeAccountToken,
} from "../../api/client";
import { formatTimestamp } from "../../lib/formatDate";
import type { AccountSummary, ApiTokenMeta } from "../../types/auth";
import { ConfirmDialog } from "../ConfirmDialog/ConfirmDialog";
import { type AdminLoad, adminLoadFailure } from "./adminLoad";
import { OneTimeSecret } from "./OneTimeSecret";
import { limitsOf, NO_LIMITS, TokenLimitFields } from "./TokenLimitFields";

/** A list of API tokens, each with its flags, dates and a Revoke button
 * that asks first. `owner` names the account in each button's accessible
 * name when the list sits beside other accounts' lists (the admin view);
 * the signed-in account's own list leaves it out. `onRevoke` throws to
 * keep the dialog open with the error. */
export function TokenList({
  tokens,
  owner,
  onRevoke,
}: {
  tokens: ApiTokenMeta[];
  owner?: string;
  onRevoke: (token: ApiTokenMeta) => Promise<void>;
}) {
  const [revokeTarget, setRevokeTarget] = useState<ApiTokenMeta | null>(null);
  const [revoking, setRevoking] = useState(false);
  const [revokeError, setRevokeError] = useState<string | null>(null);

  async function handleRevoke() {
    if (!revokeTarget) return;
    setRevoking(true);
    setRevokeError(null);
    try {
      await onRevoke(revokeTarget);
      setRevokeTarget(null);
    } catch (err) {
      setRevokeError(errorMessage(err));
    } finally {
      setRevoking(false);
    }
  }

  return (
    <>
      <ul className="settings-list">
        {tokens.map((token) => (
          <li key={token.id} className="settings-list-item">
            <div className="settings-list-item-main">
              <span className="settings-list-item-name">{token.name}</span>
              {token.read_only && <span className="tag-pill">Read-only</span>}
              {token.revoked && <span className="tag-pill">Revoked</span>}
              {token.expired && !token.revoked && (
                <span className="tag-pill">Expired</span>
              )}
            </div>
            <div className="settings-list-item-meta">
              <span>Created {formatTimestamp(token.created_at)}</span>
              <span className="note-meta-sep">·</span>
              <span>
                Last used{" "}
                {token.last_used_at ? formatTimestamp(token.last_used_at) : "never"}
              </span>
              {token.expires_at !== null && (
                <>
                  <span className="note-meta-sep">·</span>
                  <span>
                    {token.expired ? "Ended" : "Ends"}{" "}
                    {formatTimestamp(token.expires_at)}
                  </span>
                </>
              )}
              {token.vaults !== null && (
                <>
                  <span className="note-meta-sep">·</span>
                  <span>
                    {token.vaults.length === 0
                      ? "Its vaults are gone"
                      : `Only for ${token.vaults.join(", ")}`}
                  </span>
                </>
              )}
              {token.created_by !== null && (
                <>
                  <span className="note-meta-sep">·</span>
                  <span>Made by an admin</span>
                </>
              )}
            </div>
            {!token.revoked && (
              <button
                type="button"
                className="btn btn-sm btn-danger-outline"
                aria-label={
                  owner === undefined ? undefined : `Revoke ${token.name} of ${owner}`
                }
                onClick={() => {
                  setRevokeError(null);
                  setRevokeTarget(token);
                }}
              >
                Revoke
              </button>
            )}
          </li>
        ))}
      </ul>

      {revokeTarget && (
        <ConfirmDialog
          title="Revoke API token"
          message={`Revoke "${revokeTarget.name}"? Any request using it will immediately stop working. This can't be undone.`}
          confirmLabel="Revoke"
          error={revokeError}
          busy={revoking}
          onConfirm={handleRevoke}
          onCancel={() => setRevokeTarget(null)}
        />
      )}
    </>
  );
}

/** An account's tokens as an admin sees them (KTD7): any account's can be
 * revoked, and only an account that cannot sign in (an agent) gets a form
 * for a new one, since an admin must never hold a credential that acts as
 * a person. `canCreate` says which this is. */
export function AccountTokens({
  account,
  canCreate,
}: {
  account: AccountSummary;
  canCreate: boolean;
}) {
  const [tokens, setTokens] = useState<AdminLoad<ApiTokenMeta[]>>({
    status: "loading",
  });
  const [name, setName] = useState("");
  const [readOnly, setReadOnly] = useState(false);
  const [limits, setLimits] = useState(NO_LIMITS);
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const [newToken, setNewToken] = useState<string | null>(null);

  const refresh = useCallback(() => {
    listAccountTokens(account.id)
      .then((value) => setTokens({ status: "ready", value }))
      .catch((err: unknown) => setTokens(adminLoadFailure(err)));
  }, [account.id]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  async function handleCreate(event: FormEvent) {
    event.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) return;
    setCreating(true);
    setCreateError(null);
    try {
      const result = await createAccountToken(
        account.id,
        trimmed,
        readOnly,
        limitsOf(limits),
      );
      setNewToken(result.token);
      setName("");
      setReadOnly(false);
      setLimits(NO_LIMITS);
      refresh();
    } catch (err) {
      setCreateError(errorMessage(err));
    } finally {
      setCreating(false);
    }
  }

  async function handleRevoke(token: ApiTokenMeta) {
    await revokeAccountToken(account.id, token.id);
    refresh();
  }

  let list: ReactNode;
  if (tokens.status === "loading") {
    list = <p className="loading-indicator">Loading...</p>;
  } else if (tokens.status === "ready") {
    list =
      tokens.value.length === 0 ? (
        <p className="empty-hint">No API tokens yet.</p>
      ) : (
        <TokenList
          tokens={tokens.value}
          owner={account.username}
          onRevoke={handleRevoke}
        />
      );
  } else {
    list = (
      <div className="settings-load-error">
        <p className="error-text" role="alert">
          {tokens.status === "error"
            ? tokens.message
            : `Could not load the tokens of ${account.username}.`}
        </p>
        <button type="button" className="btn btn-sm" onClick={refresh}>
          Retry
        </button>
      </div>
    );
  }

  return (
    <div className="settings-subsection">
      {newToken && (
        <OneTimeSecret
          label={`New API token for ${account.username}`}
          value={newToken}
        />
      )}
      {canCreate && (
        <form onSubmit={handleCreate} className="settings-inline-form">
          <label className="rename-field">
            Token name
            <input
              type="text"
              aria-label={`Token name for ${account.username}`}
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
          </label>
          <label className="settings-checkbox">
            <input
              type="checkbox"
              aria-label={`Read-only token for ${account.username}`}
              checked={readOnly}
              onChange={(event) => setReadOnly(event.target.checked)}
            />
            Read-only
          </label>
          <TokenLimitFields
            value={limits}
            onChange={setLimits}
            owner={account.username}
          />
          <button
            type="submit"
            className="btn btn-sm"
            aria-label={`Generate token for ${account.username}`}
            disabled={creating || !name.trim()}
          >
            {creating ? "Generating..." : "Generate token"}
          </button>
        </form>
      )}
      {createError && (
        <p className="error-text" role="alert">
          {createError}
        </p>
      )}
      {list}
    </div>
  );
}
