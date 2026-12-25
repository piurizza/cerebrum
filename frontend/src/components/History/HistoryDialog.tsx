import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ApiError,
  errorMessage,
  getNoteHistory,
  getNoteVersion,
  restoreNoteVersion,
} from "../../api/client";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { formatTimestamp } from "../../lib/formatDate";
import { type DiffLine, lineDiff } from "../../lib/lineDiff";
import type { VaultRef } from "../../lib/vaultRef";
import type { Note, NoteVersion } from "../../types/note";

interface HistoryDialogProps {
  vault: VaultRef;
  path: string;
  /** The note as last loaded or saved, which a version is compared with. */
  content: string;
  /** Its version, null for one loaded before notes had versions. */
  baseVersion: string | null;
  /** Unsaved edits, which a restore would leave out of date. */
  isDirty: boolean;
  isOffline: boolean;
  onRestored: (note: Note) => void;
  onClose: () => void;
}

const ACTIONS: Record<string, string> = {
  create: "Created",
  edit: "Edited",
  delete: "Deleted",
  restore: "Restored",
  relink: "Links updated, as another note moved",
  start: "The oldest version kept",
  "task-add": "Task added",
  "task-done": "Task ticked",
  "task-undone": "Task unticked",
};

const CHANNELS: Record<string, string> = {
  mcp: "through an assistant",
  api: "through the API",
};

const SIGNS: Record<DiffLine["kind"], string> = {
  same: " ",
  removed: "−",
  added: "+",
  gap: "…",
};

function describeAction(version: NoteVersion): string {
  if (version.moved_from !== null) return `Moved from ${version.moved_from}`;
  if (version.moved_to !== null) return `Moved to ${version.moved_to}`;
  return ACTIONS[version.action] ?? version.action;
}

function describeAuthor(version: NoteVersion): string | null {
  if (version.action === "start") return null;
  if (version.username === null) return "outside Cerebrum";
  return [version.username, CHANNELS[version.channel]].filter(Boolean).join(" ");
}

// The server dates every save, so this line always differs and says nothing.
function withoutUpdated(content: string): string {
  return content.replace(/^(---\n(?:(?!---\n).*\n)*?)updated:.*\n/, "$1");
}

/** The versions of a note, what each differs in from the note now, and a
 * button that saves one again. */
