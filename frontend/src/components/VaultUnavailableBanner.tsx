import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { useVaults } from "../context/VaultContext";
import { vaultRoute } from "../lib/routes";
import { currentVaultInfo, MAIN_VAULT } from "../lib/vaultRef";

/** Says the open vault was dropped from the vault list since it was
 * opened, keeping the page under it (an editor's unsaved text stays, and
 * its guard still asks before the link below leaves it). Not dismissible:
 * the vault stays gone. `role="alert"`: the page around it stopped
 * working while the user was on it. */
export function VaultUnavailableBanner() {
  const { unavailable, vaults, vault } = useVaults();

  // A vault still building its first index (KTD13) is there, but its
  // notes and search are incomplete until it is ready.
  if (!unavailable && currentVaultInfo(vaults, vault)?.status === "indexing") {
    return (
      <p className="vault-unavailable-banner vault-indexing-banner" role="status">
        This vault is still indexing. Notes and search fill in as it finishes.
      </p>
    );
  }

  if (!unavailable) return null;

  // The dropped vault can be the main one (KTD15): then the way out is the
  // first vault the account still has, if any.
  const hasMain = vaults.some((v) => v.is_default);
  const other = vaults[0];
  let link: ReactNode = null;
  if (hasMain) {
    link = <Link to={vaultRoute(MAIN_VAULT, "/")}>Go to the main vault</Link>;
  } else if (other) {
    link = <Link to={vaultRoute(other.name, "/")}>Go to {other.name}</Link>;
  }

  return (
    <p className="vault-unavailable-banner" role="alert">
      This vault is no longer available. {link}
    </p>
  );
}
