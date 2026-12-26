import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  Link,
  useBlocker,
  useNavigate,
  useParams,
  useSearchParams,
} from "react-router-dom";
import {
  ApiError,
  CachedNoteError,
  errorMessage,
  getLiveNote,
  getNote,
  getProposals,
  NoteConflictError,
  ProposedError,
  putNote,
  setTaskDone,
} from "../api/client";
import { BacklinksPanel } from "../components/Backlinks/BacklinksPanel";
import { UnsavedChangesDialog } from "../components/ConfirmDialog/UnsavedChangesDialog";
import { hasPlaceholder, withoutPlaceholders } from "../components/Editor/attachFiles";
import { MarkdownEditor } from "../components/Editor/MarkdownEditor";
import { MarkdownPreview, type TaskToggle } from "../components/Editor/MarkdownPreview";
import { NotePathHeader } from "../components/Editor/NotePathHeader";
import {
  SaveConflictDialog,
  UnsavedTextPanel,
} from "../components/Editor/SaveConflictDialog";
import { HistoryDialog } from "../components/History/HistoryDialog";
import { ReadLogNotice } from "../components/ReadLogNotice";
import { useOffline } from "../context/OfflineContext";
import { useIsHiddenVaultMiss, useVault, useVaults } from "../context/VaultContext";
import { useZenMode } from "../context/ZenModeContext";
import {
  useCanEdit,
  useCanWrite,
  useVaultNoDirectWrite,
  useVaultProposesOnly,
  useVaultReadOnly,
} from "../hooks/useCanWrite";
import { useChangedElsewhere } from "../hooks/useChangedElsewhere";
import { useDraft } from "../hooks/useDraft";
import { MOBILE_QUERY, useMediaQuery } from "../hooks/useMediaQuery";
import { localIsoDate } from "../lib/dailyNote";
import { loadDraft, removeDraft, restoreDraft } from "../lib/drafts";
import { setEditorDirty } from "../lib/editorDirty";
import { formatTimestamp } from "../lib/formatDate";
import { mergeNote } from "../lib/mergeNote";
import {
  frontmatterLineCount,
  hasMainHeading,
  stripFrontmatter,
} from "../lib/noteContent";
import { noteRoute, vaultRoute } from "../lib/routes";
import { isTaskChangedError, TASK_CHANGED_MESSAGE, taskOnLine } from "../lib/tasks";
import { currentVaultInfo, type VaultRef } from "../lib/vaultRef";
import type { Note, Proposal } from "../types/note";

type ViewMode = "edit" | "preview";

// The note that a proposal was made from, when not the one loaded.
type MadeFrom = { content: string; version: string | undefined };

// "conflict" means the save was refused and the conflict dialog is open.
type SaveOutcome = "saved" | "conflict";

// The merge needs the file as it is now, and only a cached copy came back.
const OFFLINE_SAVE_MESSAGE = "Offline -- your changes aren't saved yet.";

function saveErrorMessage(err: unknown): string {
  return err instanceof CachedNoteError ? OFFLINE_SAVE_MESSAGE : errorMessage(err);
}

// A tick writes the file, so it would be refused against unsaved edits or,
// worse, leave them out of date: the buffer must be saved first.
const SAVE_FIRST_HINT = "Save first to tick tasks here.";

const TASK_MOVED_MESSAGE =
  "This task has moved since the list was loaded, so the note opens at the top.";

// How long a task opened from the list stays highlighted.
const HIGHLIGHT_MS = 2000;

/** The `?line=N` a task opens its note at, or null. */
function openLine(value: string | null): number | null {
  return value !== null && /^[1-9]\d*$/.test(value) ? Number(value) : null;
}

// Best-effort platform detection for the shortcut hint (R6) --
// `navigator.platform` is deprecated but still universally supported;
// worst case a non-Mac user briefly sees "⌘" instead of "Ctrl", which is
// cosmetic only, since the keydown handler above already accepts both.
const isMac =
  typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);

