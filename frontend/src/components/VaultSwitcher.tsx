import { useNavigate } from "react-router-dom";
import { useVaults } from "../context/VaultContext";
import { vaultRoute } from "../lib/routes";
import { MAIN_VAULT } from "../lib/vaultRef";

/** Picks the vault to work in (R9). Only there when the account can see
 * more than one. A pick navigates through the router to that vault's front
 * page, so an editor with unsaved changes still asks first; the select
 * stays on the current vault until the navigation happens. */
export function VaultSwitcher() {
  const { vaults, shownName } = useVaults();
  const navigate = useNavigate();

  if (vaults.length < 2) return null;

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
      {vaults.map((v) => (
        <option key={v.name} value={v.name}>
          {v.read_only ? `${v.name} (read-only)` : v.name}
        </option>
      ))}
    </select>
  );
}
