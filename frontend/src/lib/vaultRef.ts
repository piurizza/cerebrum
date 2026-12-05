import type { VaultInfo } from "../types/vault";

/** Which vault a page, request or stored setting is about.
 *
 * `MAIN_VAULT` is the main vault. It keeps the bare addresses (`/notes/...`
 * in the app, `/api/...` on the server, KTD8), so it is known without its
 * name and before the vault list loads: a single-vault install never waits
 * on that list (R2). Any other vault is its name, and lives under
 * `/v/<name>/` and `/api/v/<name>/`. */
export type VaultRef = string | null;

export const MAIN_VAULT = null;

/** A string that tells vaults apart, for React keys and storage keys: empty
 * for the main vault, which no vault name can be. */
export function vaultKey(vault: VaultRef): string {
  return vault ?? "";
}

/** The last vault list the server sent (`localStorage`), for opening a
 * `/v/<name>/` page before this session's list arrives, or without a
 * connection. Written by `VaultProvider`, deleted on logout. */
export const VAULTS_KEY = "cerebrum:vaults";

/** The `VaultRef` a listed vault is reached by: `MAIN_VAULT` for the main
 * vault, its name for any other. */
export function vaultRefOf(info: VaultInfo): VaultRef {
  return info.is_default ? MAIN_VAULT : info.name;
}

/** `vault`'s entry in `vaults`, if the list has it. The main vault is found
 * by its flag, as `MAIN_VAULT` carries no name. */
export function currentVaultInfo(
  vaults: VaultInfo[],
  vault: VaultRef,
): VaultInfo | undefined {
  return vault === MAIN_VAULT
    ? vaults.find((v) => v.is_default)
    : vaults.find((v) => v.name === vault);
}
