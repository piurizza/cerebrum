import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { errorMessage, listNotes } from "../api/client";
import { NoteLookup } from "../lib/wikilinks";
import type { NoteMeta } from "../types/note";
import { useIsHiddenVaultMiss, useVault } from "./VaultContext";

interface NotesContextValue {
  notes: NoteMeta[];
  error: string | null;
  /** True until the initial `listNotes()` fetch settles (success or
   * failure). Consumers that decide "does this note already exist?"
   * from `notes` -- like the sidebar's "Today" button -- must gate on
   * this: `notes` starts as `[]`, so a decision made before the first
   * fetch settles can't distinguish "no notes yet" from "notes not
   * loaded yet", and would misclassify an existing note as absent. */
  loading: boolean;
  /** Returns the underlying fetch's promise so a caller that needs
   * `notes` to be genuinely current before proceeding -- e.g. the
   * "Today" button re-checking whether its own just-created note exists
   * -- can `await` it. Callers that don't care (the existing
   * fire-and-forget call sites) can still call it without awaiting. */
  refreshNotes: () => Promise<void>;
  /** `notes` indexed for resolving wikilinks, built once per list rather
   * than by every rendered preview (one per row on the Tasks page). */
  noteLookup: NoteLookup;
}

const NotesContext = createContext<NotesContextValue | null>(null);

/** The current vault's notes. Keyed by vault where it is mounted, so a
 * switch starts from an empty, loading list rather than showing one vault's
 * notes under another. */
export function NotesProvider({ children }: { children: ReactNode }) {
  const vault = useVault();
  const isHiddenVaultMiss = useIsHiddenVaultMiss();
  const [notes, setNotes] = useState<NoteMeta[]>([]);
  const [failure, setFailure] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const lastIssuedRequest = useRef(0);
  const lastAppliedRequest = useRef(0);

  // Applies a response only if no later-issued request has already been
  // applied. Two fetches can now overlap (a focus refresh and an explicit
  // refreshNotes() after a create), and an older response landing last
  // would otherwise roll the list back past the note just created. A
  // discarded response is never fresher than the one already applied, so
  // the "after `await refreshNotes()` the list is current" contract holds.
  const fetchNotes = useCallback(async (): Promise<void> => {
    lastIssuedRequest.current += 1;
    const request = lastIssuedRequest.current;
    const result = await listNotes(vault);
    if (request < lastAppliedRequest.current) {
      return;
    }
    lastAppliedRequest.current = request;
    setNotes(result);
    setFailure(null);
  }, [vault]);

  const refreshNotes = useCallback(async () => {
    try {
      await fetchNotes();
    } catch (err: unknown) {
      setFailure(err);
    } finally {
      setLoading(false);
    }
  }, [fetchNotes]);

  useEffect(() => {
    refreshNotes();
  }, [refreshNotes]);

  // Notes written while this window was in the background (another
  // device, an MCP client, a file edited on disk) only reach the sidebar
  // through a fresh listNotes() -- there is no push channel. A
  // long-lived window (the desktop app, an installed PWA) never reloads,
  // so refetch when it comes back to the foreground. A failed background
  // refresh keeps the last good list instead of replacing the sidebar
  // with an error: the user didn't ask for it, and a wake-from-sleep
  // focus event commonly fires before the network is back.
  useEffect(() => {
    let inFlight = false;

    function refreshInBackground() {
      if (inFlight || document.visibilityState !== "visible") {
        return;
      }
      inFlight = true;
      fetchNotes()
        .catch((err: unknown) => {
          console.warn(`Background note refresh failed: ${errorMessage(err)}`);
        })
        .finally(() => {
          inFlight = false;
        });
    }

    window.addEventListener("focus", refreshInBackground);
    document.addEventListener("visibilitychange", refreshInBackground);
    return () => {
      window.removeEventListener("focus", refreshInBackground);
      document.removeEventListener("visibilitychange", refreshInBackground);
    };
  }, [fetchNotes]);

  const noteLookup = useMemo(
    () => new NoteLookup(notes.map((note) => note.path)),
    [notes],
  );

  // The main vault hidden from this account (KTD15) is no error: it reads
  // as still loading until the vault list moves the page.
  const hidden = failure !== null && isHiddenVaultMiss(failure);
  const error = failure === null || hidden ? null : errorMessage(failure);

  return (
    <NotesContext.Provider
      value={{ notes, error, loading: loading || hidden, refreshNotes, noteLookup }}
    >
      {children}
    </NotesContext.Provider>
  );
}

/** The vault's notes as a wikilink lookup, or one with no notes outside a
 * `NotesProvider` -- for components that only enrich their output with
 * the note list (the preview's wikilinks) and should still render without
 * one. */
export function useNoteLookup(): NoteLookup {
  return useContext(NotesContext)?.noteLookup ?? NO_NOTES;
}

const NO_NOTES = new NoteLookup([]);

/** Refetches the vault's notes, or does nothing outside a
 * `NotesProvider` -- for a write that may create a note (adding a task to
 * a daily note not made yet), so the sidebar lists it. */
export function useRefreshNotesIfLoaded(): () => Promise<void> {
  return useContext(NotesContext)?.refreshNotes ?? refreshNothing;
}

async function refreshNothing(): Promise<void> {}

export function useNotes(): NotesContextValue {
  const context = useContext(NotesContext);
  if (!context) {
    throw new Error("useNotes must be used within a NotesProvider");
  }
  return context;
}
