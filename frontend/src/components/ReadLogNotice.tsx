import { useVaults } from "../context/VaultContext";
import { currentVaultInfo } from "../lib/vaultRef";

/** Tells whoever reads a note that this is logged, where it is. */
export function ReadLogNotice() {
  const { vault, vaults } = useVaults();
  if (!currentVaultInfo(vaults, vault)?.logs_reads) return null;
  return (
    <p className="empty-hint">
      This vault keeps a log of who opens its notes. Admins can see it.
    </p>
  );
}
