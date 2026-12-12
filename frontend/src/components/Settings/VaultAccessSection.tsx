import {
  type FormEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useId,
  useState,
} from "react";
import {
  deleteVaultRule,
  errorMessage,
  getInstanceSettings,
  listVaultRules,
  listVaults,
  setVaultRule,
} from "../../api/client";
import type { AccessRole, AccountSummary, VaultRule } from "../../types/auth";
import { type AdminLoad, adminLoadFailure } from "./adminLoad";

const ROLE_LABELS: Record<AccessRole, string> = {
  read: "Read",
  propose: "Propose",
  write: "Write",
  maintainer: "Maintainer",
  owner: "Owner",
  none: "No access",
};

/** The id of a vault's block here, which the vaults section links to. */
export function vaultAccessAnchor(name: string): string {
  return `vault-access-${name}`;
}

const ROLES: AccessRole[] = ["read", "write", "none"];

interface VaultBlock {
  name: string;
  isMain: boolean;
  /** False for a vault only a rule still names: removed from the server,
   * its rules grant nothing until it is back, and only removing works. */
  served: boolean;
}

interface AccessData {
  vaults: VaultBlock[];
  rules: VaultRule[];
  mainVaultAccess: AccessRole;
}

/** Every vault the server serves, main first as `GET /api/vaults` lists
 * them for an admin, then any vault only a rule still names. */
function vaultBlocks(
  listed: { name: string; is_default: boolean }[],
  rules: VaultRule[],
): VaultBlock[] {
  const blocks: VaultBlock[] = listed.map((v) => ({
    name: v.name,
    isMain: v.is_default,
    served: true,
  }));
  const served = new Set(blocks.map((b) => b.name));
  const unserved = [...new Set(rules.map((r) => r.vault))]
    .filter((name) => !served.has(name))
    .sort();
  for (const name of unserved) blocks.push({ name, isMain: false, served: false });
  return blocks;
}

function sameRule(
  a: { user_id: number; vault: string },
  userId: number,
  vault: string,
) {
  return a.user_id === userId && a.vault === vault;
}

/** Who may use which vault (R1, R2, KTD1, KTD2), one block per vault.
 * Shown only to an admin: the parent renders it once the account list
 * loaded, and it hides itself on a 403 from the rules, like
 * `AdminSection`. A change saves as soon as it is made; on a failure the
 * row goes back to what the server still has, with the error beside it. */
export function VaultAccessSection({ accounts }: { accounts: AccountSummary[] }) {
  const headingId = useId();
  const [data, setData] = useState<AdminLoad<AccessData>>({ status: "loading" });

  // A reload keeps the rules on screen until the new ones land; a failed
  // one keeps them too, as the rows already say what the server has.
  const load = useCallback(() => {
    setData((current) =>
      current.status === "ready" ? current : { status: "loading" },
    );
    Promise.all([listVaultRules(), listVaults(), getInstanceSettings()])
      .then(([rules, vaults, settings]) =>
        setData({
          status: "ready",
          value: {
            rules,
            vaults: vaultBlocks(vaults, rules),
            mainVaultAccess: settings.main_vault_access,
          },
        }),
      )
      .catch((err: unknown) =>
        setData((current) =>
          current.status === "ready" ? current : adminLoadFailure(err),
        ),
      );
  }, []);

  // Loaded again when the account list changes: a new agent comes with a
  // rule on its vault.
  // biome-ignore lint/correctness/useExhaustiveDependencies: `accounts` only triggers a reload
  useEffect(() => {
    load();
  }, [load, accounts]);

  // Functional updates throughout: several rows can save at once.
  function putRule(rule: VaultRule) {
    setData((current) => {
      if (current.status !== "ready") return current;
      const rules = current.value.rules.filter(
        (r) => !sameRule(r, rule.user_id, rule.vault),
      );
      return { ...current, value: { ...current.value, rules: [...rules, rule] } };
    });
  }

  function dropRule(userId: number, vault: string) {
    setData((current) => {
      if (current.status !== "ready") return current;
      const rules = current.value.rules.filter((r) => !sameRule(r, userId, vault));
      return { ...current, value: { ...current.value, rules } };
    });
  }

  async function changeRole(rule: VaultRule, role: AccessRole) {
    putRule({ ...rule, role });
    try {
      await setVaultRule(rule.user_id, rule.vault, role);
    } catch (err) {
      putRule(rule);
      throw err;
    }
  }

  async function removeRule(rule: VaultRule) {
    await deleteVaultRule(rule.user_id, rule.vault);
    dropRule(rule.user_id, rule.vault);
  }

  async function addRule(rule: VaultRule) {
    await setVaultRule(rule.user_id, rule.vault, rule.role);
    putRule(rule);
  }

  if (data.status === "hidden") return null;

  let body: ReactNode;
  if (data.status === "loading") {
    body = <p className="loading-indicator">Loading...</p>;
  } else if (data.status === "error") {
    body = (
      <div className="settings-load-error">
        <p className="error-text" role="alert">
          Could not load vault access: {data.message}
        </p>
        <button type="button" className="btn btn-sm" onClick={load}>
          Retry
        </button>
      </div>
    );
  } else {
    const { vaults, rules, mainVaultAccess } = data.value;
    body = vaults.map((vault) => (
      <VaultRules
        key={vault.name}
        vault={vault}
        accounts={accounts}
        // Rules on admin accounts are ignored (KTD2): admins are one line.
        rules={rules.filter(
          (r) =>
            r.vault === vault.name &&
            !accounts.some((a) => a.id === r.user_id && a.is_admin),
        )}
        mainVaultAccess={mainVaultAccess}
        onChange={changeRole}
        onRemove={removeRule}
        onAdd={addRule}
      />
    ));
  }

  return (
    <section className="settings-section" aria-labelledby={headingId}>
      <h2 id={headingId}>Vault access (admin)</h2>
      <p className="empty-hint">
        Admins can use every vault. Anyone else gets what a rule here gives them, and
        without a rule, the default the first line of each vault shows.
      </p>
      {body}
    </section>
  );
}

