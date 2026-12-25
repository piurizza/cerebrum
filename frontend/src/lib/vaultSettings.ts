import { getVaultSettings } from "../api/client";
import type { VaultSettings } from "../types/vault";
import { normalizeVaultFolder } from "./vaultFolder";
import { MAIN_VAULT, type VaultRef } from "./vaultRef";

/** Each vault's conventions (`GET /api/vault-settings`, or
 * `/api/v/<name>/vault-settings`), kept per vault (R10): where
 * "Today" creates daily notes, which folder holds templates, which
 * link form the editor's `[[` picker inserts, and whether the vault is
 * read-only.
 *
 * Read synchronously through `vaultFolders()`, `vaultLinkFormat()` and
 * `vaultReadOnly()` --
 * `dailyNote.ts`, `templates.ts` and the link picker only need them
 * inside click handlers, by which time
 * `loadVaultSettings()` (fired for the main vault on app load and on
 * login, next to `syncAllVaults()`, for every other vault by that sync,
 * and again for another vault when it is opened)
 * has normally finished. Until it has, and whenever the
 * server can't be reached, the last values the server sent are used
 * from `localStorage`, then the defaults. `vaultReadOnly()` also drives
 * rendering (`useCanWrite`), as does `vaultHomeNote()` (`useHomeNote`), so
 * `subscribeVaultSettings()` lets React re-render when a load lands. */
export interface VaultFolders {
  dailyNoteFolder: string;
  templatesFolder: string;
}

export type LinkFormat = VaultSettings["link_format"];

export const VAULT_SETTINGS_KEY = "cerebrum:vaultSettings";

/** Where `vault`'s settings are stored: the main vault keeps its v0.5.0
 * key (R2), any other vault gets its own `:<name>` suffix. */
export function vaultSettingsKey(vault: VaultRef): string {
  return vault === MAIN_VAULT ? VAULT_SETTINGS_KEY : `${VAULT_SETTINGS_KEY}:${vault}`;
}

const DEFAULT_DAILY_NOTE_FOLDER = "daily";
const DEFAULT_TEMPLATES_FOLDER = "templates";

interface CurrentSettings {
  folders: VaultFolders;
  linkFormat: LinkFormat;
  homeNote: string;
  dailyHeading: string;
  readOnly: boolean;
}

// By storage key, so a vault's entry and its stored copy share a name.
const current = new Map<string, CurrentSettings>();
const listeners = new Set<() => void>();
// Bumped by `forgetOtherVaultSettings()`, so a load started before it
// can tell its answer belongs to a session that has ended.
let othersGeneration = 0;

function toSettings(
  raw: Partial<Record<keyof VaultSettings, unknown>> | null,
): CurrentSettings {
  const text = (value: unknown) => (typeof value === "string" ? value : undefined);
  return {
    folders: {
      dailyNoteFolder: normalizeVaultFolder(
        text(raw?.daily_note_folder),
        DEFAULT_DAILY_NOTE_FOLDER,
      ),
      templatesFolder: normalizeVaultFolder(
        text(raw?.templates_folder),
        DEFAULT_TEMPLATES_FOLDER,
      ),
    },
    // Anything unexpected (an older server without the field included)
    // means the long-standing default.
    linkFormat: raw?.link_format === "wikilink" ? "wikilink" : "markdown",
    // Blank (none set, an older server) keeps the tag browser as the front page.
    homeNote: text(raw?.home_note) ?? "",
    // Blank (none set, an older server) is the full date.
    dailyHeading: text(raw?.daily_heading) ?? "",
    // Unknown (never fetched, an older server, anything but `true`) counts
    // as writable: a failed first request must not lock writes for the
    // session, and the server refuses writes with a 403 regardless.
    readOnly: raw?.read_only === true,
  };
}

function readStored(key: string): CurrentSettings {
  try {
    const stored = window.localStorage.getItem(key);
    return toSettings(stored ? JSON.parse(stored) : null);
  } catch {
    // No storage (private window, node test environment) or a corrupt
    // value -- the defaults are a safe answer either way.
    return toSettings(null);
  }
}

function settingsOf(vault: VaultRef): CurrentSettings {
  const key = vaultSettingsKey(vault);
  let settings = current.get(key);
  if (!settings) {
    settings = readStored(key);
    current.set(key, settings);
  }
  return settings;
}

export function vaultFolders(vault: VaultRef): VaultFolders {
  return settingsOf(vault).folders;
}

/** The link form the editor's `[[` picker inserts: `markdown` unless the
 * server is set to `wikilink`. */
export function vaultLinkFormat(vault: VaultRef): LinkFormat {
  return settingsOf(vault).linkFormat;
}

/** The vault-relative path of the note the front address opens instead of
 * the tag browser, or `""` when the vault has none. */
export function vaultHomeNote(vault: VaultRef): string {
  return settingsOf(vault).homeNote;
}

/** The date format of a new daily note's heading, or `""` for the full date. */
export function vaultDailyHeading(vault: VaultRef): string {
  return settingsOf(vault).dailyHeading;
}

/** Whether the server refuses this account's writes to `vault` (a
 * read-only vault). The cached value until this session's load
 * lands, `false` when nothing is known. Stable between loads, so it is a
 * valid `useSyncExternalStore` snapshot. */
export function vaultReadOnly(vault: VaultRef): boolean {
  return settingsOf(vault).readOnly;
}

/** Called after each successful `loadVaultSettings()`. Returns the
 * unsubscribe function, the `useSyncExternalStore` contract. */
export function subscribeVaultSettings(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Fetch the server's settings and remember them. Never throws: offline,
 * logged out, or an older server without the endpoint all just keep the
 * values already in use. Fire-and-forget, like `syncVault()`. */
export async function loadVaultSettings(vault: VaultRef): Promise<void> {
  const generation = othersGeneration;
  let settings: VaultSettings;
  try {
    settings = await getVaultSettings(vault);
  } catch {
    return;
  }
  // The session ended while this was in flight: another vault's settings
  // must not come back after logout forgot them.
  if (vault !== MAIN_VAULT && generation !== othersGeneration) return;
  const key = vaultSettingsKey(vault);
  current.set(key, toSettings(settings));
  try {
    window.localStorage.setItem(key, JSON.stringify(settings));
  } catch {
    // Storage unavailable: the in-memory copy still serves this session.
  }
  for (const listener of listeners) listener();
}

/** On logout or when the session ends: forgets every vault's settings held
 * in memory but the main vault's, which stay as they did before vaults
 * (v0.5.0), and drops another vault's load still in flight. The stored
 * copies are deleted by `forgetOtherVaultsOffline()`, the caller, before
 * this runs: a listener re-reading a vault's settings here must not find
 * them in storage and put them back. */
export function forgetOtherVaultSettings(): void {
  othersGeneration += 1;
  const mainKey = vaultSettingsKey(MAIN_VAULT);
  for (const key of [...current.keys()]) {
    if (key !== mainKey) current.delete(key);
  }
  for (const listener of listeners) listener();
}

/** Forget the in-memory copy so the next read goes back to storage. For
 * tests only. */
export function resetVaultFoldersForTests(): void {
  current.clear();
}
