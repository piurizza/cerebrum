import { useState } from "react";
import {
  createInvite,
  createPasswordReset,
  deactivateAccount,
  eraseAccount,
  errorMessage,
  reactivateAccount,
} from "../../api/client";
import { useAuth } from "../../context/AuthContext";
import { formatTimestamp } from "../../lib/formatDate";
import type { AccountSummary } from "../../types/auth";
import { ConfirmDialog } from "../ConfirmDialog/ConfirmDialog";
import { OneTimeSecret } from "./OneTimeSecret";
import { AccountTokens } from "./TokenList";

type Step = "deactivate" | "erase" | "reset";

const STEPS: Record<
  Step,
  { title: string; confirm: string; message: (name: string) => string }
> = {
  deactivate: {
    title: "Deactivate account",
    confirm: "Deactivate",
    message: (name) =>
      `Deactivate "${name}"? Their sessions and API tokens stop working at once. You can reactivate the account later, and they need new tokens then.`,
  },
  erase: {
    title: "Erase account",
    confirm: "Erase for good",
    message: (name) =>
      `Erase who "${name}" was? Their name, password, sign-in link, groups and access rules go for good, and what they did stays under a number. Notes, their history and backups can still name them. This can't be undone.`,
  },
  reset: {
    title: "Reset password",
    confirm: "Make a link",
    message: (name) =>
      `Make a link that lets "${name}" set a new password? It works once, for 24 hours. Whoever has it can sign in as them, so give it to them only.`,
  },
};

/** Every account, for an admin: invites, tokens, reset links, and an account's
 * end. */
export function AccountsSection({
  accounts,
  onChanged,
}: {
  accounts: AccountSummary[];
  onChanged: () => void;
}) {
  const { username: currentUsername } = useAuth();
  const [inviteToken, setInviteToken] = useState<string | null>(null);
  const [reset, setReset] = useState<{ label: string; link: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [asked, setAsked] = useState<{ step: Step; account: AccountSummary } | null>(
    null,
  );
  // Accounts whose tokens are shown, by id: loaded only when asked for.
  const [shownTokens, setShownTokens] = useState<Set<number>>(new Set());

  async function run(change: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await change();
      setAsked(null);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  function confirm() {
    if (!asked) return;
    const { step, account } = asked;
    void run(async () => {
      if (step === "reset") {
        const { token, expires_at } = await createPasswordReset(account.id);
        setReset({
          label: `Link for ${account.username} to set a new password, until ${formatTimestamp(expires_at)}`,
          // After the `#`, so that no server log holds it.
          link: `${window.location.origin}/reset-password#${token}`,
        });
        return;
      }
      await (step === "erase" ? eraseAccount : deactivateAccount)(account.id);
      onChanged();
    });
  }

  function toggleTokens(id: number) {
    setShownTokens((current) => {
      const next = new Set(current);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  }

  function ask(step: Step, account: AccountSummary) {
    setError(null);
    setAsked({ step, account });
  }

  return (
    <section className="settings-section">
      <h2>Accounts (admin)</h2>

      {inviteToken && <OneTimeSecret label="New invite token" value={inviteToken} />}
      {reset && <OneTimeSecret label={reset.label} value={reset.link} />}

      <button
        type="button"
        className="btn btn-primary"
        onClick={() =>
          void run(async () => setInviteToken((await createInvite()).token))
        }
        disabled={busy}
      >
        Generate invite
      </button>
      {error && !asked && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}

      <ul className="settings-list">
        {accounts.map((account) => {
          // Not known after a reload (see `AuthContext`), and then the server's
          // refusal is what stops an admin from doing this to themself.
          const isSelf =
            currentUsername !== null && account.username === currentUsername;
          // An agent's tokens live in the Agents section, with its form.
          const isPerson = account.can_sign_in;
          const tokensShown = shownTokens.has(account.id);
          const name = account.username;
          return (
            <li key={account.id} className="settings-list-item">
              <div className="settings-list-item-main">
                <span className="settings-list-item-name">{name}</span>
                {account.is_admin && <span className="tag-pill">Admin</span>}
                {!isPerson && <span className="tag-pill">Agent</span>}
                <span className="tag-pill">
                  {account.is_erased
                    ? "Erased"
                    : account.is_active
                      ? "Active"
                      : "Inactive"}
                </span>
              </div>
              {!account.is_erased && (
                <div className="settings-row-actions">
                  {isPerson && (
                    <button
                      type="button"
                      className="btn btn-sm"
                      aria-expanded={tokensShown}
                      aria-label={`Tokens of ${name}`}
                      onClick={() => toggleTokens(account.id)}
                    >
                      Tokens
                    </button>
                  )}
                  {account.is_active && !isSelf && account.has_password && (
                    <button
                      type="button"
                      className="btn btn-sm"
                      aria-label={`Reset the password of ${name}`}
                      onClick={() => ask("reset", account)}
                    >
                      Reset password
                    </button>
                  )}
                  {account.is_active && !isSelf && (
                    <button
                      type="button"
                      className="btn btn-sm btn-danger-outline"
                      aria-label={`Deactivate ${name}`}
                      onClick={() => ask("deactivate", account)}
                    >
                      Deactivate
                    </button>
                  )}
                  {!account.is_active && (
                    <>
                      <button
                        type="button"
                        className="btn btn-sm"
                        aria-label={`Reactivate ${name}`}
                        disabled={busy}
                        onClick={() =>
                          void run(async () => {
                            await reactivateAccount(account.id);
                            onChanged();
                          })
                        }
                      >
                        Reactivate
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm btn-danger-outline"
                        aria-label={`Erase ${name}`}
                        onClick={() => ask("erase", account)}
                      >
                        Erase
                      </button>
                    </>
                  )}
                </div>
              )}
              {isPerson && tokensShown && !account.is_erased && (
                <div className="settings-list-item-detail">
                  <AccountTokens account={account} canCreate={false} />
                </div>
              )}
            </li>
          );
        })}
      </ul>

      {asked && (
        <ConfirmDialog
          title={STEPS[asked.step].title}
          message={STEPS[asked.step].message(asked.account.username)}
          confirmLabel={STEPS[asked.step].confirm}
          error={error}
          busy={busy}
          onConfirm={confirm}
          onCancel={() => {
            setError(null);
            setAsked(null);
          }}
        />
      )}
    </section>
  );
}
