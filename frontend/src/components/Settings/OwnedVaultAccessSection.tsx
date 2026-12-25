import { type ReactNode, useCallback, useEffect, useId, useState } from "react";
import {
  deleteRuleOfVault,
  getVaultPolicy,
  listAccountDirectory,
  listRulesOfVault,
  setRuleOfVault,
  setVaultDefaultAccess,
} from "../../api/client";
import type {
  AccessRole,
  AccountSummary,
  DefaultAccess,
  VaultPolicy,
  VaultRule,
} from "../../types/auth";
import type { VaultInfo } from "../../types/vault";
import { type AdminLoad, adminLoadFailure, orNullWhenMissing } from "./adminLoad";
import { type VaultBlock, VaultRules } from "./VaultAccessSection";

interface OwnedData {
  /** The accounts an owner can pick, from the directory: usernames only, so
   * everything else about them is filled in as "an ordinary active person". */
  accounts: AccountSummary[];
  rules: Record<string, VaultRule[]>;
  policies: Record<string, VaultPolicy>;
  /** The vaults the server answers 404 on (one that failed to start): shown
   * as not served, with nothing to change. */
  missing: Set<string>;
}

function asAccount(entry: { id: number; username: string }): AccountSummary {
  return {
    id: entry.id,
    username: entry.username,
    is_admin: false,
    is_active: true,
    can_sign_in: true,
    responsible_user_id: null,
    has_password: true,
    is_erased: false,
  };
}

/** Who may use the vaults this account owns (R26): the same blocks an admin
 * sees, for those vaults only, from the owner's own routes. The server
 * refuses what an owner may not do (an agent above write, the vault's last
 * owner stepping down) and the row shows why. Shown only to an account that
 * owns a vault and is not an admin; the page decides that. */
export function OwnedVaultAccessSection({
  vaults,
  providerName = null,
}: {
  vaults: VaultInfo[];
  providerName?: string | null;
}) {
  const headingId = useId();
  const [data, setData] = useState<AdminLoad<OwnedData>>({ status: "loading" });
  const names = vaults.map((v) => v.name).join("\n");

  const load = useCallback(() => {
    const owned = names.split("\n");
    setData((current) =>
      current.status === "ready" ? current : { status: "loading" },
    );
    // Per vault, so one that failed to start (404) does not take the
    // others' rules down with it.
    Promise.all([
      listAccountDirectory(),
      Promise.all(owned.map((name) => orNullWhenMissing(listRulesOfVault(name)))),
      Promise.all(owned.map((name) => orNullWhenMissing(getVaultPolicy(name)))),
    ])
      .then(([directory, rules, policies]) => {
        const loaded = { rules: {}, policies: {} } as Pick<
          OwnedData,
          "rules" | "policies"
        >;
        const missing = new Set<string>();
        owned.forEach((name, i) => {
          const [vaultRules, policy] = [rules[i], policies[i]];
          if (vaultRules === null || policy === null) missing.add(name);
          loaded.rules[name] = vaultRules ?? [];
          if (policy !== null) loaded.policies[name] = policy;
        });
        setData({
          status: "ready",
          value: { accounts: directory.map(asAccount), ...loaded, missing },
        });
      })
      .catch((err: unknown) =>
        setData((current) =>
          current.status === "ready" ? current : adminLoadFailure(err),
        ),
      );
  }, [names]);

  useEffect(() => {
    load();
  }, [load]);

  function updateRules(vault: string, change: (rules: VaultRule[]) => VaultRule[]) {
    setData((current) =>
      current.status === "ready"
        ? {
            ...current,
            value: {
              ...current.value,
              rules: {
                ...current.value.rules,
                [vault]: change(current.value.rules[vault] ?? []),
              },
            },
          }
        : current,
    );
  }

  const putRule = (rule: VaultRule) =>
    updateRules(rule.vault, (rules) => [
      ...rules.filter((r) => r.user_id !== rule.user_id),
      rule,
    ]);

  async function changeRole(rule: VaultRule, role: AccessRole) {
    putRule({ ...rule, role });
    try {
      await setRuleOfVault(rule.vault, rule.user_id, role);
    } catch (err) {
      putRule(rule);
      throw err;
    }
  }

  async function removeRule(rule: VaultRule) {
    await deleteRuleOfVault(rule.vault, rule.user_id);
    updateRules(rule.vault, (rules) => rules.filter((r) => r.user_id !== rule.user_id));
  }

  async function addRule(rule: VaultRule) {
    await setRuleOfVault(rule.vault, rule.user_id, rule.role);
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
    const { accounts, rules, policies, missing } = data.value;
    body = vaults.map((vault) => {
      const block: VaultBlock = {
        name: vault.name,
        isMain: vault.is_default,
        served: !missing.has(vault.name),
      };
      return (
        <VaultRules
          key={vault.name}
          vault={block}
          accounts={accounts}
          rules={rules[vault.name] ?? []}
          mainVaultAccess={null}
          policy={policies[vault.name] ?? null}
          providerName={providerName}
          onDefaultChange={(level) => changeDefault(vault.name, level)}
          onChange={changeRole}
          onRemove={removeRule}
          onAdd={addRule}
        />
      );
    });
  }

  return (
    <section className="settings-section" aria-labelledby={headingId}>
      <h2 id={headingId}>Vault access</h2>
      <p className="empty-hint">
        You own {vaults.length === 1 ? "this vault" : "these vaults"}, so you decide who
        may use {vaults.length === 1 ? "it" : "them"}: an account with a rule gets what
        the rule says, a person without one what the first line shows, and an agent
        nothing until you give it a rule.
      </p>
      {body}
    </section>
  );
}
