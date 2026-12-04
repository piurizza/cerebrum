import { useSyncExternalStore } from "react";
import { useOffline } from "../context/OfflineContext";
import { useVault } from "../context/VaultContext";
import { subscribeVaultSettings, vaultReadOnly } from "../lib/vaultSettings";

/** Whether the server refuses writes to the current vault (a read-only
 * vault, R10), re-rendering when vault settings load.
 * Cached value until then, `false` when nothing is known. Write controls
 * use it to decide *how* to be unavailable: hidden when the vault is
 * read-only (permanent), disabled when merely offline (temporary). */
export function useVaultReadOnly(): boolean {
  const vault = useVault();
  return useSyncExternalStore(subscribeVaultSettings, () => vaultReadOnly(vault));
}

/** Whether a write (save, create, rename, delete, upload) can be attempted
 * right now: online and the vault is not read-only. The one place write
 * gating is decided -- kept out of `OfflineContext`, which mounts above
 * the router and must stay about connectivity alone. */
export function useCanWrite(): boolean {
  const { isOffline } = useOffline();
  const readOnly = useVaultReadOnly();
  return !isOffline && !readOnly;
}
