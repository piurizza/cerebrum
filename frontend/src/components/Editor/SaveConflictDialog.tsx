import { useEffect, useMemo, useRef, useState } from "react";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { lineDiff } from "../../lib/lineDiff";
import { DiffView, withoutUpdated } from "../History/DiffView";

interface SaveConflictDialogProps {
  /** The note was deleted elsewhere rather than changed: there is nothing
   * to reload, and Keep mine saves it again. */
  deleted?: boolean;
  /** The note as it is now, to compare with. */
  theirs?: string | null;
  mine?: string;
  error?: string | null;
  busy?: boolean;
  /** Disables both choices while a write or fetch can't reach the server;
   * Cancel stays, since it touches nothing. */
  isOffline?: boolean;
  onReload: () => void;
  onKeepMine: () => void;
  onCancel: () => void;
}

/** Shown when a save was refused because the note changed elsewhere and
 * the change overlaps the unsaved edits, so no automatic merge was
 * possible (R16), or because the note was deleted elsewhere. Each choice
 * says what it throws away. Same
 * overlay/backdrop/Escape structure as `UnsavedChangesDialog`; Escape maps
 * to Cancel, which leaves the buffer as it is, unsaved. */
export function SaveConflictDialog({
  deleted = false,
  theirs = null,
  mine = "",
  error,
  busy,
  isOffline = false,
  onReload,
  onKeepMine,
  onCancel,
}: SaveConflictDialogProps) {
  const modalRef = useRef<HTMLDivElement>(null);
  const isTopmost = useFocusTrap(modalRef, true);

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      // Gated on `busy` and isTopmost for the same reasons as
      // UnsavedChangesDialog's own Escape handler.
      if (event.key === "Escape" && !busy && isTopmost) onCancel();
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onCancel, busy, isTopmost]);

  const diff = useMemo(
    () =>
      deleted || theirs === null
        ? null
        : lineDiff(withoutUpdated(theirs), withoutUpdated(mine)),
    [deleted, theirs, mine],
  );

  const title = deleted ? "This note was deleted" : "This note changed";

  return (
    <div className="modal-overlay">
      <button
        type="button"
        className="modal-backdrop"
        aria-label="Close dialog"
        onClick={onCancel}
        disabled={busy}
      />
      <div
        ref={modalRef}
        className="modal modal-conflict"
        role="dialog"
        aria-modal="true"
        aria-label={title}
      >
        <h2 className="modal-title">{title}</h2>
        {deleted ? (
          <>
            <p>
              The note was deleted somewhere else since you opened it, so your unsaved
              edits have nowhere to go.
            </p>
            <ul className="save-conflict-choices">
              <li>
                <strong>Keep mine</strong> saves your version as the note again.
              </li>
              <li>
                <strong>Cancel</strong> leaves your edits in the editor, unsaved.
              </li>
            </ul>
          </>
        ) : (
          <>
            <p>
              The note was changed somewhere else since you opened it, and those changes
              touch the same lines as your unsaved edits.
            </p>
            <ul className="save-conflict-choices">
              <li>
                <strong>Reload</strong> opens the note as it is now and discards your
                unsaved edits from the editor. Your text stays on screen to copy.
              </li>
              <li>
                <strong>Keep mine</strong> saves your version over the note and discards
                the other changes.
              </li>
            </ul>
          </>
        )}
        {diff !== null && diff.length > 0 && (
          <>
            <p className="empty-hint">
              Lines with − are in the note as it is now, lines with + in your text.
            </p>
            {/* biome-ignore lint/a11y/noNoninteractiveTabindex: scrolled by keyboard */}
            <section className="conflict-diff" aria-label="Differences" tabIndex={0}>
              <DiffView lines={diff} />
            </section>
          </>
        )}
        <div className="modal-actions">
          {!deleted && (
            <button
              type="button"
              className="btn btn-primary"
              onClick={onReload}
              disabled={busy || isOffline}
            >
              Reload
            </button>
          )}
          <button
            type="button"
            className="btn btn-danger-outline"
            onClick={onKeepMine}
            disabled={busy || isOffline}
          >
            Keep mine
          </button>
          <button type="button" className="btn" onClick={onCancel} disabled={busy}>
            Cancel
          </button>
        </div>
        {error && (
          <p className="error-text rename-error" role="alert">
            {error}
          </p>
        )}
      </div>
    </div>
  );
}

interface UnsavedTextPanelProps {
  text: string;
  intro?: string;
  onDismiss: () => void;
}

/** After a Reload, the edits it took out of the editor: read-only, so it
 * can't be mistaken for the note, and selectable or copyable whole until
 * dismissed (R16). */
export function UnsavedTextPanel({
  text,
  intro = "The note was reloaded. Copy anything you still need before dismissing this.",
  onDismiss,
}: UnsavedTextPanelProps) {
  const [copied, setCopied] = useState(false);
  const [copyFailed, setCopyFailed] = useState(false);

  // The clipboard can refuse (no permission), or be missing altogether on
  // a plain-http origin; the text is still there to select by hand.
  async function handleCopy() {
    setCopyFailed(false);
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      setCopyFailed(true);
      return;
    }
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1500);
  }

  return (
    <section className="unsaved-text">
      <h2 className="unsaved-text-title">Your unsaved text</h2>
      <p>{intro}</p>
      <textarea
        className="unsaved-text-body"
        aria-label="Your unsaved text"
        value={text}
        readOnly
        rows={8}
      />
      <div className="modal-actions">
        <button type="button" className="btn btn-sm" onClick={handleCopy}>
          {copied ? "Copied!" : "Copy"}
        </button>
        <button type="button" className="btn btn-sm" onClick={onDismiss}>
          Dismiss
        </button>
      </div>
      {copyFailed && (
        <p className="error-text" role="alert">
          Couldn't copy -- select the text above and copy it yourself.
        </p>
      )}
    </section>
  );
}