export function HistoryDialog({
  vault,
  path,
  content,
  baseVersion,
  isDirty,
  isOffline,
  onRestored,
  onClose,
}: HistoryDialogProps) {
  const modalRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const isTopmost = useFocusTrap(modalRef, true);
  const [versions, setVersions] = useState<NoteVersion[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState<string | null>(null);
  const [selected, setSelected] = useState<NoteVersion | null>(null);
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [restoring, setRestoring] = useState(false);
  // The last version clicked and whether the dialog is open, for an answer
  // that comes late.
  const wanted = useRef<NoteVersion | null>(null);
  const isOpen = useRef(true);

  const load = useCallback(
    async (from: string | null) => {
      setLoading(true);
      try {
        const page = await getNoteHistory(vault, path, from);
        if (!isOpen.current) return;
        setVersions((shown) =>
          from === null ? page.versions : [...shown, ...page.versions],
        );
        setCursor(page.next_cursor);
        setListError(null);
      } catch (err) {
        if (isOpen.current) setListError(errorMessage(err));
      }
      if (isOpen.current) setLoading(false);
    },
    [vault, path],
  );

  useEffect(() => {
    isOpen.current = true;
    void load(null);
    return () => {
      isOpen.current = false;
    };
  }, [load]);

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && isTopmost && !restoring) onClose();
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onClose, isTopmost, restoring]);

  async function select(version: NoteVersion) {
    wanted.current = version;
    setSelected(version);
    setText(null);
    setError(null);
    if (version.deleted) return;
    try {
      const answer = await getNoteVersion(vault, version);
      if (isOpen.current && wanted.current === version) setText(answer.content);
    } catch (err) {
      if (isOpen.current && wanted.current === version) setError(errorMessage(err));
    }
  }

  async function restore(version: NoteVersion) {
    setRestoring(true);
    setError(null);
    try {
      const note = await restoreNoteVersion(vault, path, version, baseVersion);
      // Another note may be open by now.
      if (isOpen.current) onRestored(note);
    } catch (err) {
      if (!isOpen.current) return;
      setError(
        err instanceof ApiError && err.status === 412
          ? "The note was changed somewhere else since you opened it. Open it again first."
          : errorMessage(err),
      );
      setRestoring(false);
    }
  }

  // Undefined until there is a text, null when it can't be compared.
  const diff = useMemo(
    () =>
      text === null
        ? undefined
        : lineDiff(withoutUpdated(content), withoutUpdated(text)),
    [content, text],
  );

  // After the last page there is no button left to keep the focus.
  const listed = useRef(0);
  useEffect(() => {
    if (listed.current > 0 && document.activeElement === document.body) {
      listRef.current?.querySelectorAll("button")[listed.current]?.focus();
    }
    listed.current = versions.length;
  }, [versions]);

  return (
    <div className="modal-overlay">
      <button
        type="button"
        className="modal-backdrop"
        aria-label="Close dialog"
        onClick={onClose}
        disabled={restoring}
      />
      <div
        ref={modalRef}
        className="modal history-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="History"
      >
        <h2 className="modal-title">History</h2>
        <div className="history-columns">
          <div className="history-list">
            {!loading && listError === null && versions.length === 0 && (
              <p className="empty-hint">No versions yet.</p>
            )}
            <ul ref={listRef}>
              {versions.map((version) => (
                <li key={`${version.id} ${version.path}`}>
                  <button
                    type="button"
                    className="history-version"
                    aria-pressed={selected === version}
                    onClick={() => void select(version)}
                    disabled={restoring}
                  >
                    <span>{formatTimestamp(version.at)}</span>
                    <span className="history-version-about">
                      {[describeAction(version), describeAuthor(version)]
                        .filter(Boolean)
                        .join(", ")}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
            {loading && <p className="loading-indicator">Loading...</p>}
            {listError !== null && (
              <p className="error-text" role="alert">
                {listError}
              </p>
            )}
            {(listError !== null || cursor !== null) && (
              // Not `disabled` while loading, which would drop the focus.
              <button
                type="button"
                className="btn btn-sm"
                aria-disabled={loading}
                onClick={() => {
                  if (!loading) void load(versions.length === 0 ? null : cursor);
                }}
              >
                {listError !== null ? "Retry" : "Show older"}
              </button>
            )}
          </div>
          <section className="history-text" aria-label="The version selected">
            {selected === null && (
              <p className="empty-hint">
                Select a version to see how it differs from the note now.
              </p>
            )}
            {selected?.deleted && (
              <p className="empty-hint">
                {selected.moved_to === null
                  ? "The note was deleted here, so it has no text."
                  : `The note was moved to ${selected.moved_to} here, so it has no text at this path.`}
              </p>
            )}
            <div role="status">
              {selected?.deleted === false && text === null && error === null && (
                <p className="loading-indicator">Loading...</p>
              )}
            </div>
            {diff === null && (
              <p className="empty-hint">
                Too much differs from the note now to compare the two.
              </p>
            )}
            {diff?.length === 0 && (
              <p className="empty-hint">The same text as the note now.</p>
            )}
            {diff != null && diff.length > 0 && (
              <>
                <p className="empty-hint">
                  Lines with + come back with this version, lines with − go.
                </p>
                <pre className="diff">
                  {diff.map((line, index) => (
                    // The lines of one diff never change places.
                    // biome-ignore lint/suspicious/noArrayIndexKey: see above
                    <div key={index} className={`diff-line diff-${line.kind}`}>
                      <span className="diff-sign">{SIGNS[line.kind]}</span>
                      <span>{line.text}</span>
                    </div>
                  ))}
                </pre>
              </>
            )}
          </section>
        </div>
        {error !== null && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        {isDirty && (
          <p className="empty-hint">Save your changes before you restore a version.</p>
        )}
        <div className="modal-actions">
          {selected !== null && (
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => void restore(selected)}
              disabled={
                restoring ||
                isDirty ||
                isOffline ||
                diff === undefined ||
                diff?.length === 0
              }
            >
              {restoring ? "Restoring..." : "Restore this version"}
            </button>
          )}
          <button type="button" className="btn" onClick={onClose} disabled={restoring}>
            Close
          </button>
        </div>
      </div>
    </div>
  );
}
