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
