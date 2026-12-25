import { type FormEvent, useEffect, useRef, useState } from "react";
import { errorMessage, renameTag } from "../api/client";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { normalizeTag, type TagCount } from "../lib/tagQuery";
import type { VaultRef } from "../lib/vaultRef";
import type { RenamedTag } from "../types/note";

interface RenameTagDialogProps {
  vault: VaultRef;
  tag: TagCount;
  /** Every tag of the vault, to say when the new one is there already. */
  tags: readonly TagCount[];
  /** Loads the notes again. The dialog closes, unless there is something to say. */
  onRenamed: (result: RenamedTag) => Promise<void>;
  onClose: () => void;
}

const inNotes = (count: number) => (count === 1 ? "1 note" : `${count} notes`);

/** Gives a tag another name in every note that has it. */
export function RenameTagDialog({
  vault,
  tag,
  tags,
  onRenamed,
  onClose,
}: RenameTagDialogProps) {
  const modalRef = useRef<HTMLDivElement>(null);
  const isTopmost = useFocusTrap(modalRef, true);
  const [name, setName] = useState(tag.tag);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [failed, setFailed] = useState<string[]>([]);

  const key = normalizeTag(name);
  const same = key === tag.key;
  const existing = same ? undefined : tags.find((other) => other.key === key);
  const hasNested = tags.some((other) => other.key.startsWith(`${tag.key}/`));

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && isTopmost && !busy) onClose();
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onClose, isTopmost, busy]);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (busy || !key || name.trim() === tag.tag) return;
    setBusy(true);
    setError(null);
    try {
      const result = await renameTag(vault, tag.key, name);
      await onRenamed(result);
      if (result.failed.length > 0) setFailed(result.failed);
      else onClose();
    } catch (err) {
      setError(errorMessage(err));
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
        aria-label="Rename tag"
      >
        <h2 className="modal-title">Rename tag</h2>
        {failed.length > 0 ? (
          <>
            <p role="alert">
              The tag is renamed, except in {inNotes(failed.length)} that could not be
              changed:
            </p>
            <ul>
              {failed.map((path) => (
                <li key={path}>{path}</li>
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
              This changes {inNotes(tag.count)}
              {hasNested && ", and renames the tags under it too"}. Boards that name the
              tag stay as they are.
            </p>
            <label className="rename-field">
              New name
              <input
                className="text-field"
                type="text"
                value={name}
                autoCapitalize="none"
                autoCorrect="off"
                spellCheck={false}
                disabled={busy}
                onChange={(event) => setName(event.target.value)}
              />
            </label>
            {existing && (
              <p role="status">
                <strong>{existing.tag}</strong> is there already, in{" "}
                {inNotes(existing.count)}. The two become one, and renaming it back does
                not separate them.
              </p>
            )}
            <div className="modal-actions">
              <button
                type="submit"
                className="btn btn-primary"
                disabled={busy || !key || name.trim() === tag.tag}
              >
                {busy ? "Renaming..." : existing ? "Merge" : "Rename"}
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
