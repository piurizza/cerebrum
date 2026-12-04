import { useNavigate } from "react-router-dom";
import { useOffline } from "../context/OfflineContext";
import { useVaults } from "../context/VaultContext";
import { vaultRoute } from "../lib/routes";
import { MAIN_VAULT } from "../lib/vaultRef";
import type { VaultInfo } from "../types/vault";

/** Picks the vault to work in (R9). Only there when the account can see
 * more than one. A pick navigates through the router to that vault's front
 * page, so an editor with unsaved changes still asks first; the select
 * stays on the current vault until the navigation happens. Offline, a
 * vault never synced on this device says it can't be opened. */
export function VaultSwitcher() {
  const { vaults, shownName } = useVaults();

  if (vaults.length < 2) return null;

  return <VaultSelect vaults={vaults} shownName={shownName} />;
}

function VaultSelect({
  vaults,
  shownName,
}: {
  vaults: VaultInfo[];
  shownName: string | null;
}) {
  const { isOffline, lastSyncedAt } = useOffline();
  const navigate = useNavigate();

  return (
    <select
      className="vault-switcher"
      aria-label="Vault"
      value={shownName ?? ""}
      onChange={(event) => {
        const target = vaults.find((v) => v.name === event.target.value);
        if (!target) return;
        navigate(vaultRoute(target.is_default ? MAIN_VAULT : target.name, "/"));
      }}
    >
      {vaults.map((v) => {
        let label = v.read_only ? `${v.name} (read-only)` : v.name;
        if (isOffline && lastSyncedAt(v.is_default ? MAIN_VAULT : v.name) === null) {
          label += " (not available offline)";
        }
        return (
          <option key={v.name} value={v.name}>
            {label}
          </option>
        );
      })}
    </select>
  );
}
