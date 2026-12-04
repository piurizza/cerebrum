import { useSyncExternalStore } from "react";
import { useOffline } from "../context/OfflineContext";
import { useVaults } from "../context/VaultContext";
import { MAIN_VAULT } from "../lib/vaultRef";
import { subscribeVaultSettings, vaultReadOnly } from "../lib/vaultSettings";

/** Whether the server refuses this account's writes to the current vault:
 * a read-only vault (R10), or one the vault list says this account may
 * only read (`role: "read"`). Re-renders when vault settings load; the
 * cached settings until then, `false` when nothing is known. Before the
 * vault list is known only the settings decide, so the main vault works
 * as before without waiting on the list (R2). Write controls use it to
 * decide *how* to be unavailable: hidden when the vault is read-only
 * (permanent), disabled when merely offline (temporary). */
export function useVaultReadOnly(): boolean {
  const { vault, vaults } = useVaults();
  const readOnly = useSyncExternalStore(subscribeVaultSettings, () =>
    vaultReadOnly(vault),
  );
  const info =
    vault === MAIN_VAULT
      ? vaults.find((v) => v.is_default)
      : vaults.find((v) => v.name === vault);
  return readOnly || info?.role === "read";
}

/** Whether a write (save, create, rename, delete, upload) can be attempted
 * right now: online and the vault is not read-only for this account. The
 * one place write gating is decided -- kept out of `OfflineContext`, which
 * mounts above the router and must stay about connectivity alone. */
export function useCanWrite(): boolean {
  const { isOffline } = useOffline();
  const readOnly = useVaultReadOnly();
  return !isOffline && !readOnly;
}
