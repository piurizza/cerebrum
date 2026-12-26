import {
  type Ref,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { createPortal } from "react-dom";
import { useLocation, useNavigate } from "react-router-dom";
import {
  ApiError,
  errorMessage,
  getNote,
  getProposals,
  NoteConflictError,
  ProposedError,
  putNote,
  type SearchAnswer,
  searchNotes,
} from "../../api/client";
import { useNotes } from "../../context/NotesContext";
import { useOffline } from "../../context/OfflineContext";
import { useTagSelection } from "../../context/TagSelectionContext";
import { useVault, useVaults } from "../../context/VaultContext";
import { useCanEdit, useCanWrite, useVaultReadOnly } from "../../hooks/useCanWrite";
import { getDailyNoteDefaultBody, getTodayNotePath } from "../../lib/dailyNote";
import { moveDrafts } from "../../lib/drafts";
import { findDuplicateTitles } from "../../lib/duplicateTitles";
import { getEditorDirty, subscribeEditorDirty } from "../../lib/editorDirty";
import { stripTemplateIdentityFields } from "../../lib/noteContent";
import { buildNoteTree, splitNotePath } from "../../lib/noteTree";
import { noteRoute, vaultRoute } from "../../lib/routes";
import {
  collectTagCounts,
  describeChips,
  hasWords,
  noteMatchesTags,
  parseQueryText,
  serializeQuery,
} from "../../lib/tagQuery";
import type { TemplateOption } from "../../lib/templates";
import {
  fillPlaceholders,
  hasRelevantTemplate,
  listTemplateOptions,
} from "../../lib/templates";
import type { VaultRef } from "../../lib/vaultRef";
import type { MovedFolder, Proposal } from "../../types/note";
import { FolderPickerModal } from "../FolderPicker/FolderPickerModal";
import { TemplatePickerModal } from "../TemplatePicker/TemplatePickerModal";
import { NoteTreeList } from "./NoteTreeList";
import { RenameFolderDialog } from "./RenameFolderDialog";
import { TagSearchBox } from "./TagSearchBox";

const SEARCH_DEBOUNCE_MS = 250;

/** What the bar at the bottom of a phone asks of the note browser. */
export interface NoteBrowserHandle {
  startNewNote: () => void;
}

export function NoteBrowser({ ref }: { ref?: Ref<NoteBrowserHandle> }) {
  const vault = useVault();
  const { refreshVaults } = useVaults();
  const { notes, error, loading, refreshNotes } = useNotes();
  const { isOffline } = useOffline();
  const canEdit = useCanEdit();
  // A read-only vault hides the create controls (permanent); offline only
  // disables them (temporary).
  const vaultReadOnly = useVaultReadOnly();
  // writeNoteAndNavigate/handleToday's canEdit guards below run after an
  // `await` (getNote(templatePath) in handleTemplateConfirm, or nothing in
  // handleToday's own case), so reading the plain `isOffline` binding
  // closes over whatever render started that async chain -- a connectivity
  // drop during the await is invisible to a guard checking a stale value
  // (review finding #2, 2026-09-07 code review). Mirrors OfflineContext's
  // own fix for the identical problem. Covers the vault turning out to be
  // read-only (vault settings landing) mid-await just the same.
  const canEditRef = useRef(canEdit);
  canEditRef.current = canEdit;
  // The vault on screen now, for the same post-`await` code: a create or
  // Today that lands after the user switched vaults must not pull them
  // back into the vault the click was in. Switching remounts this sidebar
  // (VaultShell's key), so an unmounted one counts as switched away.
  const shownVaultRef = useRef<VaultRef | undefined>(vault);
  shownVaultRef.current = vault;
  useEffect(() => {
    shownVaultRef.current = vault;
    return () => {
      shownVaultRef.current = undefined;
    };
  }, [vault]);
  function navigateIfStillIn(clickVault: VaultRef, to: string) {
    if (shownVaultRef.current === clickVault) navigate(to);
  }
  const [isPickerOpen, setIsPickerOpen] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const [todayError, setTodayError] = useState<string | null>(null);
  const [isOpeningToday, setIsOpeningToday] = useState(false);
  // One atom, not two: `path` and `options` are only ever set or cleared
  // together (there is no state where one is stale while the other is
  // current), so splitting them invites drift.
  const [pendingCreate, setPendingCreate] = useState<{
    path: string;
    options: TemplateOption[];
  } | null>(null);
  const [templateError, setTemplateError] = useState<string | null>(null);
  const [isCreatingNote, setIsCreatingNote] = useState(false);
  const canWrite = useCanWrite();
  const { pathname } = useLocation();
  const isDirty = useSyncExternalStore(subscribeEditorDirty, getEditorDirty);
  const [renamedFolder, setRenamedFolder] = useState<string | null>(null);
  const [collapsedFolders, setCollapsedFolders] = useState<Set<string>>(new Set());
  // The search box's typed text, minus the tag still being typed.
  const [queryText, setQueryText] = useState("");
  const [results, setResults] = useState<SearchAnswer | null>(null);
  const [searching, setSearching] = useState(false);
  const { chips } = useTagSelection();
  const navigate = useNavigate();

  // Tags typed but not turned into chips (`#unknown`, or one left without
  // a trailing space) filter exactly like chips do.
  const activeChips = useMemo(() => {
    const typed = parseQueryText(queryText);
    return [
      ...chips,
      ...typed.include.map((tag) => ({ tag, excluded: false })),
      ...typed.exclude.map((tag) => ({ tag, excluded: true })),
    ];
  }, [chips, queryText]);

  // Only a query with words goes to the server (a flat, ranked list); tags
  // alone filter the cached notes here, keeping the tree and working offline.
  const serverQuery = hasWords(parseQueryText(queryText).text)
    ? serializeQuery(queryText, chips)
    : "";

  useEffect(() => {
    if (!serverQuery) {
      setResults(null);
      setSearching(false);
      return;
    }
    // A response for a query that is no longer current is dropped: chips
    // change the query often, and an older response landing last would
    // otherwise replace the newer one's results.
    let current = true;
    setSearching(true);
    const handle = window.setTimeout(() => {
      searchNotes(vault, serverQuery)
        .then((found) => {
          if (current) setResults(found);
        })
        .catch(() => {
          if (current) setResults({ hits: [], corrected: null });
        })
        .finally(() => {
          if (current) setSearching(false);
        });
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      current = false;
      window.clearTimeout(handle);
    };
  }, [vault, serverQuery]);

  // Only show the disambiguating path for titles that actually collide,
  // so the common case (unique titles) stays uncluttered.
  const duplicateTitles = useMemo(
    () => findDuplicateTitles(notes, (note) => note.title),
    [notes],
  );

  const tagCounts = useMemo(() => collectTagCounts(notes, chips), [notes, chips]);

  const tagFilteredNotes = useMemo(
    () =>
      activeChips.length > 0
        ? notes.filter((note) => noteMatchesTags(note.tags, activeChips))
        : notes,
    [notes, activeChips],
  );

  const tree = useMemo(() => buildNoteTree(tagFilteredNotes), [tagFilteredNotes]);
  const searchResultNodes = useMemo(
    () => (results?.hits ?? []).map((note) => ({ type: "note" as const, note })),
    [results],
  );

  const shown = notes.find(
    (note) =>
      decodeURIComponent(noteRoute(vault, note.path)) === decodeURIComponent(pathname),
  );
  /** The note on screen moved too: go to where it is now, before the list
   * without its old path arrives. */
  async function handleFolderMoved(
    folder: string,
    { folder: to, failed }: MovedFolder,
  ) {
    moveDrafts(vault, folder, to, failed);
    if (shown?.path.startsWith(`${folder}/`) && !failed.includes(shown.path)) {
      navigateIfStillIn(vault, noteRoute(vault, to + shown.path.slice(folder.length)));
    }
    await refreshNotes();
  }

  function toggleFolder(folderPath: string) {
    setCollapsedFolders((current) => {
      const next = new Set(current);
      if (next.has(folderPath)) {
        next.delete(folderPath);
      } else {
        next.add(folderPath);
      }
      return next;
    });
  }

  function noteExistsAt(path: string): boolean {
    return notes.some((note) => note.path === path);
  }

  function noteExistsErrorText(path: string): string {
    return `A note already exists at "${path}".`;
  }

  // Shared by both create paths below: write, refresh the notes list,
  // signal success (close whichever modal is open), then navigate. Always
  // awaits refreshNotes() before navigating -- the sidebar never unmounts
  // on navigate (it's outside <Routes>), so an unawaited refresh leaves a
  // window where the in-memory notes list is still stale, the same race
  // the "Today" button (handleToday, below) already awaits refreshNotes()
  // to close. `onSuccess` runs before navigate, matching the existing
  // per-flow modal-close timing (isPickerOpen / pendingCreate), and never
  // runs on failure -- the caller's `catch` is what keeps a modal open so
  // its error prop stays visible.
  async function writeNoteAndNavigate(
    path: string,
    content: string,
    onSuccess: () => void,
  ): Promise<void> {
    // Defense in depth behind the disabled "+ New note" button, mirroring
    // NoteViewPage.handleBlockedSave: a create/template modal opened while
    // online whose Confirm is clicked after connectivity drops would
    // otherwise fire a real putNote() and surface a raw fetch error. Reads
    // the ref, not the closed-over value, so a drop during
    // handleTemplateConfirm's own `await getNote(...)` above still trips
    // this guard.
    if (!canEditRef.current) return;
    try {
      await putNote(vault, path, content, { createOnly: true });
    } catch (err) {
      const proposal = await proposedInstead(err, path);
      if (proposal === null) throw err;
      onSuccess();
      openProposal(proposal);
      return;
    }
    await refreshNotes();
    onSuccess();
    navigateIfStillIn(vault, noteRoute(vault, path));
  }

  // What came of a new note of an account that may only propose: the proposal,
  // now made or (409) made before.
  async function proposedInstead(err: unknown, path: string): Promise<Proposal | null> {
    if (err instanceof ProposedError) return err.proposal;
    if (!(err instanceof ApiError && err.status === 409)) return null;
    const { proposals } = await getProposals(vault, "open", path);
    return proposals[0] ?? null;
  }

  // Its text is written there.
  function openProposal(proposal: Proposal) {
    refreshVaults();
    navigateIfStillIn(vault, vaultRoute(vault, `/proposals/${proposal.id}`));
  }

  // If no template is relevant to this folder (R3's skip rule), this is
  // the pre-templates create flow -- R4's backward-compat floor.
  // Otherwise, hand off to TemplatePickerModal via handleTemplateConfirm
  // instead of writing here.
  async function handleCreate(path: string) {
    setCreateError(null);

    const options = listTemplateOptions(vault, notes, splitNotePath(path).folder);
    if (hasRelevantTemplate(options)) {
      setIsPickerOpen(false);
      setPendingCreate({ path, options });
      return;
    }

    if (noteExistsAt(path)) {
      setCreateError(noteExistsErrorText(path));
      return;
    }

    try {
      await writeNoteAndNavigate(path, "", () => setIsPickerOpen(false));
    } catch (err) {
      setCreateError(errorMessage(err));
    }
  }

  // `templatePath === null` means "Blank note" -- identical to
  // handleCreate's blank path above. Re-checks noteExistsAt against the
  // pending path here too, since a template selection must not bypass
  // that guard. On error the modal stays open (pendingCreate untouched)
  // so the user can retry or pick a different template -- errors
  // surface via TemplatePickerModal's own `error` prop, never
  // NoteBrowser's top-level `createError` (which would replace the
  // whole sidebar via the early `return` above).
  async function handleTemplateConfirm(templatePath: string | null) {
    if (!pendingCreate) return;
    const { path } = pendingCreate;

    if (noteExistsAt(path)) {
      setTemplateError(noteExistsErrorText(path));
      return;
    }

    setTemplateError(null);
    setIsCreatingNote(true);
    try {
      const content = templatePath
        ? fillPlaceholders(
            stripTemplateIdentityFields((await getNote(vault, templatePath)).content),
            splitNotePath(path).filename.replace(/\.md$/, ""),
          )
        : "";
      await writeNoteAndNavigate(path, content, () => setPendingCreate(null));
    } catch (err) {
      setTemplateError(errorMessage(err));
    } finally {
      setIsCreatingNote(false);
    }
  }

  function handleTemplateCancel() {
    setPendingCreate(null);
    setTemplateError(null);
  }

  // Unlike handleCreate, an existing path is success here, not an error:
  // navigate straight to it and never call putNote, so existing content
  // is never touched (R1's "never overwrite" requirement).
  async function handleToday() {
    // A single shared `now` for both calls below -- computing the path
    // and the heading from two independent `new Date()` calls could let
    // a local-midnight rollover between them produce a path and heading
    // for different days.
    const now = new Date();
    const path = getTodayNotePath(vault, now);

    if (noteExistsAt(path)) {
      navigate(noteRoute(vault, path));
      return;
    }

    // Same defense-in-depth as writeNoteAndNavigate (including reading the
    // ref, not the closed-over binding) -- but placed AFTER the cached-note
    // branch above, so an offline user can still open today's note if it
    // is already in the vault; only the create (putNote) is gated.
    if (!canEditRef.current) return;

    setTodayError(null);
    setIsOpeningToday(true);
    try {
      try {
        // Create-only: the notes list can be stale (today's note made on
        // the phone since it loaded), and the server, not the list, has
        // the last word on whether the file exists.
        await putNote(vault, path, getDailyNoteDefaultBody(vault, now), {
          createOnly: true,
        });
      } catch (err) {
        const proposal = await proposedInstead(err, path);
        if (proposal !== null) {
          openProposal(proposal);
          return;
        }
        // It exists after all: open it, as if the list had known.
        if (!(err instanceof NoteConflictError)) throw err;
      }
      // Awaited, not fire-and-forget: the button re-enables in `finally`
      // below right after this resolves, and the sidebar never unmounts
      // on navigate (it's outside <Routes>) -- without awaiting, a
      // re-click landing in the gap between "button re-enabled" and
      // "notes list actually reflects the new note" would re-run this
      // branch and overwrite whatever the user just started typing.
      await refreshNotes();
      navigateIfStillIn(vault, noteRoute(vault, path));
    } catch (err) {
      setTodayError(errorMessage(err));
    } finally {
      setIsOpeningToday(false);
    }
  }

  const canStartNew = !(loading || isOffline || error);
  function startNewNote() {
    setCreateError(null);
    setIsPickerOpen(true);
  }
  useImperativeHandle(ref, () => ({
    startNewNote: () => {
      if (canStartNew) startNewNote();
    },
  }));

  if (error) {
    return (
      <p className="error-text" role="alert">
        Failed to load notes: {error}
      </p>
    );
  }

  return (
    <nav aria-label="Notes" className="note-browser">
      {!vaultReadOnly && (
        <button
          type="button"
          className="btn btn-block"
          onClick={handleToday}
          disabled={loading || isOpeningToday || isOffline}
        >
          Today
        </button>
      )}
      {todayError && (
        <p className="error-text" role="alert">
          {todayError}
        </p>
      )}
      {!vaultReadOnly && (
        <button
          type="button"
          className="btn btn-block"
          onClick={startNewNote}
          // Same reasoning as the Today button above: `notes` starts `[]`
          // before the initial fetch settles, so opening this before then
          // would make handleCreate's listTemplateOptions() check run
          // against an empty list and silently skip the template picker
          // even when a relevant template genuinely exists.
          disabled={!canStartNew}
        >
          + New note
        </button>
      )}
      {/* Both modals vanish if the vault turns out to be read-only while
          one is open (vault settings landing after the first paint). */}
      {/* On the body: the bar at the bottom of a phone opens them while the
          drawer this is in is closed, and so inert. */}
      {createPortal(
        <>
          {isPickerOpen && !vaultReadOnly && (
            <FolderPickerModal
              title="New note"
              initialPath=""
              confirmLabel="Create"
              error={createError}
              onConfirm={handleCreate}
              onCancel={() => setIsPickerOpen(false)}
            />
          )}
          {pendingCreate && !vaultReadOnly && (
            <TemplatePickerModal
              title="Choose a template"
              options={pendingCreate.options}
              pending={isCreatingNote}
              error={templateError}
              onConfirm={handleTemplateConfirm}
              onCancel={handleTemplateCancel}
            />
          )}
        </>,
        document.body,
      )}
      <TagSearchBox counts={tagCounts} onQueryTextChange={setQueryText} />
      {results !== null ? (
        searching ? (
          <p className="loading-indicator">Searching...</p>
        ) : results.hits.length === 0 ? (
          <p className="empty-hint">No matches for "{serverQuery}".</p>
        ) : (
          <>
            {results.corrected !== null && (
              <p className="empty-hint" role="status">
                No matches for "{serverQuery}". These are for "{results.corrected}".
              </p>
            )}
            <NoteTreeList
              nodes={searchResultNodes}
              duplicateTitles={duplicateTitles}
              collapsedFolders={collapsedFolders}
              onToggleFolder={toggleFolder}
            />
          </>
        )
      ) : notes.length === 0 ? (
        <p className="empty-hint">No notes yet.</p>
      ) : tagFilteredNotes.length === 0 ? (
        <p className="empty-hint">No notes match {describeChips(activeChips)}.</p>
      ) : (
        <NoteTreeList
          nodes={tree}
          duplicateTitles={duplicateTitles}
          collapsedFolders={collapsedFolders}
          onToggleFolder={toggleFolder}
          onRenameFolder={canWrite ? setRenamedFolder : undefined}
        />
      )}
      {renamedFolder !== null && (
        <RenameFolderDialog
          vault={vault}
          folder={renamedFolder}
          noteCount={
            notes.filter((note) => note.path.startsWith(`${renamedFolder}/`)).length
          }
          isEditing={isDirty && shown?.path.startsWith(`${renamedFolder}/`) === true}
          onMoved={(result) => handleFolderMoved(renamedFolder, result)}
          onClose={() => setRenamedFolder(null)}
        />
      )}
    </nav>
  );
}