function defaultAccess(vault: VaultBlock, mainVaultAccess: AccessRole): string {
  if (!vault.isMain || mainVaultAccess === "none") return "No access";
  return ROLE_LABELS[mainVaultAccess];
}

function VaultRules({
  vault,
  accounts,
  rules,
  mainVaultAccess,
  onChange,
  onRemove,
  onAdd,
}: {
  vault: VaultBlock;
  accounts: AccountSummary[];
  rules: VaultRule[];
  mainVaultAccess: AccessRole;
  onChange: (rule: VaultRule, role: AccessRole) => Promise<void>;
  onRemove: (rule: VaultRule) => Promise<void>;
  onAdd: (rule: VaultRule) => Promise<void>;
}) {
  const headingId = useId();
  const admins = accounts.filter((a) => a.is_admin);
  const byId = new Map(accounts.map((a) => [a.id, a]));
  const sorted = [...rules].sort((a, b) =>
    nameOf(byId, a.user_id).localeCompare(nameOf(byId, b.user_id)),
  );
  // An account with a rule here already has its row; an admin needs none,
  // and a deactivated account can't use one.
  const candidates = accounts.filter(
    (a) => !a.is_admin && a.is_active && !rules.some((r) => r.user_id === a.id),
  );

  return (
    <section
      id={vaultAccessAnchor(vault.name)}
      className="settings-subsection"
      aria-labelledby={headingId}
    >
      <h3 id={headingId} className="settings-subsection-title">
        {vault.name}
        {vault.isMain && <span className="tag-pill">Main vault</span>}
      </h3>
      {!vault.served && (
        <p className="empty-hint">
          This vault isn't served right now: its rules give nothing until it is back.
        </p>
      )}
      <ul className="settings-list">
        <li className="settings-list-item">
          <div className="settings-list-item-main">
            <span className="settings-list-item-name">Everyone else</span>
          </div>
          <span className="settings-row-value">
            {defaultAccess(vault, mainVaultAccess)}
          </span>
          {vault.isMain && (
            <div className="settings-list-item-meta">
              Set by <code>CEREBRUM_MAIN_VAULT_ACCESS</code>
            </div>
          )}
        </li>
        {admins.length > 0 && (
          <li className="settings-list-item">
            <div className="settings-list-item-main">
              <span className="settings-list-item-name">Admins</span>
            </div>
            <span className="settings-row-value">Write everywhere</span>
            <div className="settings-list-item-meta">
              {admins.map((a) => a.username).join(", ")}
            </div>
          </li>
        )}
        {sorted.map((rule) => (
          <RuleRow
            key={rule.user_id}
            rule={rule}
            account={byId.get(rule.user_id)}
            served={vault.served}
            onChange={onChange}
            onRemove={onRemove}
          />
        ))}
      </ul>
      {rules.length === 0 && (
        <p className="empty-hint">No rules: admins and the main-vault default apply.</p>
      )}
      {vault.served && candidates.length > 0 && (
        <AddAccessForm vault={vault.name} candidates={candidates} onAdd={onAdd} />
      )}
    </section>
  );
}

