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
  getVaultPolicy,
  listVaultRules,
  listVaults,
  setReadLog,
  setVaultDefaultAccess,
  setVaultRule,
} from "../../api/client";
import { useVaults } from "../../context/VaultContext";
import type {
  AccessRole,
  AccountSummary,
  DefaultAccess,
  VaultPolicy,
  VaultRule,
} from "../../types/auth";
import type { VaultInfo } from "../../types/vault";
import { type AdminLoad, adminLoadFailure, orNullWhenMissing } from "./adminLoad";
import { EmergencyAccess } from "./EmergencyAccess";
import { SettingRowShell } from "./SettingRow";
import { VaultGroups } from "./VaultGroups";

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

// What a person can be given, lowest first, and what an agent can: never
// above write (R28). `none` keeps the account out whatever the default is.
const PERSON_ROLES: AccessRole[] = [
  "read",
  "propose",
  "write",
  "maintainer",
  "owner",
  "none",
];
const AGENT_ROLES: AccessRole[] = ["read", "propose", "write", "none"];

// What a vault can give accounts without a rule: never above write (R5).
const DEFAULT_CHOICES: DefaultAccess[] = ["none", "read", "propose", "write"];

function rolesOf(account: AccountSummary | undefined): AccessRole[] {
  return account && !account.can_sign_in ? AGENT_ROLES : PERSON_ROLES;
}

export interface VaultBlock {
  name: string;
  isMain: boolean;
  /** False for a vault only a rule still names: removed from the server,
   * its rules grant nothing until it is back, and only removing works. */
  served: boolean;
  /** An admin manages it but may not read it. */
  hidden?: boolean;
  /** Whether reads are logged; only an admin is given the switch for it. */
  logsReads?: boolean;
}

interface AccessData {
  vaults: VaultBlock[];
  rules: VaultRule[];
  /** Each served vault's own settings, by vault name; a vault that failed
   * to start has none, and its default is shown, not changed. */
  policies: Record<string, VaultPolicy>;
  /** What clearing the main vault's saved default falls back to: the
   * variable's value, else the built-in default. Not the saved default. */
  mainVaultAccess: AccessRole;
  /** Whether admins need no rule. */
  adminsUseEveryVault: boolean;
}

/** Each served vault's own settings, by vault name. A vault that failed to
 * start is listed for an admin yet answers 404 here: it is left out, so
 * the others still load. */
async function loadPolicies(
  vaults: VaultBlock[],
): Promise<Record<string, VaultPolicy>> {
  const served = vaults.filter((v) => v.served);
  const policies = await Promise.all(
    served.map((v) => orNullWhenMissing(getVaultPolicy(v.name))),
  );
  const found: Record<string, VaultPolicy> = {};
  served.forEach((v, i) => {
    const policy = policies[i];
    if (policy !== null) found[v.name] = policy;
  });
  return found;
}

/** Every vault the server serves, main first as `GET /api/vaults` lists
 * them for an admin, then any vault only a rule still names. */
