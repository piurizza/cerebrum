import { useSyncExternalStore } from "react";
import { useOffline } from "../context/OfflineContext";
import { useVaults } from "../context/VaultContext";
import { atLeast } from "../lib/accessLadder";
import { currentVaultInfo } from "../lib/vaultRef";
import { subscribeVaultSettings, vaultReadOnly } from "../lib/vaultSettings";

/** What the vault list says the account may do in the current vault, or
 * `undefined` before the list is known. */
function useVaultRole() {
  const { vault, vaults } = useVaults();
  return currentVaultInfo(vaults, vault)?.role;
}

/** Whether the server refuses this account every write to the current
 * vault: a read-only vault (R10), or one where
 * the vault list gives this account less than propose. Re-renders when
 * vault settings load; the cached settings until then, `false` when
 * nothing is known. Before the vault list is known only the settings
 * decide, so the main vault works as before without waiting on the list
 * (R2). Controls for creating, editing and deleting notes use it to
 * decide *how* to be unavailable: hidden when the vault is read-only
 * (permanent), disabled when merely offline (temporary). An account that
 * may only propose has them too: its changes become proposals. */
export function useVaultReadOnly(): boolean {
  const { vault } = useVaults();
  const readOnly = useSyncExternalStore(subscribeVaultSettings, () =>
    vaultReadOnly(vault),
  );
  const role = useVaultRole();
  return readOnly || (role !== undefined && !atLeast(role, "propose"));
}

/** Whether this account may not write directly to the current vault: it
 * may only read, or only propose. The controls that need write access --
 * move, task changes, image uploads -- are hidden for it, since a
 * proposal covers creating, editing and deleting a note only. */
export function useVaultNoDirectWrite(): boolean {
  const readOnly = useVaultReadOnly();
  const role = useVaultRole();
  return readOnly || (role !== undefined && !atLeast(role, "write"));
}

/** Whether a change to a note here becomes a proposal. */
export function useVaultProposesOnly(): boolean {
  const readOnly = useVaultReadOnly();
  const noDirectWrite = useVaultNoDirectWrite();
  return noDirectWrite && !readOnly;
}

/** Whether a create, edit or delete can be attempted right now: online
 * and the vault isn't read-only for the account (`useVaultReadOnly`). */
export function useCanEdit(): boolean {
  const { isOffline } = useOffline();
  const readOnly = useVaultReadOnly();
  return !isOffline && !readOnly;
}

/** Whether a direct write (move, task change, image upload) can be
 * attempted right now: online and write access or more -- admins,
 * maintainers and owners included. The one place write gating is
 * decided -- kept out of `OfflineContext`, which mounts above the router
 * and must stay about connectivity alone. */
export function useCanWrite(): boolean {
  const { isOffline } = useOffline();
  const noDirectWrite = useVaultNoDirectWrite();
  return !isOffline && !noDirectWrite;
}
