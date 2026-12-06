import { useSyncExternalStore } from "react";
import { useVault } from "../context/VaultContext";
import { subscribeVaultSettings, vaultHomeNote } from "../lib/vaultSettings";

/** The current vault's configured start note (`home_note` in the vault
 * settings), `""` when it has none. Re-renders when the settings load, so
 * a first visit with nothing cached switches over as soon as the server
 * has answered. */
export function useHomeNote(): string {
  const vault = useVault();
  return useSyncExternalStore(subscribeVaultSettings, () => vaultHomeNote(vault));
}
