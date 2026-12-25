import { type FormEvent, useCallback, useEffect, useState } from "react";
import {
  deleteGroupRule,
  errorMessage,
  listGroupRules,
  setGroupRule,
} from "../../api/client";
import type { GroupRole, GroupRule } from "../../types/auth";

const ROLES: [GroupRole, string][] = [
  ["read", "Read"],
  ["propose", "Propose"],
  ["write", "Write"],
];

function RoleOptions() {
  return ROLES.map(([role, label]) => (
    <option key={role} value={role}>
      {label}
    </option>
  ));
}

/** What the sign-in provider's groups give on one vault. A change saves as soon
 * as it is made. */
export function VaultGroups({
  vault,
  providerName,
}: {
  vault: string;
  providerName: string;
}) {
  const [rules, setRules] = useState<GroupRule[] | null>(null);
  const [group, setGroup] = useState("");
  const [role, setRole] = useState<GroupRole>("read");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    setError(null);
    listGroupRules(vault).then(setRules, (err: unknown) => setError(errorMessage(err)));
  }, [vault]);
  useEffect(load, [load]);

  async function run(change: () => Promise<GroupRule[]>): Promise<boolean> {
    setSaving(true);
    setError(null);
    try {
      setRules(await change());
      return true;
    } catch (err) {
      setError(errorMessage(err));
      return false;
    } finally {
      setSaving(false);
    }
  }

  async function add(event: FormEvent) {
    event.preventDefault();
    const name = group.trim();
    if (rules?.some((rule) => rule.group === name)) {
      setError(`${name} is already in the list: change its role there.`);
      return;
    }
    if (await run(() => setGroupRule(vault, group, role))) {
      setGroup("");
      setRole("read");
    }
  }

  function remove(name: string) {
    void run(async () => {
      await deleteGroupRule(vault, name);
      return (rules ?? []).filter((rule) => rule.group !== name);
    });
  }

  return (
    <>
      <h4 className="settings-group-title">Groups from {providerName}</h4>
      <p className="empty-hint">
        Everyone in the group gets at least this, from their next sign-in with{" "}
        {providerName}. A rule for one account comes first.
      </p>
      {rules !== null && rules.length > 0 && (
        <ul className="settings-list">
          {rules.map((rule) => (
            <li key={rule.group} className="settings-list-item">
              <div className="settings-list-item-main">
                <span className="settings-list-item-name">{rule.group}</span>
              </div>
              <label className="settings-row-field">
                Role
                <select
                  aria-label={`Role for the group ${rule.group} on ${vault}`}
                  value={rule.role}
                  disabled={saving}
                  onChange={(event) => {
                    const next = event.target.value as GroupRole;
                    void run(() => setGroupRule(vault, rule.group, next));
                  }}
                >
                  <RoleOptions />
                </select>
              </label>
              <button
                type="button"
                className="btn btn-sm btn-danger-outline"
                aria-label={`Remove the group ${rule.group} from ${vault}`}
                disabled={saving}
                onClick={() => remove(rule.group)}
              >
                Remove
              </button>
              <div className="settings-list-item-meta">
                {rule.members === 0
                  ? "No account has signed in with this group. Is its name right?"
                  : `${rule.members} ${rule.members === 1 ? "account" : "accounts"} signed in with it`}
              </div>
            </li>
          ))}
        </ul>
      )}
      {rules !== null && (
        <form onSubmit={add} className="settings-inline-form">
          <label className="rename-field">
            Group
            <input
              type="text"
              aria-label={`Group to add to ${vault}`}
              value={group}
              maxLength={256}
              autoComplete="off"
              spellCheck={false}
              disabled={saving}
              onChange={(event) => setGroup(event.target.value)}
            />
          </label>
          <label className="rename-field">
            Role
            <select
              aria-label={`Role to give the group on ${vault}`}
              value={role}
              disabled={saving}
              onChange={(event) => setRole(event.target.value as GroupRole)}
            >
              <RoleOptions />
            </select>
          </label>
          <button
            type="submit"
            className="btn btn-sm"
            aria-label={`Add the group to ${vault}`}
            disabled={saving || group.trim() === ""}
          >
            Add group
          </button>
        </form>
      )}
      {error !== null && (
        <p className="error-text" role="alert">
          {error}{" "}
          {rules === null && (
            <button type="button" className="btn btn-sm" onClick={load}>
              Retry
            </button>
          )}
        </p>
      )}
    </>
  );
}
