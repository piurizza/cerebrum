import { useCallback, useEffect, useLayoutEffect, useRef } from "react";
import { isDraftRemoval, removeDraft, saveDraft } from "../lib/drafts";
import type { VaultRef } from "../lib/vaultRef";

const WRITE_AFTER_MS = 1000;

interface Edited {
  /** The note in the editor, null while none is loaded. */
  loaded: { vault: VaultRef; path: string } | null;
  text: string;
  base: string;
  version: string | undefined;
  isDirty: boolean;
}

interface DraftKeeper {
  /** Writes the unsaved text at once. Whether it is stored. */
  writeDraft: () => boolean;
  /** Removes it, and keeps no more of this note until its text changes. */
  discardDraft: () => void;
}

/** Keeps the editor's unsaved text in the browser: every second while it changes,
 * when the page is hidden, which is the last a phone tells of a tab that it is
 * about to close, and when the editor goes, as it does when a session ends. Saved
 * text needs no draft. */
export function useDraft({
  loaded,
  text,
  base,
  version,
  isDirty,
}: Edited): DraftKeeper {
  const write = useRef<() => boolean>(() => false);
  const timer = useRef<number | null>(null);
  const discarded = useRef<string | null>(null);

  useLayoutEffect(() => {
    write.current = () =>
      loaded !== null &&
      isDirty &&
      discarded.current !== text &&
      saveDraft(loaded.vault, loaded.path, { text, base, version });
    if (loaded === null || !isDirty || timer.current !== null) return;
    timer.current = window.setTimeout(() => {
      timer.current = null;
      write.current();
    }, WRITE_AFTER_MS);
  }, [loaded, text, base, version, isDirty]);

  useEffect(() => {
    if (loaded && !isDirty) removeDraft(loaded.vault, loaded.path);
  }, [loaded, isDirty]);

  // Another tab that saves the same note deletes its draft, which may be this one's.
  useEffect(() => {
    if (!loaded) return;
    function writeAgain(event: StorageEvent) {
      if (loaded && isDraftRemoval(event, loaded.vault, loaded.path)) write.current();
    }
    window.addEventListener("storage", writeAgain);
    return () => window.removeEventListener("storage", writeAgain);
  }, [loaded]);

  useEffect(() => {
    function writeWhenHidden() {
      if (document.visibilityState === "hidden") write.current();
    }
    const writeNow = () => void write.current();
    document.addEventListener("visibilitychange", writeWhenHidden);
    window.addEventListener("pagehide", writeNow);
    return () => {
      document.removeEventListener("visibilitychange", writeWhenHidden);
      window.removeEventListener("pagehide", writeNow);
      if (timer.current !== null) window.clearTimeout(timer.current);
      timer.current = null;
      write.current();
    };
  }, []);

  const writeDraft = useCallback(() => write.current(), []);
  const discardDraft = useCallback(() => {
    discarded.current = text;
    if (loaded) removeDraft(loaded.vault, loaded.path);
  }, [loaded, text]);
  return { writeDraft, discardDraft };
}