function vaultBlocks(listed: VaultInfo[], rules: VaultRule[]): VaultBlock[] {
  const blocks: VaultBlock[] = listed.map((v) => ({
    name: v.name,
    isMain: v.is_default,
    served: true,
    hidden: v.role === "none",
    logsReads: v.logs_reads,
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
export function VaultAccessSection({
  accounts,
  providerName = null,
}: {
  accounts: AccountSummary[];
  /** The sign-in provider, when there is one: its groups can have rules. */
  providerName?: string | null;
}) {
  const headingId = useId();
  const [data, setData] = useState<AdminLoad<AccessData>>({ status: "loading" });

  // A reload keeps the rules on screen until the new ones land; a failed
  // one keeps them too, as the rows already say what the server has.
  const load = useCallback(() => {
    setData((current) =>
      current.status === "ready" ? current : { status: "loading" },
    );
    Promise.all([listVaultRules(), listVaults(true), getInstanceSettings()])
      .then(async ([rules, vaults, settings]) => {
        const blocks = vaultBlocks(vaults, rules);
        setData({
          status: "ready",
          value: {
            rules,
            vaults: blocks,
            policies: await loadPolicies(blocks),
            mainVaultAccess: settings.main_vault_access_fallback,
            adminsUseEveryVault: settings.admins_use_every_vault,
          },
        });
      })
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

  async function changeDefault(vault: string, level: DefaultAccess | null) {
    const policy = await setVaultDefaultAccess(vault, level);
    setData((current) =>
      current.status === "ready"
        ? {
            ...current,
            value: {
              ...current.value,
              policies: { ...current.value.policies, [vault]: policy },
            },
          }
        : current,
    );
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
    const { vaults, rules, policies, mainVaultAccess, adminsUseEveryVault } =
      data.value;
    body = vaults.map((vault) => (
      <VaultRules
        key={vault.name}
        vault={vault}
        accounts={accounts}
        adminsUseEveryVault={adminsUseEveryVault}
        // Rules on admin accounts are ignored (KTD2) where admins need none:
        // they are one line.
        rules={rules.filter(
          (r) =>
            r.vault === vault.name &&
            !(
              adminsUseEveryVault &&
              accounts.some((a) => a.id === r.user_id && a.is_admin)
            ),
        )}
        mainVaultAccess={mainVaultAccess}
        policy={policies[vault.name] ?? null}
        providerName={providerName}
        onDefaultChange={(level) => changeDefault(vault.name, level)}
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
        {data.status === "ready" && !data.value.adminsUseEveryVault
          ? "Admins manage every vault here, and read one only with a rule. Everyone gets"
          : "Admins can use every vault. Anyone else gets"}{" "}
        what a rule here, or a group of theirs, gives them. A person without either gets
        the default the first line of each vault shows; an agent needs a rule of its
        own.
      </p>
      {body}
    </section>
  );
}

/** What accounts without a rule get from the instance when the vault sets
 * nothing of its own. */
function defaultAccess(
  vault: VaultBlock,
  mainVaultAccess: AccessRole | null,
): string | null {
  if (!vault.isMain) return ROLE_LABELS.none;
  return mainVaultAccess === null ? null : ROLE_LABELS[mainVaultAccess];
}

/** One vault's block: what accounts without a rule get, then each rule,
 * and a form to add one. The admin section and the owner's share it; what
 * differs is the accounts they know and where a change goes. */
export function VaultRules({
  vault,
  accounts,
  rules,
  mainVaultAccess,
  adminsUseEveryVault = true,
  policy,
  providerName,
  onDefaultChange,
  onChange,
  onRemove,
  onAdd,
}: {
  vault: VaultBlock;
  accounts: AccountSummary[];
  rules: VaultRule[];
  /** What the instance gives accounts without a rule on the main vault;
   * `null` when the viewer is not told (only admins read instance settings). */
  mainVaultAccess: AccessRole | null;
  /** Whether admins need no rule. */
  adminsUseEveryVault?: boolean;
  /** The vault's own settings, `null` while the vault is not served. */
  policy: VaultPolicy | null;
  providerName: string | null;
  onDefaultChange: (level: DefaultAccess | null) => Promise<void>;
  onChange: (rule: VaultRule, role: AccessRole) => Promise<void>;
  onRemove: (rule: VaultRule) => Promise<void>;
  onAdd: (rule: VaultRule) => Promise<void>;
}) {
  const headingId = useId();
  const admins = accounts.filter((a) => a.is_admin && adminsUseEveryVault);
  const byId = new Map(accounts.map((a) => [a.id, a]));
  const sorted = [...rules].sort((a, b) =>
    nameOf(byId, a.user_id).localeCompare(nameOf(byId, b.user_id)),
  );
  // An account with a rule here already has its row; an admin needs none,
  // and a deactivated account can't use one.
  const candidates = accounts.filter(
    (a) => !admins.includes(a) && a.is_active && !rules.some((r) => r.user_id === a.id),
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
        <DefaultAccessRow
          vault={vault}
          inherited={defaultAccess(vault, mainVaultAccess)}
          policy={policy}
          onChange={onDefaultChange}
        />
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
        {vault.logsReads !== undefined && (
          <ReadLogRow vault={vault.name} logsReads={vault.logsReads} />
        )}
      </ul>
      {rules.length === 0 && (
        <p className="empty-hint">
          No rules: only {adminsUseEveryVault && "admins, and "}people the default
          {providerName !== null && " or a group"} covers can use this vault. An agent
          needs a rule.
        </p>
      )}
      {vault.served && candidates.length > 0 && (
        <AddAccessForm vault={vault.name} candidates={candidates} onAdd={onAdd} />
      )}
      {policy !== null && (
        <EmergencyAccess vault={vault.name} canTake={vault.hidden === true} />
      )}
      {providerName !== null && policy !== null && (
        <VaultGroups vault={vault.name} providerName={providerName} />
      )}
    </section>
  );
}

/** Switches the log of who reads which note of a vault. */
function ReadLogRow({ vault, logsReads }: { vault: string; logsReads: boolean }) {
  const { refreshVaults } = useVaults();
  const [isOn, setIsOn] = useState(logsReads);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(next: boolean) {
    setSaving(true);
    setError(null);
    try {
      await setReadLog(vault, next);
      setIsOn(next);
      refreshVaults();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <SettingRowShell
      label={`Log who reads notes in ${vault}`}
      note="In the activity log, for 90 days at most. Everyone who can read this vault is told. Check first what the law asks for where you are."
      error={error}
      control={(aria) => (
        <input
          type="checkbox"
          {...aria}
          checked={isOn}
          disabled={saving}
          onChange={(event) => void save(event.target.checked)}
        />
      )}
    />
  );
}

/** The roles a rule's selector offers: the ones its account can be given,
 * plus the rule's own when it is another (set before the account was an
 * agent, say), so the selector shows it instead of a blank. */
function rolesFor(current: AccessRole, account: AccountSummary | undefined) {
  const roles = rolesOf(account);
  return roles.includes(current) ? roles : [...roles, current];
}

/** The levels a default's selector offers, plus the one it has now. */
function defaultChoices(own: DefaultAccess | null) {
  return own === null || DEFAULT_CHOICES.includes(own)
    ? DEFAULT_CHOICES
    : [...DEFAULT_CHOICES, own];
}

/** What people without a rule get here: the vault's own setting, or the
 * instance's when it has none. A change saves as soon as it is made. On the
 * main vault, `CEREBRUM_MAIN_VAULT_ACCESS` can lock it (R5): then it is
 * shown read-only with the variable, and the default saved in the app, which
 * applies if the variable is removed, with a Clear button. */
function DefaultAccessRow({
  vault,
  inherited,
  policy,
  onChange,
}: {
  vault: VaultBlock;
  inherited: string | null;
  policy: VaultPolicy | null;
  onChange: (level: DefaultAccess | null) => Promise<void>;
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const own = policy?.access_without_rule ?? null;

  async function save(value: string) {
    setSaving(true);
    setError(null);
    try {
      await onChange(value === "" ? null : (value as DefaultAccess));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  if (policy?.locked && policy.access_without_rule) {
    const variable = <code>{policy.env_var}</code>;
    return (
      <SettingRowShell
        label="People without a rule"
        value={ROLE_LABELS[policy.access_without_rule]}
        note={
          <span>
            Applies to people only: an agent needs a rule to use this vault. Set on the
            server by {variable}.
            {policy.shadowed && (
              <>
                {" "}
                Your saved default ({ROLE_LABELS[policy.shadowed]}) applies if{" "}
                {variable} is removed.
              </>
            )}
          </span>
        }
        actions={
          policy.shadowed && (
            <button
              type="button"
              className="btn btn-sm btn-after-value"
              aria-label={`Clear: saved default access on ${vault.name}`}
              disabled={saving}
              onClick={() => void save("")}
            >
              Clear
            </button>
          )
        }
        error={error}
      />
    );
  }

  return (
    <li className="settings-list-item">
      <div className="settings-list-item-main">
        <span className="settings-list-item-name">People without a rule</span>
      </div>
      {vault.served && policy ? (
        <label className="settings-row-field">
          Access
          <select
            aria-label={`Access without a rule on ${vault.name}`}
            value={own ?? ""}
            disabled={saving}
            onChange={(event) => void save(event.target.value)}
          >
            <option value="">
              Instance default{inherited === null ? "" : ` (${inherited})`}
            </option>
            {defaultChoices(own).map((level) => (
              <option key={level} value={level}>
                {ROLE_LABELS[level]}
              </option>
            ))}
          </select>
        </label>
      ) : (
        <span className="settings-row-value">{inherited ?? "Instance default"}</span>
      )}
      <div className="settings-list-item-meta">
        Applies to people only: an agent needs a rule to use this vault.
      </div>
      {error && (
        <p className="error-text settings-row-error" role="alert">
          {error}
        </p>
      )}
    </li>
  );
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
            {rolesFor(rule.role, account).map((role) => (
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
  const chosen = candidates.find((a) => String(a.id) === userId);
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
          onChange={(event) => {
            setUserId(event.target.value);
            // An agent is never given more than write.
            const next = candidates.find((a) => String(a.id) === event.target.value);
            if (!rolesOf(next).includes(role)) setRole("write");
          }}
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
          {rolesOf(chosen).map((r) => (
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
