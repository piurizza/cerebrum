import {
  type FormEvent,
  type ReactNode,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import { createAgent, errorMessage, listVaults } from "../../api/client";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import type { AccountSummary } from "../../types/auth";
import type { VaultInfo } from "../../types/vault";
import type { AdminLoad } from "./adminLoad";
import { OneTimeSecret } from "./OneTimeSecret";
import { limitsOf, NO_LIMITS, TokenLimitFields } from "./TokenLimitFields";
import { AccountTokens } from "./TokenList";

/** Agent accounts (KTD6): accounts for a program, such as an AI assistant,
 * that sign in with API tokens only. Each one lists its tokens with a form
 * for another. Driven by the account list the page loaded: hidden while it
 * loads and for a member (`hidden`), an inline error with a retry when the
 * server refused it otherwise. */
export function AgentsSection({
  accounts,
  onRetry,
  onChanged,
}: {
  accounts: AdminLoad<AccountSummary[]>;
  onRetry: () => void;
  onChanged: () => void;
}) {
  const headingId = useId();
  const [creating, setCreating] = useState(false);

  if (accounts.status === "hidden" || accounts.status === "loading") return null;

  let body: ReactNode;
  if (accounts.status === "error") {
    body = (
      <div className="settings-load-error">
        <p className="error-text" role="alert">
          Could not load the accounts: {accounts.message}
        </p>
        <button type="button" className="btn btn-sm" onClick={onRetry}>
          Retry
        </button>
      </div>
    );
  } else {
    const agents = accounts.value.filter((a) => !a.can_sign_in);
    body =
      agents.length === 0 ? (
        <p className="empty-hint">No agent accounts yet.</p>
      ) : (
        agents.map((agent) => <AgentTokens key={agent.id} agent={agent} />)
      );
  }

  return (
    <section className="settings-section" aria-labelledby={headingId}>
      <h2 id={headingId}>Agents (admin)</h2>
      <p className="empty-hint">
        An agent is an account for a program, such as an AI assistant. It has no
        password and uses its API tokens only.
      </p>
      {accounts.status === "ready" && (
        <div>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => setCreating(true)}
          >
            New agent
          </button>
        </div>
      )}
      {body}
      {creating && (
        <NewAgentDialog onCreated={onChanged} onClose={() => setCreating(false)} />
      )}
    </section>
  );
}

function AgentTokens({ agent }: { agent: AccountSummary }) {
  const headingId = useId();
  return (
    <section className="settings-subsection" aria-labelledby={headingId}>
      <h3 id={headingId} className="settings-subsection-title">
        {agent.username}
        {!agent.is_active && <span className="tag-pill">Deactivated</span>}
      </h3>
      <AccountTokens account={agent} canCreate={agent.is_active} />
    </section>
  );
}

type Role = "read" | "write";

/** Creates an agent for one vault, with its first token, then shows that
 * token once. Closing the dialog forgets the token for good. */
function NewAgentDialog({
  onCreated,
  onClose,
}: {
  onCreated: () => void;
  onClose: () => void;
}) {
  const modalRef = useRef<HTMLDivElement>(null);
  const isTopmost = useFocusTrap(modalRef, true);
  const [vaults, setVaults] = useState<VaultInfo[] | null>(null);
  const [username, setUsername] = useState("");
  const [tokenName, setTokenName] = useState("");
  const [vault, setVault] = useState("");
  const [role, setRole] = useState<Role>("write");
  const [readOnly, setReadOnly] = useState(false);
  const [limits, setLimits] = useState(NO_LIMITS);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [created, setCreated] = useState<{ username: string; token: string } | null>(
    null,
  );

  useEffect(() => {
    let cancelled = false;
    listVaults(true)
      .then((result) => {
        if (!cancelled) setVaults(result);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(errorMessage(err));
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && isTopmost && !saving) onClose();
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onClose, isTopmost, saving]);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    const name = username.trim();
    const token = tokenName.trim();
    if (!name || !token || !vault) return;
    setSaving(true);
    setError(null);
    try {
      const result = await createAgent({
        username: name,
        token_name: token,
        read_only: readOnly,
        expires_in_days: limitsOf(limits).expires_in_days,
        vault,
        role,
      });
      setCreated({ username: result.account.username, token: result.token });
      onCreated();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="modal-overlay">
      <button
        type="button"
        className="modal-backdrop"
        aria-label="Close dialog"
        onClick={() => {
          if (!saving) onClose();
        }}
      />
      <div
        ref={modalRef}
        className="modal"
        role="dialog"
        aria-modal="true"
        aria-label="New agent"
      >
        <h2 className="modal-title">New agent</h2>
        {created ? (
          <>
            <OneTimeSecret
              label={`API token for ${created.username}`}
              value={created.token}
            />
            <div className="modal-actions">
              <button type="button" className="btn btn-primary" onClick={onClose}>
                Done
              </button>
            </div>
          </>
        ) : (
          <form onSubmit={handleSubmit} className="settings-stacked-form">
            <label className="rename-field">
              Username
              <input
                className="text-field"
                type="text"
                placeholder="e.g. agent-sales"
                value={username}
                onChange={(event) => setUsername(event.target.value)}
              />
            </label>
            <label className="rename-field">
              Token name
              <input
                className="text-field"
                type="text"
                placeholder="e.g. assistant"
                value={tokenName}
                onChange={(event) => setTokenName(event.target.value)}
              />
            </label>
            <label className="rename-field">
              Vault
              <select
                className="text-field"
                required
                value={vault}
                disabled={vaults === null}
                onChange={(event) => setVault(event.target.value)}
              >
                <option value="">
                  {vaults === null ? "Loading..." : "Choose a vault"}
                </option>
                {(vaults ?? []).map((v) => (
                  <option key={v.name} value={v.name}>
                    {v.name}
                  </option>
                ))}
              </select>
            </label>
            <label className="rename-field">
              Role in that vault
              <select
                className="text-field"
                value={role}
                onChange={(event) => setRole(event.target.value as Role)}
              >
                <option value="write">Write</option>
                <option value="read">Read</option>
              </select>
            </label>
            <label className="settings-checkbox">
              <input
                type="checkbox"
                checked={readOnly}
                onChange={(event) => setReadOnly(event.target.checked)}
              />
              Read-only token
            </label>
            <TokenLimitFields value={limits} onChange={setLimits} />
            <p className="empty-hint">
              Give the agent other vaults under Vault access. A read-only token can only
              read notes, whatever its vaults allow.
            </p>
            <div className="modal-actions">
              <button
                type="submit"
                className="btn btn-primary"
                disabled={saving || !username.trim() || !tokenName.trim() || !vault}
              >
                {saving ? "Creating..." : "Create agent"}
              </button>
              <button type="button" className="btn" onClick={onClose} disabled={saving}>
                Cancel
              </button>
            </div>
          </form>
        )}
        {error && (
          <p className="error-text rename-error" role="alert">
            {error}
          </p>
        )}
      </div>
    </div>
  );
}
