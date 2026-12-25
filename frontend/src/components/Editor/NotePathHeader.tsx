import { type FormEvent, type ReactNode, useState } from "react";
import {
  deleteNote,
  errorMessage,
  getTrash,
  moveNote,
  ProposedError,
} from "../../api/client";
import { useNotes } from "../../context/NotesContext";
import { useVaultNoDirectWrite, useVaultReadOnly } from "../../hooks/useCanWrite";
import { formatTimestamp } from "../../lib/formatDate";
import type { VaultRef } from "../../lib/vaultRef";
import type { Note, Proposal } from "../../types/note";
import { FolderPickerModal } from "../FolderPicker/FolderPickerModal";

interface NotePathHeaderProps {
  /** The vault the note was opened in, which a rename or delete acts on. */
  vault: VaultRef;
  path: string;
  title: string;
  created: string | null;
  updated: string | null;
  onRenamed: (updated: Note) => void;
  onDeleted: () => void;
  /** A deletion became a proposal (`ProposedError`). */
  onProposed: (proposal: Proposal) => void;
  /** No write can be attempted right now (`!useCanEdit()`): offline (R3),
   * or a read-only vault. Disables Rename/Delete -- both are write paths a
   * cache can't safely satisfy. On a read-only vault they are hidden
   * outright instead, since that unavailability is permanent. Only the
   * default render branch's entry points are gated; a user already
   * mid-rename or mid-delete-confirm when connectivity drops is an edge
   * case this doesn't need to solve. Defaults to `false`. */
  readOnly?: boolean;
  /** A rename waits until it is saved: its answer replaces the editor's text. */
  hasUnsavedText?: boolean;
  /** Opens the note's older versions; without it they aren't kept, or not
   * for this account. */
  onShowHistory?: () => void;
  /** Rendered at the far right of the chrome row (Zen/theme toggles), after
   * a spacer that pushes it away from the de-emphasized path/action
   * cluster -- matches the confirmed visual probe's single combined chrome
   * row. Sits outside `.note-actions` so it never inherits R11's
   * de-emphasis (these are always-full-contrast controls, not secondary
   * note actions). Omitted during rename/delete-confirm, which return
   * before reaching the row that renders it. */
  actions?: ReactNode;
}

