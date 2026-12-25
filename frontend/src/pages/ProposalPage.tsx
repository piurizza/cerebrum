import {
  type FormEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { flushSync } from "react-dom";
import { Link, useBlocker, useNavigate, useParams } from "react-router-dom";
import {
  ApiError,
  acceptProposal,
  errorMessage,
  getProposal,
  rejectProposal,
  reviseProposal,
  withdrawProposal,
} from "../api/client";
import { ConfirmDialog } from "../components/ConfirmDialog/ConfirmDialog";
import { DiffView, withoutUpdated } from "../components/History/DiffView";
import { ReadLogNotice } from "../components/ReadLogNotice";
import { useAuth } from "../context/AuthContext";
import { useNotes } from "../context/NotesContext";
import { useOffline } from "../context/OfflineContext";
import { useVaults } from "../context/VaultContext";
import { useCanEdit, useCanWrite } from "../hooks/useCanWrite";
import { setEditorDirty } from "../lib/editorDirty";
import { formatTimestamp } from "../lib/formatDate";
import { lineDiff } from "../lib/lineDiff";
import { mergeNote } from "../lib/mergeNote";
import { describeKind, describeState } from "../lib/proposals";
import { noteRoute, vaultRoute } from "../lib/routes";
import type { ProposalToReview } from "../types/note";

/** What accepting would save: the proposed text, with what happened to the
 * note since folded in. `clashes` when both changed the same lines, which a
 * person has to put together. */
function textToSave(proposal: ProposalToReview): { text: string; clashes: boolean } {
  const text = proposal.text ?? "";
  const now = proposal.current_text;
  if (now === null || proposal.current_version === proposal.base_version) {
    return { text, clashes: false };
  }
  const merged = mergeNote(
    withoutUpdated(proposal.base_text ?? ""),
    withoutUpdated(text),
    withoutUpdated(now),
  );
  return merged.ok ? { text: merged.text, clashes: false } : { text, clashes: true };
}

/** Text being edited, and the proposal as it was then. */
interface Draft {
  text: string;
  from: ProposalToReview;
  /** The note or the proposal changed since, in the same lines: the text has to
   * be edited before it can be sent. */
  clashes: boolean;
}

/** The draft over the proposal as it is now: with what others changed since in
 * the note, or its author in the proposed text. */
function rebased(draft: Draft, now: ProposalToReview): Draft {
  let text = draft.text;
  let clashes = draft.clashes;
  const changes = [
    [draft.from.current_text ?? "", now.current_text],
    [draft.from.text ?? "", now.text],
  ] as const;
  for (const [before, after] of changes) {
    if (after === null || withoutUpdated(before) === withoutUpdated(after)) continue;
    const merged = mergeNote(
      withoutUpdated(before),
      withoutUpdated(text),
      withoutUpdated(after),
    );
    if (merged.ok) text = merged.text;
    else clashes = true;
  }
  return { text, from: now, clashes };
}

/** One proposed change: how it differs from the note now, and what the
 * reviewer or its author can do with it. */
export function ProposalPage() {
  const { vault, refreshVaults } = useVaults();
  const id = Number(useParams().id);
  const { username } = useAuth();
  const { isOffline } = useOffline();
  const { refreshNotes } = useNotes();
  const canWrite = useCanWrite();
  const canEdit = useCanEdit();
  const navigate = useNavigate();
  const [proposal, setProposal] = useState<ProposalToReview | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [isEditing, setIsEditing] = useState(false);
  const [isRejecting, setIsRejecting] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const newestLoad = useRef(0);
  const titleRef = useRef<HTMLHeadingElement>(null);
  const rejectRef = useRef<HTMLButtonElement>(null);
  const [confirmingWithdraw, setConfirmingWithdraw] = useState(false);

  const load = useCallback(async () => {
    const request = ++newestLoad.current;
    try {
      const answer = await getProposal(vault, id);
      if (request !== newestLoad.current) return;
      setProposal(answer);
      setDraft((current) => current && rebased(current, answer));
      setLoadError(null);
    } catch (err) {
      if (request === newestLoad.current) setLoadError(errorMessage(err));
    }
  }, [vault, id]);

  useEffect(() => {
    isSent.current = false;
    setProposal(null);
    setDraft(null);
    setIsEditing(false);
    setIsRejecting(false);
    setError(null);
    void load();
    return () => {
      newestLoad.current++;
    };
  }, [load]);

  const { text: merged, clashes } = useMemo(
    () => (proposal === null ? { text: "", clashes: false } : textToSave(proposal)),
    [proposal],
  );
  const result = draft?.text ?? merged;
  const isDirty = draft !== null && draft.text !== merged;
  // Set once the text was sent, so that leaving asks nothing.
  const isSent = useRef(false);
  const blocker = useBlocker(() => isDirty && !isSent.current);
  useEffect(() => {
    setEditorDirty(isDirty);
    if (!isDirty) return;
    const ask = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => {
      window.removeEventListener("beforeunload", ask);
      setEditorDirty(false);
    };
  }, [isDirty]);
  // Undefined while there is nothing to show, null when too much differs.
  const diff = useMemo(() => {
    if (proposal === null || proposal.state === "accepted") return undefined;
    if (proposal.state === "withdrawn") return undefined;
    const isDecided = proposal.state === "rejected";
    const before = (isDecided ? proposal.base_text : proposal.current_text) ?? "";
    const after = proposal.kind === "delete" ? "" : isDecided ? proposal.text : result;
    return lineDiff(withoutUpdated(before), withoutUpdated(after ?? ""));
  }, [proposal, result]);

  if (loadError !== null) {
    return (
      <div className="tasks-page">
        <p className="error-text" role="alert">
          {loadError}
        </p>
        <button type="button" className="btn btn-sm" onClick={() => void load()}>
          Retry
        </button>
      </div>
    );
  }
  if (proposal === null) return <p className="loading-indicator">Loading...</p>;

  const isOpen = proposal.state === "open";
  const isMine = username !== null && proposal.author === username;
  const isDeletion = proposal.kind === "delete";
  const isGone = proposal.current_version === null;
  const hasChanged =
    isOpen && !isGone && proposal.current_version !== proposal.base_version;
  const mayReview = isOpen && canWrite;
  const needsHand = draft === null ? clashes : draft.clashes;
  const isUnreadable = proposal.problem !== null;

  async function run(act: () => Promise<unknown>, done: () => void) {
    setBusy(true);
    setError(null);
    try {
      await act();
      refreshVaults();
      done();
    } catch (err) {
      setError(errorMessage(err));
      // Someone changed the note or the proposal: show it as it is now. The
      // edited text stays.
      if (err instanceof ApiError && (err.status === 412 || err.status === 409)) {
        await load();
      }
    }
    setBusy(false);
  }

  const { revision, path, current_version } = proposal;

  function accept() {
    void run(
      () =>
        acceptProposal(vault, id, {
          revision,
          version: current_version,
          text: isDeletion || result === proposal?.text ? null : result,
        }),
      () => {
        isSent.current = true;
        void refreshNotes();
        navigate(isDeletion ? vaultRoute(vault, "/proposals") : noteRoute(vault, path));
      },
    );
  }

  function reload() {
    setIsEditing(false);
    setIsRejecting(false);
    setDraft(null);
    void load();
    // The buttons went.
    titleRef.current?.focus();
  }

  function reject(event: FormEvent) {
    event.preventDefault();
    void run(() => rejectProposal(vault, id, { revision, reason }), reload);
  }

  return (
    <div className="tasks-page">
      <p>
        <Link to={vaultRoute(vault, "/proposals")}>All proposals</Link>
      </p>
      <h1 ref={titleRef} tabIndex={-1}>
        {describeKind(proposal)}: {path}
      </h1>
      <p className="empty-hint">
        Proposed by {proposal.author}, {formatTimestamp(proposal.updated_at)}.{" "}
        {describeState(proposal)}
        {proposal.decided_at !== null && `, ${formatTimestamp(proposal.decided_at)}`}.{" "}
        {!isGone && <Link to={noteRoute(vault, path)}>Open the note</Link>}
      </p>
      <ReadLogNotice />
      {proposal.reason !== null && (
        <p className="note-notice">Why it was rejected: {proposal.reason}</p>
      )}
      {isOpen && isUnreadable && (
        <p className="note-notice" role="status">
          The note can't be read, so this can't be accepted: {proposal.problem}
        </p>
      )}
      {isOpen && isGone && !isUnreadable && proposal.kind !== "create" && (
        <p className="note-notice" role="status">
          {isDeletion
            ? "The note is already gone."
            : "The note was deleted or moved since. Accepting makes it again."}
        </p>
      )}
      {hasChanged && (
        <p className="note-notice" role="status">
          {isDeletion && "The note changed since its deletion was proposed."}
          {!isDeletion &&
            (clashes
              ? "The note changed since, in the same lines. Edit the text below so that it has both changes: the lines with − are in the note now."
              : "The note changed since. Its new text is kept, with this change added.")}
        </p>
      )}
      {isOpen && draft?.clashes && (
        <div className="note-notice" role="status">
          <p>
            The note or the proposal changed in the lines that you edited. Edit your
            text again so that it has both. What it would be without your edits:
          </p>
          <pre className="unsaved-text-body">{merged}</pre>
        </div>
      )}
      {diff === null && (
        <p className="empty-hint">Too much differs to show it line by line.</p>
      )}
      {diff?.length === 0 && (
        <p className="empty-hint">
          {isGone && isOpen ? "The new note is empty." : "The note already says this."}
        </p>
      )}
      {diff != null && diff.length > 0 && <DiffView lines={diff} />}

      {isEditing && (
        <label className="proposal-text">
          The text to {mayReview ? "accept" : "propose"}
          <textarea
            className="unsaved-text-body"
            rows={20}
            spellCheck={false}
            value={result}
            // The button that opened this is gone.
            // biome-ignore lint/a11y/noAutofocus: see above
            autoFocus
            onChange={(event) =>
              setDraft({ text: event.target.value, from: proposal, clashes: false })
            }
            disabled={busy}
          />
        </label>
      )}
      {error !== null && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
      {isOpen && (mayReview || isMine) && (
        <div className="proposal-actions">
          {mayReview && !isUnreadable && !(isDeletion && isGone) && (
            <button
              type="button"
              className={isDeletion ? "btn btn-danger" : "btn btn-primary"}
              onClick={accept}
              disabled={busy || needsHand}
            >
              {isDeletion ? "Accept, and delete the note" : "Accept"}
            </button>
          )}
          {isMine && isEditing && (
            <button
              type="button"
              className="btn"
              onClick={() =>
                void run(
                  () =>
                    reviseProposal(vault, id, {
                      revision,
                      version: current_version,
                      text: result,
                    }),
                  reload,
                )
              }
              disabled={
                busy ||
                !canEdit ||
                isUnreadable ||
                needsHand ||
                result === proposal.text
              }
            >
              Save the proposal
            </button>
          )}
          {!isDeletion && !isEditing && (mayReview || canEdit) && (
            <button
              type="button"
              className="btn"
              onClick={() => setIsEditing(true)}
              disabled={busy}
            >
              Edit the text
            </button>
          )}
          {mayReview && !isMine && !isRejecting && (
            <button
              ref={rejectRef}
              type="button"
              className="btn"
              onClick={() => setIsRejecting(true)}
              disabled={busy}
            >
              Reject
            </button>
          )}
          {isMine && (
            <button
              type="button"
              className="btn"
              onClick={() => setConfirmingWithdraw(true)}
              disabled={busy || isOffline}
            >
              Withdraw
            </button>
          )}
        </div>
      )}
      {isRejecting && mayReview && (
        <form className="proposal-reject" onSubmit={reject}>
          <label>
            Why, for {proposal.author} to read
            <input
              type="text"
              value={reason}
              maxLength={2000}
              // The button that opened this is gone.
              // biome-ignore lint/a11y/noAutofocus: see above
              autoFocus
              onChange={(event) => setReason(event.target.value)}
              disabled={busy}
            />
          </label>
          <button
            type="submit"
            className="btn btn-danger"
            disabled={busy || reason.trim() === ""}
          >
            Reject
          </button>
          <button
            type="button"
            className="btn"
            onClick={() => {
              flushSync(() => setIsRejecting(false));
              rejectRef.current?.focus();
            }}
            disabled={busy}
          >
            Cancel
          </button>
        </form>
      )}
      {confirmingWithdraw && (
        <ConfirmDialog
          title="Withdraw this proposal?"
          message={
            isDeletion
              ? "The note stays."
              : "Its text is deleted. Copy it first if you want to keep it."
          }
          confirmLabel="Withdraw"
          busy={busy}
          onConfirm={() => {
            setConfirmingWithdraw(false);
            void run(() => withdrawProposal(vault, id), reload);
          }}
          onCancel={() => setConfirmingWithdraw(false)}
        />
      )}
      {blocker.state === "blocked" && (
        <ConfirmDialog
          title="Leave without your text?"
          message="You edited the text and didn't send it. It is lost when you leave."
          confirmLabel="Leave"
          onConfirm={() => blocker.proceed()}
          onCancel={() => blocker.reset()}
        />
      )}
    </div>
  );
}
