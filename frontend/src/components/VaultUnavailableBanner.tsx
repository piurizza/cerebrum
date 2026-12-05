import { Link } from "react-router-dom";
import { useVaults } from "../context/VaultContext";
import { vaultRoute } from "../lib/routes";
import { MAIN_VAULT } from "../lib/vaultRef";

/** Says the open vault was dropped from the vault list since it was
 * opened, keeping the page under it (an editor's unsaved text stays, and
 * its guard still asks before the link below leaves it). Not dismissible:
 * the vault stays gone. `role="alert"`: the page around it stopped
 * working while the user was on it. */
export function VaultUnavailableBanner() {
  const { unavailable } = useVaults();

  if (!unavailable) return null;

  return (
    <p className="vault-unavailable-banner" role="alert">
      This vault is no longer available.{" "}
      <Link to={vaultRoute(MAIN_VAULT, "/")}>Go to the main vault</Link>
    </p>
  );
}