/** The roles a rule's selector offers: the ones an admin can give, plus the
 * rule's own when it is another (a level set elsewhere), so the selector
 * shows it instead of a blank. */
function rolesFor(current: AccessRole): AccessRole[] {
  return ROLES.includes(current) ? ROLES : [...ROLES, current];
}

function nameOf(byId: Map<number, AccountSummary>, userId: number): string {
  return byId.get(userId)?.username ?? `account ${userId}`;
}

function RuleRow({
  rule,
  account,
  served,
  onChange,
  onRemove,
}: {
  rule: VaultRule;
  account: AccountSummary | undefined;
  served: boolean;
  onChange: (rule: VaultRule, role: AccessRole) => Promise<void>;
  onRemove: (rule: VaultRule) => Promise<void>;
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const username = account?.username ?? `account ${rule.user_id}`;

  async function run(action: () => Promise<void>) {
    setSaving(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <li className="settings-list-item">
      <div className="settings-list-item-main">
        <span className="settings-list-item-name">{username}</span>
        {account && !account.can_sign_in && <span className="tag-pill">Agent</span>}
        {account && !account.is_active && <span className="tag-pill">Deactivated</span>}
      </div>
      {served ? (
        <label className="settings-row-field">
          Role
          <select
            aria-label={`Role for ${username} on ${rule.vault}`}
            value={rule.role}
            disabled={saving}
            onChange={(event) => {
              const role = event.target.value as AccessRole;
              void run(() => onChange(rule, role));
            }}
          >
            {rolesFor(rule.role).map((role) => (
              <option key={role} value={role}>
                {ROLE_LABELS[role]}
              </option>
            ))}
          </select>
        </label>
      ) : (
        <span className="settings-row-value">{ROLE_LABELS[rule.role]}</span>
      )}
      <button
        type="button"
        className="btn btn-sm btn-danger-outline"
        aria-label={`Remove ${username}'s rule on ${rule.vault}`}
        disabled={saving}
        onClick={() => void run(() => onRemove(rule))}
      >
        Remove
      </button>
      {error && (
        <p className="error-text settings-row-error" role="alert">
          {error}
        </p>
      )}
    </li>
  );
}

function AddAccessForm({
  vault,
  candidates,
  onAdd,
}: {
  vault: string;
  candidates: AccountSummary[];
  onAdd: (rule: VaultRule) => Promise<void>;
}) {
  const [userId, setUserId] = useState("");
  const [role, setRole] = useState<AccessRole>("read");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (!userId) return;
    setSaving(true);
    setError(null);
    try {
      await onAdd({ user_id: Number(userId), vault, role });
      setUserId("");
      setRole("read");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} className="settings-inline-form">
      <label className="rename-field">
        Account
        <select
          aria-label={`Account to add to ${vault}`}
          value={userId}
          disabled={saving}
          onChange={(event) => setUserId(event.target.value)}
        >
          <option value="">Choose an account</option>
          {candidates.map((a) => (
            <option key={a.id} value={String(a.id)}>
              {a.username}
            </option>
          ))}
        </select>
      </label>
      <label className="rename-field">
        Role
        <select
          aria-label={`Role to give on ${vault}`}
          value={role}
          disabled={saving}
          onChange={(event) => setRole(event.target.value as AccessRole)}
        >
          {ROLES.map((r) => (
            <option key={r} value={r}>
              {ROLE_LABELS[r]}
            </option>
          ))}
        </select>
      </label>
      <button
        type="submit"
        className="btn btn-sm"
        aria-label={`Add access to ${vault}`}
        disabled={saving || !userId}
      >
        {saving ? "Adding..." : "Add access"}
      </button>
      {error && (
        <p className="error-text settings-row-error" role="alert">
          {error}
        </p>
      )}
    </form>
  );
}
