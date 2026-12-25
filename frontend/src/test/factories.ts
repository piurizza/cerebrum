import { resetVaultFoldersForTests, VAULT_SETTINGS_KEY } from "../lib/vaultSettings";
import type { AccountSummary, ApiTokenMeta } from "../types/auth";
import type { NoteMeta } from "../types/note";

/** Builds a minimal `NoteMeta` fixture -- `tags`/`created`/`updated` default
 * to their "unset" values since most tests only care about `path`/`title`.
 * `title` defaults to `path` when a test doesn't care what it displays. */
export function makeNoteMeta(path: string, title: string = path): NoteMeta {
  return { path, title, tags: [], created: null, updated: null };
}

/** `navigator.onLine` has no setter -- jsdom implements it as a read-only
 * getter, so tests that need to simulate connectivity changes have to
 * redefine the property via `Object.defineProperty` instead of a plain
 * assignment. Shared here since `AuthContext` and `OfflineContext` both
 * need to drive it in their tests. */
export function setNavigatorOnLine(value: boolean): void {
  Object.defineProperty(window.navigator, "onLine", {
    configurable: true,
    value,
  });
}

/** Seeds the cached vault settings as if the server last reported
 * `read_only: readOnly` (or clears them, for `null` = never fetched), and
 * drops the in-memory copy so the next read picks it up. Call before
 * rendering: it does not notify mounted subscribers. */
/** Seeds the cached vault settings with a start note (`null` clears them),
 * the way `setCachedVaultReadOnly` does for read-only. Call before rendering. */
export function setCachedHomeNote(homeNote: string | null): void {
  if (homeNote === null) {
    window.localStorage.removeItem(VAULT_SETTINGS_KEY);
  } else {
    window.localStorage.setItem(
      VAULT_SETTINGS_KEY,
      JSON.stringify({ home_note: homeNote }),
    );
  }
  resetVaultFoldersForTests();
}

export function setCachedVaultReadOnly(readOnly: boolean | null): void {
  if (readOnly === null) {
    window.localStorage.removeItem(VAULT_SETTINGS_KEY);
  } else {
    window.localStorage.setItem(
      VAULT_SETTINGS_KEY,
      JSON.stringify({ read_only: readOnly }),
    );
  }
  resetVaultFoldersForTests();
}

/** An account as `GET /api/accounts` lists it: an active member who signs
 * in, unless overridden. An agent is `{ can_sign_in: false }`. */
export function makeAccount(
  id: number,
  username: string,
  overrides: Partial<AccountSummary> = {},
): AccountSummary {
  return {
    id,
    username,
    is_admin: false,
    is_active: true,
    can_sign_in: true,
    has_password: true,
    is_erased: false,
    ...overrides,
  };
}

/** A token as the token lists return it: live, full, never used, minted
 * by its owner, unless overridden. */
export function makeApiToken(
  id: number,
  name: string,
  overrides: Partial<ApiTokenMeta> = {},
): ApiTokenMeta {
  return {
    id,
    name,
    created_at: "2026-12-01T09:00:00Z",
    last_used_at: null,
    revoked: false,
    read_only: false,
    created_by: null,
    expires_at: null,
    expired: false,
    vaults: null,
    ...overrides,
  };
}