export function NoteViewPage() {
  const params = useParams();
  const path = params["*"] ?? "";
  const currentVault = useVault();
  const isHiddenVaultMiss = useIsHiddenVaultMiss();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const lineToOpen = openLine(searchParams.get("line"));
  const [content, setContent] = useState("");
  // The note as last loaded or saved, and its version: the base of the
  // three-way merge when a save is refused because the file changed
  // elsewhere (KTD5). No version (a response cached before notes had one)
  // saves unconditionally, as before.
  const [savedContent, setSavedContent] = useState("");
  // The text as last proposed, while the note itself stays `savedContent`.
  const [proposedContent, setProposedContent] = useState<string | null>(null);
  // The account's own open proposal for this note.
  const [proposal, setProposal] = useState<Proposal | null>(null);
  const [baseVersion, setBaseVersion] = useState<string | undefined>(undefined);
  const [title, setTitle] = useState("");
  // Why the note's frontmatter can't be read, until a save repairs it.
  const [problem, setProblem] = useState<string | null>(null);
  const [created, setCreated] = useState<string | null>(null);
  const [updated, setUpdated] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [mode, setMode] = useState<ViewMode>("preview");
  const [uploads, setUploads] = useState(0);
  const countUploads = useCallback(
    (change: 1 | -1) => setUploads((count) => count + change),
    [],
  );
  // Saving or leaving the editor now would keep the placeholder. Deleting it
  // gives up the file.
  const isUploading = uploads > 0 && hasPlaceholder(content);
  const [blockerError, setBlockerError] = useState<string | null>(null);
  // Inline and persistent, not a toast: a refused save (a 403 from a
  // read-only vault, say) must stay visible until the next attempt.
  const [saveError, setSaveError] = useState<string | null>(null);
  // Holds the raw fetch failure, not a pre-formatted message -- whether to
  // show the offline-specific copy or the raw error text is decided at
  // render time from the *current* `isOffline`, not baked in when the
  // catch fires. That also keeps `isOffline` out of this effect's own
  // dependency list below, which matters: this effect should only re-run
  // when `path` changes (a new note being opened), not every time
  // connectivity flips mid-fetch -- refetching on every online/offline
  // toggle would fight the in-flight request.
  const [loadError, setLoadError] = useState<unknown>(null);
  // The note that `content` and the rest are of, once it is there.
  const [loaded, setLoaded] = useState<{ vault: VaultRef; path: string } | null>(null);
  // Text of an earlier visit that came back, and the note without it.
  const [restored, setRestored] = useState<{
    savedAt: string;
    lostFile: boolean;
    note: Note;
  } | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  // The note as it was when the save was refused, to compare with.
  const [conflictContent, setConflictContent] = useState<string | null>(null);
  const [conflictOpen, setConflictOpen] = useState(false);
  // The refused save found the note deleted, not changed.
  const [conflictDeleted, setConflictDeleted] = useState(false);
  const [conflictError, setConflictError] = useState<string | null>(null);
  // The edits a Reload took out of the editor, kept on screen to copy
  // until dismissed.
  const [isDraftDismissed, setIsDraftDismissed] = useState(false);
  const [unsavedText, setUnsavedText] = useState<string | null>(null);
  // A preview tick's outcome: the shared "this task changed" message (or
  // the open-at-line "moved" one), and any other failure.
  const [taskNotice, setTaskNotice] = useState<string | null>(null);
  const [taskError, setTaskError] = useState<string | null>(null);
  const [highlightLine, setHighlightLine] = useState<number | null>(null);
  // A ref, not state: a second click before the first tick re-renders must
  // already see it. The checkboxes aren't disabled meanwhile, which would
  // take the keyboard focus off the one just ticked.
  const ticking = useRef(false);
  // The note and line a `?line=` was last acted on, so later renders (an
  // edit, a tick) don't scroll back to it.
  const openedAt = useRef<string | null>(null);
  // The note open and the buffer as it is now, for a write's answer to
  // check once it lands: the user may have opened another note or typed
  // while it was in flight.
  const openPath = useRef(path);
  const buffer = useRef(content);
  // The vault the note was opened in (KTD9, AE4): every write -- save,
  // tick, rename, delete, image paste -- goes there, even once the user
  // has picked another vault in the switcher.
  const [vault, setVault] = useState(currentVault);
  const editorRef = useRef<HTMLDivElement>(null);
  const { isZen, toggleZen } = useZenMode();
  const isMobile = useMediaQuery(MOBILE_QUERY);
  const { isOffline } = useOffline();
  // Every edit entry point below is gated on canEdit (online and the
  // vault not read-only for the account), and the direct-write ones (task
  // ticks, image uploads) on canWrite (online and write access or more).
  // How an unavailable control looks depends on why: hidden on a vault the
  // account can't write (permanent), disabled offline (temporary).
  const canEdit = useCanEdit();
  const canWrite = useCanWrite();
  const vaultReadOnly = useVaultReadOnly();
  const noDirectWrite = useVaultNoDirectWrite();
  const proposesOnly = useVaultProposesOnly();
  const { vaults, refreshVaults } = useVaults();
  const vaultInfo = currentVaultInfo(vaults, vault);
  const hasHistory = vaultInfo?.history === true;

  useEffect(() => {
    if (!path) return;
    // Guards against a stale response overwriting a newer one: opening
    // note A (getNote(A) in flight) then quickly navigating to note B
    // before A resolves re-runs this effect for `path=B`, but A's promise
    // is still outstanding. If A later settles (e.g. it's slower under the
    // service worker's networkTimeoutSeconds fallback -- plausible exactly
    // in the flaky-connection conditions this feature targets), its
    // .then()/.catch() must not clobber the state of the now-different,
    // already-loaded note B. Mirrors AuthContext.tsx's mount-effect
    // cancellation pattern (review finding #6, 2026-08-31 code review).
    let cancelled = false;
    openPath.current = path;
    setVault(currentVault);
    setLoading(true);
    setLoadError(null);
    setLoaded(null);
    setIsDraftDismissed(false);
    setRestored(null);
    setSaveError(null);
    setHistoryOpen(false);
    setConflictOpen(false);
    setConflictDeleted(false);
    setConflictError(null);
    setTaskNotice(null);
    setTaskError(null);
    setHighlightLine(null);
    setMode("preview");
    getNote(currentVault, path)
      .then((note) => {
        if (cancelled) return;
        const draft = loadDraft(currentVault, path);
        const start =
          draft &&
          restoreDraft({ ...draft, text: withoutPlaceholders(draft.text) }, note);
        setContent(start?.text ?? note.content);
        setSavedContent(start?.base ?? note.content);
        setProposedContent(null);
        setBaseVersion((start ?? note).version ?? undefined);
        setLoaded({ vault: currentVault, path });
        if (draft && start?.text !== note.content) {
          setRestored({
            savedAt: draft.savedAt,
            lostFile: hasPlaceholder(draft.text),
            note,
          });
          setMode("edit");
        }
        setTitle(note.title);
        setProblem(note.problem ?? null);
        setCreated(note.created);
        setUpdated(note.updated);
      })
      .catch((err) => {
        if (cancelled) return;
        // No prior `.catch()` existed here -- a cache-miss offline (or
        // any other fetch failure) rejected silently, leaving `loading`
        // false but content/title/etc. at their previous stale values
        // (or blank on first load). Surface it explicitly instead.
        setLoadError(err);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [currentVault, path]);

  const isDirty = content !== (proposedContent ?? savedContent);
  const { writeDraft, discardDraft } = useDraft({
    loaded,
    text: content,
    base: savedContent,
    version: baseVersion,
    isDirty,
  });
  const changedElsewhere = useChangedElsewhere(
    vault,
    path,
    baseVersion,
    loaded !== null && !isOffline && !saving,
  );

  // biome-ignore lint/correctness/useExhaustiveDependencies: another note has another proposal.
  useEffect(() => setProposal(null), [currentVault, path, proposesOnly]);

  // Again when the note changed, as that may be because the proposal was accepted.
  // biome-ignore lint/correctness/useExhaustiveDependencies: see above.
  useEffect(() => {
    if (!proposesOnly || !path) return;
    let cancelled = false;
    getProposals(currentVault, "open", path).then(
      ({ proposals }) => {
        if (!cancelled) setProposal(proposals[0] ?? null);
      },
      // Only a notice: saving works without it.
      () => {},
    );
    return () => {
      cancelled = true;
    };
  }, [currentVault, path, proposesOnly, baseVersion, changedElsewhere]);

  useLayoutEffect(() => {
    buffer.current = content;
  }, [content]);

  // The editor's changes reach the ref at once, not on the next render, so
  // an answer landing in between still sees them.
  const handleEditorChange = useCallback((text: string) => {
    buffer.current = text;
    setContent(text);
    // Discarding would take the new text too.
    setRestored(null);
  }, []);

  // The note a write or fetch returned, for the buffer `sent` was taken
  // from. The server re-renders frontmatter on a write, so its content, not
  // the buffer's, is the new base. Anything typed since `sent` stays,
  // unsaved, with the note's own change folded in. When the two overlap,
  // nothing is adopted: the base stays where it was, so the next save is
  // refused and the conflict dialog asks, instead of that save silently
  // undoing the note's change. Returns whether the note was adopted.
  const adoptSavedNote = useCallback(
    (note: Note, sent: string): boolean => {
      let next = note.content;
      if (buffer.current !== sent) {
        const merged = mergeNote(sent, buffer.current, note.content);
        if (!merged.ok) return false;
        next = merged.text;
      }
      buffer.current = next;
      setContent(next);
      setSavedContent(note.content);
      setProposedContent(null);
      setRestored(null);
      setUpdated(note.updated);
      setBaseVersion(note.version);
      // A repaired note has its own title and date again.
      if (problem !== null) {
        setTitle(note.title);
        setCreated(note.created);
      }
      setProblem(note.problem ?? null);
      return true;
    },
    [problem],
  );

  // A note fetched again replaces the one shown, title included.
  const adoptReloadedNote = useCallback(
    (note: Note, sent: string) => {
      if (!adoptSavedNote(note, sent)) return;
      setTitle(note.title);
      setCreated(note.created);
    },
    [adoptSavedNote],
  );

  // A preview checkbox ticks or unticks its task with a line edit on the
  // server, which only a clean buffer allows (the checkboxes are disabled
  // otherwise). The note it returns becomes the base of the next save, so
  // that save isn't refused because of the tick. When the task isn't where
  // the preview put it any more, nothing is written and the note reloads.
  // An answer that lands once another note is open is dropped.
  const handleToggleTask = useCallback(
    async ({ line, text, done }: { line: number; text: string; done: boolean }) => {
      if (ticking.current || !canWrite || isDirty) return;
      ticking.current = true;
      setTaskNotice(null);
      setTaskError(null);
      const clicked = content;
      const stillOpen = () => openPath.current === path;
      try {
        const { note } = await setTaskDone(vault, {
          path,
          line,
          text,
          done,
          date: done ? localIsoDate() : null,
        });
        if (stillOpen()) adoptSavedNote(note, clicked);
      } catch (err) {
        if (!stillOpen()) return;
        if (!isTaskChangedError(err)) {
          setTaskError(errorMessage(err));
          return;
        }
        try {
          const fresh = await getLiveNote(vault, path);
          if (!stillOpen()) return;
          adoptReloadedNote(fresh, clicked);
          setTaskNotice(TASK_CHANGED_MESSAGE);
        } catch (reloadErr) {
          if (!stillOpen()) return;
          // A note that is gone shows as one that can't be opened.
          if (reloadErr instanceof ApiError && reloadErr.status === 404) {
            setLoadError(reloadErr);
          } else {
            setTaskError(saveErrorMessage(reloadErr));
          }
        }
      } finally {
        ticking.current = false;
      }
    },
    [vault, path, content, canWrite, isDirty, adoptSavedNote, adoptReloadedNote],
  );

  // Hidden without write access (the checkboxes only show their state),
  // disabled offline and while there are unsaved edits.
  const taskToggle = useMemo<TaskToggle | undefined>(
    () =>
      noDirectWrite
        ? undefined
        : {
            content,
            disabled: !canWrite || isDirty,
            hint: isDirty ? SAVE_FIRST_HINT : null,
            onToggle: handleToggleTask,
          },
    [noDirectWrite, content, canWrite, isDirty, handleToggleTask],
  );

  // Opening a task from the list (`?line=N`) lands on it in the preview,
  // but only while that file line still holds a task: one that moved opens
  // the note at the top with a notice instead of highlighting the wrong
  // line. Acted on once per note and line.
  useEffect(() => {
    if (loading || loadError || lineToOpen === null || mode !== "preview") return;
    const key = `${path}\n${lineToOpen}`;
    if (openedAt.current === key) return;
    openedAt.current = key;
    if (taskOnLine(content, lineToOpen) === null) {
      setTaskNotice(TASK_MOVED_MESSAGE);
      return;
    }
    setHighlightLine(lineToOpen);
  }, [loading, loadError, lineToOpen, mode, path, content]);

  useEffect(() => {
    if (highlightLine === null) return;
    editorRef.current
      ?.querySelector(`[data-source-line="${highlightLine}"]`)
      ?.scrollIntoView({ block: "center" });
    const timer = window.setTimeout(() => setHighlightLine(null), HIGHLIGHT_MS);
    return () => window.clearTimeout(timer);
  }, [highlightLine]);

  // The change waits as a proposal: the editor keeps the text, and a further
  // save replaces it.
  const adoptProposal = useCallback(
    (made: Proposal, sent: string, proposed: string, madeFrom: MadeFrom | null) => {
      setProposal(made);
      setRestored(null);
      refreshVaults();
      // Anything typed meanwhile is put on top of what was proposed. Where that
      // can't be, the next save finds the newer note again.
      const next = mergeNote(sent, buffer.current, proposed);
      if (!next.ok) {
        setProposedContent(sent);
        return;
      }
      buffer.current = next.text;
      setContent(next.text);
      setProposedContent(proposed);
      if (madeFrom !== null) {
        setSavedContent(madeFrom.content);
        setBaseVersion(madeFrom.version);
      }
    },
    [refreshVaults],
  );

  // Every save from the editor goes through here (R16): it names the
  // version the buffer started from, so a file changed elsewhere since is
  // refused rather than overwritten. A refused save is merged with the file
  // as it is now and saved once more; when the changes overlap, or that
  // second save is refused too, the conflict dialog takes over; a note
  // deleted elsewhere can't be merged with, so it asks at once. Throws on
  // any other failure, for the caller to report. Anything typed while the
  // save is in flight stays, unsaved (adoptSavedNote).
  const handleSave = useCallback(async (): Promise<SaveOutcome> => {
    setSaving(true);
    const sent = content;
    // The newer note that the text was merged with, if any.
    let mergedWith: Note | null = null;
    let proposedText = sent;
    try {
      let note: Note;
      try {
        note = await putNote(vault, path, sent, { baseVersion });
      } catch (err) {
        if (!(err instanceof NoteConflictError)) throw err;
        let fresh: Note;
        try {
          // Rejects with CachedNoteError when only the offline cache
          // answers: merging against a copy older than the file would only
          // be refused again, so the buffer stays dirty instead.
          fresh = await getLiveNote(vault, path);
        } catch (fetchErr) {
          if (!(fetchErr instanceof ApiError && fetchErr.status === 404))
            throw fetchErr;
          setConflictDeleted(true);
          setConflictOpen(true);
          return "conflict";
        }
        const merged = mergeNote(savedContent, sent, fresh.content);
        if (!merged.ok) {
          setConflictDeleted(false);
          setConflictContent(fresh.content);
          setConflictOpen(true);
          return "conflict";
        }
        mergedWith = fresh;
        proposedText = merged.text;
        try {
          note = await putNote(vault, path, merged.text, {
            baseVersion: fresh.version,
          });
        } catch (retryErr) {
          // Changed yet again: one automatic merge only, then ask.
          if (!(retryErr instanceof NoteConflictError)) throw retryErr;
          setConflictDeleted(false);
          // Not `fresh`, which is what it no longer is.
          setConflictContent(null);
          setConflictOpen(true);
          return "conflict";
        }
      }
      adoptSavedNote(note, sent);
      return "saved";
    } catch (err) {
      if (!(err instanceof ProposedError)) throw err;
      adoptProposal(err.proposal, sent, proposedText, mergedWith);
      return "saved";
    } finally {
      setSaving(false);
    }
  }, [vault, path, content, savedContent, baseVersion, adoptSavedNote, adoptProposal]);

  // The Save button's and Cmd+S's entry point: unlike handleSave (which
  // handleBlockedSave needs to throw), reports a failure inline.
  const handleSaveWithError = useCallback(async () => {
    setSaveError(null);
    try {
      await handleSave();
    } catch (err) {
      setSaveError(saveErrorMessage(err));
    }
  }, [handleSave]);

  // Reload: the note as it is now replaces the buffer, whose text moves to
  // the copy panel instead of being lost.
  const handleConflictReload = useCallback(async () => {
    setConflictError(null);
    setSaving(true);
    try {
      const fresh = await getLiveNote(vault, path);
      // All of the buffer, so all of it is replaced.
      const replaced = buffer.current;
      setUnsavedText(replaced);
      adoptReloadedNote(fresh, replaced);
      setSaveError(null);
      setConflictOpen(false);
    } catch (err) {
      setConflictError(saveErrorMessage(err));
    } finally {
      setSaving(false);
    }
  }, [vault, path, adoptReloadedNote]);

  // Keep mine: unconditional on purpose, the user chose to overwrite (or,
  // for a note deleted elsewhere, to save it again).
  const handleConflictKeepMine = useCallback(async () => {
    setConflictError(null);
    setSaving(true);
    let live: MadeFrom | null = null;
    try {
      // A proposal is made from the note as it is now, and so is the next one.
      if (proposesOnly) {
        live = conflictDeleted
          ? { content: "", version: undefined }
          : await getLiveNote(vault, path);
      }
      adoptSavedNote(
        await putNote(
          vault,
          path,
          content,
          ...(live === null ? [] : [{ baseVersion: live.version }]),
        ),
        content,
      );
      setSaveError(null);
      setConflictOpen(false);
    } catch (err) {
      if (err instanceof ProposedError) {
        adoptProposal(err.proposal, content, content, live);
        setConflictOpen(false);
      } else {
        setConflictError(saveErrorMessage(err));
      }
    } finally {
      setSaving(false);
    }
  }, [
    vault,
    path,
    content,
    proposesOnly,
    conflictDeleted,
    adoptSavedNote,
    adoptProposal,
  ]);

  /** The note as it was found instead of the text that came back. */
  function handleDiscardRestored() {
    if (restored === null) return;
    const { note } = restored;
    buffer.current = note.content;
    setContent(note.content);
    setSavedContent(note.content);
    setProposedContent(null);
    setBaseVersion(note.version ?? undefined);
    setRestored(null);
    setMode("preview");
  }

  // Only with nothing unsaved, so nothing is replaced but the older note.
  async function handleShowNewer() {
    setSaveError(null);
    const stillOpen = () => openPath.current === path;
    try {
      const fresh = await getLiveNote(vault, path);
      if (stillOpen()) adoptReloadedNote(fresh, content);
    } catch (err) {
      if (stillOpen()) setSaveError(saveErrorMessage(err));
    }
  }

  function handleConflictCancel() {
    setConflictError(null);
    setConflictOpen(false);
  }

  // Warns on tab close/refresh (R2) -- browsers only allow a native,
  // unstyled confirmation here, no custom Save/Discard/Cancel UI is
  // possible (KTD3), unlike the router-navigation case below.
  useEffect(() => {
    function handleBeforeUnload(event: BeforeUnloadEvent) {
      if (!isDirty) return;
      event.preventDefault();
    }
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [isDirty]);

  // Mirror the dirty state into the module-scoped flag ReloadPrompt reads,
  // so a service-worker update can't reload the page over an unsaved
  // buffer (U8 / R15). Clear it when this page unmounts.
  useEffect(() => {
    setEditorDirty(isDirty);
    return () => setEditorDirty(false);
  }, [isDirty]);

  // Intercepts every router-mediated navigation away from a dirty note --
  // sidebar clicks, note-to-note links, graph node clicks, browser
  // back/forward -- regardless of which component triggered it, since
  // useBlocker fires on any attempted route change while this component
  // is mounted (KTD2). Requires the data router migration (KTD1).
  // Where nothing can be saved, offline for one, there is no question to ask: the
  // text waits in the browser for the next time.
  const blocker = useBlocker(() => isDirty && (canEdit || !writeDraft()));

  const handleBlockedSave = useCallback(async () => {
    // Mirrors the Cmd+S keydown handler's `if (saving || isOffline) return;`
    // guard below -- this was the one write entry point in the component
    // never gated on isOffline (review finding #8, 2026-08-31 code
    // review), so clicking Save in this dialog while offline still
    // attempted a real putNote() and surfaced a raw fetch-failure message
    // instead of the app's established offline messaging. The dialog's own
    // Save button is now also disabled via the isOffline prop below; this
    // is defense in depth for any other caller of this handler. canEdit
    // also covers a read-only vault.
    if (!canEdit) return;
    if (isUploading) {
      setBlockerError("A file is still uploading. Try again in a moment.");
      return;
    }
    setBlockerError(null);
    try {
      const outcome = await handleSave();
      if (blocker.state !== "blocked") return;
      if (outcome === "saved") {
        blocker.proceed();
      } else {
        // Nothing was saved and the conflict dialog is open: stay on the
        // note, where a Reload's copy panel is visible, rather than stack
        // two dialogs over a navigation that would lose it.
        blocker.reset();
      }
    } catch (err) {
      // handleSave's own finally already reset `saving` -- only the
      // dialog's error state is this function's responsibility. Do NOT
      // proceed(): the edit must stay on this note until Save succeeds,
      // Discard is chosen, or Cancel is chosen (R3).
      setBlockerError(saveErrorMessage(err));
    }
  }, [handleSave, blocker, canEdit, isUploading]);

  function handleBlockedDiscard() {
    setBlockerError(null);
    discardDraft();
    if (blocker.state === "blocked") blocker.proceed();
  }

  function handleBlockedCancel() {
    setBlockerError(null);
    if (blocker.state === "blocked") blocker.reset();
  }

  // A layout effect, not a plain one: React runs plain effects a moment
  // after the page renders, so a Cmd+S pressed right after a note loads
  // could reach the previous listener, which still holds the content from
  // before the load. A layout effect swaps the listener in during the
  // same commit that shows the new content.
  useLayoutEffect(() => {
    if (!path) return;
    function handleKeyDown(event: KeyboardEvent) {
      const isSaveShortcut =
        (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "s";
      if (!isSaveShortcut) return;
      event.preventDefault();
      // A no-op offline, on a read-only vault, with nothing to save, or
      // while the conflict dialog is asking (still preventDefault'ed above,
      // so the browser's own "Save page" never opens).
      if (saving || !canEdit || !isDirty || conflictOpen || historyOpen || isUploading)
        return;
      // Route through the dialog's own Save handler while it's blocking
      // navigation, so blocker.proceed()/the dialog's error state stay in
      // sync -- the plain handleSave() never calls blocker.proceed(), so
      // saving via the shortcut while blocked would leave the dialog
      // rendered and stale, still claiming "unsaved changes" for content
      // that's already clean.
      if (blocker.state === "blocked") {
        handleBlockedSave();
      } else {
        handleSaveWithError();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [
    path,
    saving,
    canEdit,
    isDirty,
    conflictOpen,
    historyOpen,
    isUploading,
    handleSaveWithError,
    blocker.state,
    handleBlockedSave,
  ]);

  if (!path) {
    return (
      <p className="empty-hint">Select a note from the sidebar, or create a new one.</p>
    );
  }

  // The main vault hidden from this account (KTD15): no error, the vault
  // list on its way moves the page.
  if (loading || (loadError !== null && isHiddenVaultMiss(loadError))) {
    return <p className="loading-indicator">Loading...</p>;
  }

  if (loadError) {
    const isGone = loadError instanceof ApiError && loadError.status === 404;
    const draft = isGone && !isDraftDismissed ? loadDraft(currentVault, path) : null;
    return (
      <>
        <p className="error-text" role="alert">
          {isOffline ? "This note isn't available offline." : errorMessage(loadError)}
        </p>
        {draft && (
          <UnsavedTextPanel
            text={draft.text}
            intro="You had not saved this text when the note was still here. Copy what you need before dismissing it."
            onDismiss={() => {
              removeDraft(currentVault, path);
              setIsDraftDismissed(true);
            }}
          />
        )}
      </>
    );
  }

  return (
    <div className="note-view">
      {/* Before the other two dialogs, which may open over it. */}
      {historyOpen && (
        <HistoryDialog
          vault={vault}
          path={path}
          content={savedContent}
          baseVersion={baseVersion ?? null}
          isDirty={isDirty}
          isOffline={isOffline}
          onRestored={(note) => {
            adoptReloadedNote(note, savedContent);
            setHistoryOpen(false);
          }}
          onClose={() => setHistoryOpen(false)}
        />
      )}
      {blocker.state === "blocked" && (
        <UnsavedChangesDialog
          error={blockerError}
          busy={saving}
          isOffline={!canEdit}
          onSave={handleBlockedSave}
          onDiscard={handleBlockedDiscard}
          onCancel={handleBlockedCancel}
        />
      )}
      {conflictOpen && (
        <SaveConflictDialog
          deleted={conflictDeleted}
          theirs={conflictContent}
          mine={content}
          error={conflictError}
          busy={saving}
          isOffline={!canEdit}
          onReload={handleConflictReload}
          onKeepMine={handleConflictKeepMine}
          onCancel={handleConflictCancel}
        />
      )}
      <div
        className={mode === "edit" ? "note-editor is-editing" : "note-editor"}
        ref={editorRef}
      >
        <NotePathHeader
          vault={vault}
          path={path}
          title={title}
          created={created}
          updated={updated}
          onRenamed={(updatedNote) => {
            setContent(updatedNote.content);
            setSavedContent(updatedNote.content);
            // A rename rewrites the file, so its old version would refuse
            // the next save.
            setBaseVersion(updatedNote.version);
            setTitle(updatedNote.title);
            setUpdated(updatedNote.updated);
            setProblem(updatedNote.problem ?? null);
            if (updatedNote.path !== path) {
              navigate(noteRoute(vault, updatedNote.path));
            }
          }}
          onDeleted={() => navigate(vaultRoute(vault, "/"))}
          onProposed={({ id }) => {
            refreshVaults();
            navigate(vaultRoute(vault, `/proposals/${id}`));
          }}
          readOnly={!canEdit}
          hasUnsavedText={isDirty}
          onShowHistory={
            hasHistory && !noDirectWrite ? () => setHistoryOpen(true) : undefined
          }
          moreActions={
            isZen || isMobile ? [] : [{ label: "Zen mode", onSelect: toggleZen }]
          }
          actions={
            <>
              {isZen && (
                <button type="button" className="btn btn-sm" onClick={toggleZen}>
                  Exit Zen mode
                </button>
              )}
              {mode === "preview" && !vaultReadOnly && (
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  onClick={() => setMode("edit")}
                  disabled={isOffline}
                >
                  Edit
                </button>
              )}
            </>
          }
        />

        {/* Every page has a heading, for who goes from one to the next. */}
        {(mode === "edit" || !hasMainHeading(content)) && (
          <h1 className="visually-hidden">{title}</h1>
        )}

        <ReadLogNotice />
        {problem && (
          <div className="note-problem" role="status">
            <p>
              The block between the <code>---</code> lines at the top of this note can't
              be read, so its title, tags and dates are missing. Correct it in Edit and
              save.
            </p>
            <pre>{problem}</pre>
          </div>
        )}
        {proposesOnly && (
          <p className="note-notice" role="status">
            {proposal === null ? (
              "What you change here is proposed: the note stays as it is until someone accepts it."
            ) : (
              <>
                <Link to={vaultRoute(vault, `/proposals/${proposal.id}`)}>
                  Your proposal
                </Link>{" "}
                for this note is waiting.
                {proposedContent === null &&
                  " Proposing another change from here replaces it."}
              </>
            )}
          </p>
        )}
        {restored && isDirty && (
          <p className="note-notice" role="status">
            Your unsaved text from {formatTimestamp(restored.savedAt)} is back.{" "}
            {restored.lostFile &&
              "The file that was uploading isn't in it: add it again. "}
            <button
              type="button"
              className="btn btn-sm"
              onClick={handleDiscardRestored}
            >
              Discard it
            </button>
          </p>
        )}
        {changedElsewhere === "gone" && (
          <p className="note-notice" role="status">
            This note was deleted or moved somewhere else.
          </p>
        )}
        {changedElsewhere === "changed" && (
          <p className="note-notice" role="status">
            This note was changed somewhere else.{" "}
            {isDirty ? (
              "Your text is put together with it when you save."
            ) : (
              <button type="button" className="btn btn-sm" onClick={handleShowNewer}>
                Show it
              </button>
            )}
          </p>
        )}
        {taskNotice && (
          <p className="note-notice" role="status">
            {taskNotice}
          </p>
        )}
        {taskError && (
          <p className="error-text" role="alert">
            {taskError}
          </p>
        )}

        {mode === "edit" ? (
          <MarkdownEditor
            vault={vault}
            value={content}
            onChange={handleEditorChange}
            currentPath={path}
            readOnly={!canEdit}
            uploads={!noDirectWrite}
            onUploads={countUploads}
          />
        ) : (
          <MarkdownPreview
            body={stripFrontmatter(content)}
            lineOffset={frontmatterLineCount(content)}
            currentPath={path}
            tasks={taskToggle}
            highlightLine={highlightLine}
          />
        )}

        {/* Only while there is something to save: reading needs none of it. */}
        {(mode === "edit" || isDirty || proposedContent !== null || saveError) && (
          <div className="note-editor-foot">
            {saveError && (
              <p className="error-text save-error" role="alert">
                {saveError}
              </p>
            )}
            <div className="note-editor-actions">
              {/* "Saved" means nothing on a vault that can't be written; an
                edit already in flight when read-only arrives still says so. */}
              {(isDirty || !vaultReadOnly) && (
                <span className={isDirty ? "save-status is-dirty" : "save-status"}>
                  {isDirty
                    ? "Unsaved changes"
                    : proposedContent === null
                      ? "Saved"
                      : "Proposed"}
                </span>
              )}
              {!vaultReadOnly && (
                <span className="shortcut-hint">
                  <kbd>{isMac ? "⌘" : "Ctrl"}</kbd>+<kbd>S</kbd> to{" "}
                  {proposesOnly ? "propose" : "save"}
                </span>
              )}
              <span className="chrome-spacer" />
              {mode === "edit" && (
                <button
                  type="button"
                  className="btn"
                  onClick={() => setMode("preview")}
                  disabled={isUploading}
                >
                  Preview
                </button>
              )}
              {!vaultReadOnly && (mode === "edit" || isDirty) && (
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={handleSaveWithError}
                  disabled={saving || isOffline || isUploading}
                >
                  {isUploading
                    ? "Uploading..."
                    : saving
                      ? "Saving..."
                      : proposesOnly
                        ? "Propose"
                        : "Save"}
                </button>
              )}
            </div>
          </div>
        )}
        {unsavedText !== null && (
          <UnsavedTextPanel text={unsavedText} onDismiss={() => setUnsavedText(null)} />
        )}
      </div>
      <aside className="note-backlinks" aria-label="Backlinks">
        <h2>Backlinks</h2>
        <BacklinksPanel path={path} />
      </aside>
    </div>
  );
}