export function NotePathHeader({
  vault,
  path,
  title,
  created,
  updated,
  onRenamed,
  onDeleted,
  onProposed,
  actions,
  hasUnsavedText = false,
  readOnly = false,
  onShowHistory,
}: NotePathHeaderProps) {
  const { notes, refreshNotes } = useNotes();
  const vaultReadOnly = useVaultReadOnly();
  const noDirectWrite = useVaultNoDirectWrite();
  const [copied, setCopied] = useState(false);
  const [isRenaming, setIsRenaming] = useState(false);
  const [isPickerOpen, setIsPickerOpen] = useState(false);
  const [newPath, setNewPath] = useState(path);
  const [newTitle, setNewTitle] = useState(title);
  const [renaming, setRenaming] = useState(false);
  const [renameError, setRenameError] = useState<string | null>(null);
  const [isConfirmingDelete, setIsConfirmingDelete] = useState(false);
  // Days a deleted note is kept, `null` until known; 0 makes a delete final.
  const [keptDays, setKeptDays] = useState<number | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  async function handleCopy() {
    await navigator.clipboard.writeText(path);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1500);
  }

  function startRename() {
    setNewPath(path);
    setNewTitle(title);
    setRenameError(null);
    setIsRenaming(true);
  }

  function cancelRename() {
    setIsRenaming(false);
    setRenameError(null);
  }

  async function handleRename(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setRenameError(null);

    const target = newPath;
    const trimmedTitle = newTitle.trim();
    const pathChanged = target !== path;
    const titleChanged = trimmedTitle !== title && trimmedTitle !== "";

    if (!pathChanged && !titleChanged) {
      setIsRenaming(false);
      return;
    }
    if (pathChanged && notes.some((note) => note.path === target)) {
      setRenameError(`A note already exists at "${target}".`);
      return;
    }

    setRenaming(true);
    try {
      const updated = await moveNote(
        vault,
        path,
        target,
        titleChanged ? trimmedTitle : undefined,
      );
      setRenaming(false);
      setIsRenaming(false);
      refreshNotes();
      onRenamed(updated);
    } catch (err) {
      setRenameError(errorMessage(err));
      setRenaming(false);
    }
  }

  function startDelete() {
    setIsConfirmingDelete(true);
    // The trash isn't theirs to read.
    if (noDirectWrite) return;
    // Only for how long a deleted note is kept.
    getTrash(vault, 1).then(
      (trash) => setKeptDays(trash.retention_days),
      () => setKeptDays(null),
    );
  }

  async function handleDelete() {
    setDeleteError(null);
    setDeleting(true);
    try {
      await deleteNote(vault, path);
    } catch (err) {
      if (err instanceof ProposedError) {
        onProposed(err.proposal);
        return;
      }
      setDeleteError(errorMessage(err));
      setDeleting(false);
      return;
    }
    // Wait for the fresh list: `onDeleted` navigates to the vault's front
    // address, and a start page still holding the deleted note in its stale
    // list would send the user straight back to it.
    await refreshNotes();
    onDeleted();
  }

  if (isConfirmingDelete) {
    return (
      <div className="note-path-header delete-confirm">
        <span>
          {noDirectWrite
            ? "Propose to delete this note? It stays until someone accepts that."
            : "Delete this note?"}
          {keptDays === 0 &&
            (onShowHistory
              ? " Its images can't be brought back, its text can: in Settings, Trash."
              : " This can't be undone.")}
          {keptDays !== null &&
            keptDays > 0 &&
            ` You can restore it for ${keptDays} ${keptDays === 1 ? "day" : "days"} in Settings, Trash.`}
        </span>
        <button
          type="button"
          className="btn btn-danger"
          onClick={handleDelete}
          disabled={deleting}
        >
          {noDirectWrite ? "Propose" : deleting ? "Deleting..." : "Delete"}
        </button>
        <button
          type="button"
          className="btn"
          onClick={() => setIsConfirmingDelete(false)}
          disabled={deleting}
        >
          Cancel
        </button>
        {deleteError && (
          <p className="error-text rename-error" role="alert">
            {deleteError}
          </p>
        )}
      </div>
    );
  }

  if (isRenaming) {
    return (
      <>
        <form onSubmit={handleRename} className="rename-form">
          <div className="rename-field">
            Path
            <div className="path-picker-trigger">
              <code className="note-path">{newPath}</code>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setIsPickerOpen(true)}
              >
                Choose location
              </button>
            </div>
          </div>
          <label className="rename-field">
            Title
            <input
              type="text"
              value={newTitle}
              onChange={(event) => setNewTitle(event.target.value)}
            />
          </label>
          <button type="submit" className="btn btn-primary" disabled={renaming}>
            {/* "Confirm", not "Rename": after "Choose location" -> "Select"
                the move still has to be confirmed here, and a second button
                also labelled "Rename" read as already done. */}
            {renaming ? "Saving..." : "Confirm"}
          </button>
          <button type="button" className="btn" onClick={cancelRename}>
            Cancel
          </button>
          {renameError && (
            <p className="error-text rename-error" role="alert">
              {renameError}
            </p>
          )}
        </form>
        {isPickerOpen && (
          <FolderPickerModal
            title="Move note"
            initialPath={newPath}
            confirmLabel="Select"
            onConfirm={(selected) => {
              setNewPath(selected);
              setIsPickerOpen(false);
            }}
            onCancel={() => setIsPickerOpen(false)}
          />
        )}
      </>
    );
  }

  const createdLabel = formatTimestamp(created);
  const updatedLabel = formatTimestamp(updated);

  return (
    <>
      <div className="note-path-header">
        <div className="note-actions">
          <code className="note-path">{path}</code>
          <button type="button" className="btn btn-sm" onClick={handleCopy}>
            {copied ? "Copied!" : "Copy path"}
          </button>
          {/* A rename is a move, which needs write access; a delete can
              be proposed. */}
          {!noDirectWrite && (
            <button
              type="button"
              className="btn btn-sm"
              onClick={startRename}
              // The answer replaces the text in the editor.
              disabled={readOnly || hasUnsavedText}
              title={hasUnsavedText ? "Save the note first" : undefined}
            >
              Rename
            </button>
          )}
          {onShowHistory && (
            <button
              type="button"
              className="btn btn-sm"
              onClick={onShowHistory}
              disabled={readOnly}
            >
              History
            </button>
          )}
          {!vaultReadOnly && (
            <button
              type="button"
              className="btn btn-sm btn-danger-outline"
              onClick={startDelete}
              disabled={readOnly}
            >
              Delete
            </button>
          )}
        </div>
        {actions && (
          <>
            <span className="chrome-spacer" />
            {actions}
          </>
        )}
      </div>
      {(createdLabel || updatedLabel) && (
        <p className="note-meta">
          {createdLabel && <span>Created {createdLabel}</span>}
          {createdLabel && updatedLabel && <span className="note-meta-sep">·</span>}
          {updatedLabel && <span>Updated {updatedLabel}</span>}
        </p>
      )}
    </>
  );
}
