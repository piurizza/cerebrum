import { signedInUser } from "../api/client";
import type { Note } from "../types/note";
import { mergeNote } from "./mergeNote";
import { type VaultRef, vaultKey } from "./vaultRef";

const PREFIX = "cerebrum:draft:";
const USER_KEY = "cerebrum:draftUser";

/** Unsaved text of a note, kept in this browser until it is saved or discarded. */
export interface Draft {
  text: string;
  /** The note that the text was made from, and its version. */
  base: string;
  version: string | undefined;
  savedAt: string;
}

/** Whose drafts these are: each account has its own. Without a session, as offline
 * or once it has ended, those of the last one here. Null after a logout. */
function owner(): string | null {
  const user = signedInUser();
  if (user === null) return window.localStorage.getItem(USER_KEY);
  window.localStorage.setItem(USER_KEY, user);
  return user;
}

// Neither an account's id nor a vault's name has a slash; the main vault's name is
// empty here.
const folderOf = (user: string, vault: VaultRef) =>
  `${PREFIX}${user}/${vaultKey(vault)}/`;

/** Whether it is stored. It isn't where the browser keeps nothing, or no more. */
export function saveDraft(
  vault: VaultRef,
  path: string,
  draft: Omit<Draft, "savedAt">,
): boolean {
  try {
    const user = owner();
    if (user === null) return false;
    window.localStorage.setItem(
      folderOf(user, vault) + path,
      JSON.stringify({ ...draft, savedAt: new Date().toISOString() }),
    );
    return true;
  } catch {
    return false;
  }
}

export function loadDraft(vault: VaultRef, path: string): Draft | null {
  try {
    const user = owner();
    if (user === null) return null;
    const stored = window.localStorage.getItem(folderOf(user, vault) + path);
    const draft = stored === null ? null : JSON.parse(stored);
    const isDraft = typeof draft?.text === "string" && typeof draft.base === "string";
    return isDraft ? draft : null;
  } catch {
    return null;
  }
}

export function removeDraft(vault: VaultRef, path: string): void {
  try {
    const user = owner();
    if (user !== null) window.localStorage.removeItem(folderOf(user, vault) + path);
  } catch {
    // Storage unavailable: nothing was stored there to delete.
  }
}

/** Whether another tab has just deleted the draft of this note, but not by a logout,
 * which begins with the key that says whose they are. */
export function isDraftRemoval(
  event: StorageEvent,
  vault: VaultRef,
  path: string,
): boolean {
  if (event.newValue !== null) return false;
  try {
    const user = window.localStorage.getItem(USER_KEY);
    return user !== null && event.key === folderOf(user, vault) + path;
  } catch {
    return false;
  }
}

/** The drafts of a folder's notes go where the notes went. */
export function moveDrafts(
  vault: VaultRef,
  folder: string,
  newFolder: string,
  stayed: string[],
): void {
  try {
    const user = owner();
    if (user === null) return;
    const root = folderOf(user, vault);
    for (const key of Object.keys(window.localStorage)) {
      if (!key.startsWith(`${root}${folder}/`)) continue;
      const path = key.slice(root.length);
      const draft = window.localStorage.getItem(key);
      if (draft === null || stayed.includes(path)) continue;
      const to = root + newFolder + path.slice(folder.length);
      window.localStorage.removeItem(key);
      window.localStorage.setItem(to, draft);
    }
  } catch {
    // Storage unavailable: nothing was stored there to move.
  }
}

/** Every draft, of every account and vault: for a logout. */
export function removeAllDrafts(): void {
  try {
    window.localStorage.removeItem(USER_KEY);
    for (const key of Object.keys(window.localStorage)) {
      if (key.startsWith(PREFIX)) window.localStorage.removeItem(key);
    }
  } catch {
    // Storage unavailable: nothing was stored there to delete.
  }
}

/** The editor's text and the base of the next save for `draft` over `note` as it
 * is now. When both changed the same lines the old base stays, so that the save
 * is refused and the person asked. */
export function restoreDraft(
  draft: Draft,
  note: Note,
): Pick<Draft, "text" | "base" | "version"> {
  const merged = mergeNote(draft.base, draft.text, note.content);
  return merged.ok
    ? { text: merged.text, base: note.content, version: note.version }
    : // Without a version the save would go through unasked.
      { ...draft, version: draft.version ?? "unknown" };
}
