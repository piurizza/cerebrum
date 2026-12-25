import { type FormEvent, useEffect, useRef, useState } from "react";
import { ApiError, errorMessage, moveFolder } from "../../api/client";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { useHomeNote } from "../../hooks/useHomeNote";
import type { VaultRef } from "../../lib/vaultRef";
import { vaultFolders } from "../../lib/vaultSettings";
import type { MovedFolder } from "../../types/note";

interface RenameFolderDialogProps {
  vault: VaultRef;
  folder: string;
  /** How many notes are in it, folders in it included. */
  noteCount: number;
  /** The note on screen is in it and has unsaved text. */
  isEditing: boolean;
  /** Loads the notes again. The dialog closes, unless there is something to say. */
  onMoved: (result: MovedFolder) => Promise<void>;
  onClose: () => void;
}

const clean = (path: string) => path.trim().replace(/^\/+|\/+$/g, "");

/** Renames a folder, or moves it: the field holds its whole path. */
export function RenameFolderDialog({
  vault,
  folder,
  noteCount,
  isEditing,
  onMoved,
  onClose,
}: RenameFolderDialogProps) {
  const modalRef = useRef<HTMLDivElement>(null);
  const isTopmost = useFocusTrap(modalRef, true);
  const [path, setPath] = useState(folder);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The path of a folder that is there already.
  const [existing, setExisting] = useState<string | null>(null);
  const [failed, setFailed] = useState<string[]>([]);

  const { dailyNoteFolder, templatesFolder } = vaultFolders(vault);
  const isIn = (inner: string) => inner === folder || inner.startsWith(`${folder}/`);
  const settings = [
    ["Daily note folder", dailyNoteFolder],
    ["Templates folder", templatesFolder],
    ["Home note", useHomeNote()],
  ].filter(([, inner]) => isIn(inner));
  const unchanged = clean(path) === "" || clean(path) === folder;
  const intoExisting = existing !== null && existing === clean(path);

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && isTopmost && !busy) onClose();
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onClose, isTopmost, busy]);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (busy || unchanged || isEditing) return;
    setBusy(true);
    setError(null);
    try {
      const result = await moveFolder(vault, folder, clean(path), intoExisting);
      await onMoved(result);
      if (result.failed.length > 0) setFailed(result.failed);
      else onClose();
    } catch (err) {
      setError(errorMessage(err));
      if (err instanceof ApiError && err.status === 409) setExisting(clean(path));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modal-overlay">
      <button
        type="button"
        className="modal-backdrop"
        aria-label="Close dialog"
        disabled={busy}
        onClick={onClose}
      />
      <div
        ref={modalRef}
        className="modal"
        role="dialog"
        aria-modal="true"
        aria-label="Rename folder"
      >
        <h2 className="modal-title">Rename folder</h2>
        {failed.length > 0 ? (
          <>
            <p role="alert">The folder is moved, but these notes had to stay:</p>
            <ul>
              {failed.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
            <div className="modal-actions">
              <button type="button" className="btn" onClick={onClose}>
                Close
              </button>
            </div>
          </>
        ) : (
          <form onSubmit={handleSubmit}>
            <p>
              {noteCount === 1 ? "Its note moves" : `Its ${noteCount} notes move`}{" "}
              along, and links to them are updated. Links to files that aren't notes
              stay as they are.
              {noteCount > 100 && " With this many notes it can take minutes."}
            </p>
            <label className="rename-field">
              Path
              <input
                className="text-field"
                type="text"
                value={path}
                autoCapitalize="none"
                autoCorrect="off"
                spellCheck={false}
                disabled={busy}
                onChange={(event) => setPath(event.target.value)}
              />
            </label>
            {isEditing && (
              <p role="status">
                Save the note you are editing first. It is in this folder.
              </p>
            )}
            {settings.map(([name]) => (
              <p key={name} role="status">
                This is where the vault's <strong>{name}</strong> is. Change it too, in
                Settings, Preferences.
              </p>
            ))}
            <div className="modal-actions">
              <button
                type="submit"
                className="btn btn-primary"
                disabled={busy || unchanged || isEditing}
              >
                {busy ? "Moving..." : intoExisting ? "Move into it" : "Rename"}
              </button>
              <button type="button" className="btn" onClick={onClose} disabled={busy}>
                Cancel
              </button>
            </div>
            {error && (
              <p className="error-text rename-error" role="alert">
                {error}
              </p>
            )}
          </form>
        )}
      </div>
    </div>
  );
}
