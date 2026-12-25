import { useCallback, useEffect, useId, useRef, useState } from "react";
import {
  ApiError,
  errorMessage,
  getTrash,
  purgeNote,
  restoreNote,
} from "../../api/client";
import { useRefreshNotesIfLoaded } from "../../context/NotesContext";
import { formatTimestamp } from "../../lib/formatDate";
import { vaultRefOf } from "../../lib/vaultRef";
import type { TrashedNote, TrashedNotes } from "../../types/note";
import type { VaultInfo } from "../../types/vault";
import { ConfirmDialog } from "../ConfirmDialog/ConfirmDialog";

// The most the server lists at once.
const MOST_LISTED = 500;

/** The deleted notes of every vault the account may write to. */
export function TrashSection({ vaults }: { vaults: VaultInfo[] }) {
  const headingId = useId();
  return (
    <section className="settings-section" aria-labelledby={headingId}>
      <h2 id={headingId}>Deleted notes</h2>
      <p className="empty-hint">
        Restoring a note puts it and its images back where they were. Links to it work
        again.
      </p>
      {vaults.map((vault) => (
        <VaultTrash key={vault.name} vault={vault} titled={vaults.length > 1} />
      ))}
    </section>
  );
}

function VaultTrash({ vault, titled }: { vault: VaultInfo; titled: boolean }) {
  const ref = vaultRefOf(vault);
  const refreshNotes = useRefreshNotesIfLoaded();
  const [trash, setTrash] = useState<TrashedNotes | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Why the note at `path` could not be restored, said beside it.
  const [refusal, setRefusal] = useState<{ path: string; why: string } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [purging, setPurging] = useState<TrashedNote | null>(null);
  const [purgeError, setPurgeError] = useState<string | null>(null);
  // The note just restored or purged, once the list is loaded again.
  const [acted, setActed] = useState<string | null>(null);
  const newestLoad = useRef(0);
  const summaryRef = useRef<HTMLParagraphElement>(null);

  const load = useCallback(async () => {
    const request = ++newestLoad.current;
    try {
      const answer = await getTrash(ref, MOST_LISTED);
      if (request !== newestLoad.current) return;
      setTrash(answer);
      setError(null);
    } catch (err) {
      if (request === newestLoad.current) setError(errorMessage(err));
    }
  }, [ref]);

  useEffect(() => {
    void load();
    return () => {
      newestLoad.current++;
    };
  }, [load]);

  // The buttons of a note that has left the list took the focus with them.
  useEffect(() => {
    if (acted === null) return;
    if (document.activeElement === document.body) summaryRef.current?.focus();
    setActed(null);
  }, [acted]);

  async function restore(note: TrashedNote) {
    setBusy(true);
    setNotice(null);
    setRefusal(null);
    try {
      await restoreNote(ref, note.path);
      setNotice(`Restored ${note.original_path}.`);
      void refreshNotes();
    } catch (err) {
      setRefusal({ path: note.path, why: errorMessage(err) });
    }
    await load();
    setBusy(false);
    setActed(note.path);
  }

  async function purge(note: TrashedNote) {
    setBusy(true);
    setPurgeError(null);
    setRefusal(null);
    try {
      await purgeNote(ref, note.path);
      setNotice(`Deleted ${note.original_path} for good.`);
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 404)) {
        setPurgeError(errorMessage(err));
        setBusy(false);
        return;
      }
      setNotice(`${note.original_path} was no longer in the trash.`);
    }
    setPurging(null);
    await load();
    setBusy(false);
    setActed(note.path);
  }

  if (trash === null && error === null) return null;
  return (
    <div className="settings-subsection">
      {titled && <h3 className="settings-subsection-title">{vault.name}</h3>}
      {error !== null && (
        <div className="settings-load-error">
          <p className="error-text" role="alert">
            Could not load the deleted notes: {error}
          </p>
          <button type="button" className="btn btn-sm" onClick={() => void load()}>
            Retry
          </button>
        </div>
      )}
      <div role="status">{notice !== null && <p>{notice}</p>}</div>
      {trash !== null && (
        <p ref={summaryRef} tabIndex={-1} className="empty-hint">
          {summary(trash)}
        </p>
      )}
      {trash !== null && trash.notes.length > 0 && (
        <ul className="settings-list">
          {trash.notes.map((note) => (
            <li key={note.path} className="settings-list-item">
              <div className="settings-list-item-main">
                <span className="settings-list-item-name">{note.original_path}</span>
              </div>
              <div className="settings-list-item-meta">
                <span>Deleted {formatTimestamp(note.deleted_at)}</span>
              </div>
              {refusal?.path === note.path && (
                <p className="error-text settings-list-item-error" role="alert">
                  Could not restore {note.original_path}: {refusal.why}
                </p>
              )}
              <button
                type="button"
                className="btn btn-sm"
                aria-label={`Restore ${note.original_path}`}
                disabled={busy}
                onClick={() => void restore(note)}
              >
                Restore
              </button>
              <button
                type="button"
                className="btn btn-sm btn-danger-outline btn-next"
                aria-label={`Delete ${note.original_path} for good`}
                disabled={busy}
                onClick={() => {
                  setPurgeError(null);
                  setPurging(note);
                }}
              >
                Delete for good
              </button>
            </li>
          ))}
        </ul>
      )}
      {purging !== null && (
        <ConfirmDialog
          title="Delete for good"
          message={`Delete "${purging.original_path}" and its images for good? This can't be undone.`}
          confirmLabel="Delete for good"
          error={purgeError}
          busy={busy}
          onConfirm={() => void purge(purging)}
          onCancel={() => {
            // Open until the answer, so that a failure has a place to be shown.
            if (!busy) setPurging(null);
          }}
        />
      )}
    </div>
  );
}

function summary({ total, notes, retention_days: days }: TrashedNotes): string {
  const kept =
    days === 0
      ? "The trash is off: deleting a note is final."
      : `A deleted note is kept for ${days} ${days === 1 ? "day" : "days"}.`;
  if (total === 0) return `No deleted notes. ${kept}`;
  if (total > notes.length) {
    return `${kept} Showing the last ${notes.length} of ${total}.`;
  }
  return kept;
}
