import { encodeNotePath } from "../api/client";
import { MAIN_VAULT, type VaultRef } from "./vaultRef";

/** The one place a page address inside a vault is built (KTD8, R8): the
 * main vault keeps its v0.5.0 addresses (`/`, `/graph`, `/notes/...`), any
 * other vault gets the same pages under `/v/<name>/`. `rest` is the page's
 * address as the main vault has it, starting with `/`. Global pages
 * (`/settings`, `/login`, `/register`) belong to no vault and don't come
 * through here. */
export function vaultRoute(vault: VaultRef, rest: string): string {
  if (vault === MAIN_VAULT) return rest;
  return `/v/${encodeURIComponent(vault)}${rest}`;
}

/** The address of the note at `path` in `vault`. */
export function noteRoute(vault: VaultRef, path: string): string {
  return vaultRoute(vault, `/notes/${encodeNotePath(path)}`);
}

const VAULT_PATH = /^\/v\/([^/]+)(\/.*)?$/;

/** Splits a page address into the vault it names (`null` for a bare,
 * main-vault or global address) and the rest, as the main vault would have
 * it. The inverse of `vaultRoute`. */
export function parseVaultPath(pathname: string): {
  name: string | null;
  rest: string;
} {
  const match = VAULT_PATH.exec(pathname);
  if (!match) return { name: null, rest: pathname };
  let name: string;
  try {
    name = decodeURIComponent(match[1]);
  } catch {
    // A malformed escape names no vault there is; kept as typed so the
    // "Vault not found" page shows it.
    name = match[1];
  }
  return { name, rest: match[2] ?? "/" };
}
