import { useCallback, useEffect, useId, useRef, useState } from "react";
import {
  ApiError,
  errorMessage,
  getDeletedNotes,
  getTrash,
  purgeNote,
  restoreNote,
  restoreNoteVersion,
} from "../../api/client";
import { useRefreshNotesIfLoaded } from "../../context/NotesContext";
import { formatTimestamp } from "../../lib/formatDate";
import { vaultRefOf } from "../../lib/vaultRef";
import type {
  DeletedNote,
  DeletedNotes,
  TrashedNote,
  TrashedNotes,
} from "../../types/note";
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
  // The notes that only the history still has, where one is kept.
  const [gone, setGone] = useState<DeletedNotes | null>(null);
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
      if (vault.history) {
        const older = await getDeletedNotes(ref, MOST_LISTED);
        if (request !== newestLoad.current) return;
        setGone(older);
      }
      setError(null);
    } catch (err) {
      if (request === newestLoad.current) setError(errorMessage(err));
    }
  }, [ref, vault.history]);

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

  // `path` is what its row in a list goes by, `name` where the note goes.
  async function restore(path: string, name: string, send: () => Promise<unknown>) {
    setBusy(true);
    setNotice(null);
    setRefusal(null);
    try {
      await send();
      setNotice(`Restored ${name}.`);
      void refreshNotes();
    } catch (err) {
      setRefusal({ path, why: errorMessage(err) });
    }
    await load();
    setBusy(false);
    setActed(path);
  }

  function restoreFromHistory(note: DeletedNote) {
    return restore(note.path, note.path, () =>
      restoreNoteVersion(ref, note.path, { id: note.version, path: note.path }, null),
    );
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
          {summary(trash, vault.history)}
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
                onClick={() =>
                  void restore(note.path, note.original_path, () =>
                    restoreNote(ref, note.path),
                  )
                }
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
      {gone !== null && gone.notes.length > 0 && (
        <>
          <p className="empty-hint">
            Only in the history: the last text of these can be restored, not their
            images. A note renamed by another program is here under its old path.
            {gone.total > gone.notes.length &&
              ` Showing the last ${gone.notes.length} of ${gone.total}.`}
          </p>
          <ul className="settings-list" aria-label="Only in the history">
            {gone.notes.map((note) => (
              <li key={note.path} className="settings-list-item">
                <div className="settings-list-item-main">
                  <span className="settings-list-item-name">{note.path}</span>
                </div>
                <div className="settings-list-item-meta">
                  <span>
                    Deleted {formatTimestamp(note.deleted_at)}
                    {note.username !== null && ` by ${note.username}`}
                  </span>
                </div>
                {refusal?.path === note.path && (
                  <p className="error-text settings-list-item-error" role="alert">
                    Could not restore {note.path}: {refusal.why}
                  </p>
                )}
                <button
                  type="button"
                  className="btn btn-sm"
                  aria-label={`Restore the text of ${note.path}`}
                  disabled={busy}
                  onClick={() => void restoreFromHistory(note)}
                >
                  Restore text
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
      {purging !== null && (
        <ConfirmDialog
          title="Delete for good"
          message={
            vault.history
              ? `Delete "${purging.original_path}" and its images for good? The versions of its text stay in the history until they are too old to keep. Its images can't be brought back.`
              : `Delete "${purging.original_path}" and its images for good? This can't be undone.`
          }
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

function summary(
  { total, notes, retention_days: days }: TrashedNotes,
  history: boolean,
): string {
  const kept =
    days === 0
      ? history
        ? "The trash is off: a deleted note keeps only its text, in the history."
        : "The trash is off: deleting a note is final."
      : `A deleted note is kept for ${days} ${days === 1 ? "day" : "days"}.`;
  if (total === 0)
    return `${history ? "The trash is empty." : "No deleted notes."} ${kept}`;
  if (total > notes.length) {
    return `${kept} Showing the last ${notes.length} of ${total}.`;
  }
  return kept;
}
