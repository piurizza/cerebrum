import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  ApiError,
  errorMessage,
  getNote,
  getReviews,
  setNoteProperties,
  setReviewPeriod,
} from "../api/client";
import { useOffline } from "../context/OfflineContext";
import { useVaults } from "../context/VaultContext";
import { useCanWrite } from "../hooks/useCanWrite";
import { localDateFromIso, localIsoDate } from "../lib/dailyNote";
import { noteRoute } from "../lib/routes";
import { currentVaultInfo } from "../lib/vaultRef";
import type { ReviewLists } from "../types/note";

type ListedNote = ReviewLists["due"]["notes"][number];

const dayFormatter = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });

/** The notes of the vault to read again: those due for a review, and those
 * nobody has changed for as long. */
export function ReviewPage() {
  const { vault, vaults } = useVaults();
  const { isOffline } = useOffline();
  const canWrite = useCanWrite();
  const [lists, setLists] = useState<ReviewLists | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  // The note being marked.
  const [marking, setMarking] = useState<string | null>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);
  const newestLoad = useRef(0);
  const info = currentVaultInfo(vaults, vault);
  const maySetPeriod = info !== undefined && info.manages !== null;

  const load = useCallback(async () => {
    const request = ++newestLoad.current;
    try {
      const answer = await getReviews(vault);
      if (request !== newestLoad.current) return;
      setLists(answer);
      setError(null);
    } catch (err) {
      if (request === newestLoad.current) setError(errorMessage(err));
    }
  }, [vault]);

  useEffect(() => {
    void load();
    return () => {
      newestLoad.current++;
    };
  }, [load]);

  async function markReviewed(note: ListedNote) {
    if (lists === null) return;
    // The server's day can be a day ahead of this device's, and it decides
    // whether the note is still due.
    const here = localIsoDate(new Date());
    const isServerAhead = lists.today > here;
    setMarking(note.path);
    setNotice(null);
    setFailed(null);
    try {
      const { version } = await getNote(vault, note.path);
      await setNoteProperties(
        vault,
        note.path,
        { reviewed: isServerAhead ? lists.today : here },
        version ?? "",
      );
      setNotice(`Marked ${note.title} as reviewed.`);
      await load();
      // The button went with its row.
      titleRef.current?.focus();
    } catch (err) {
      setFailed(
        err instanceof ApiError && err.status === 412
          ? `${note.title} was just changed by someone else. Try again.`
          : `${note.title} wasn't marked: ${errorMessage(err)}`,
      );
    }
    setMarking(null);
  }

  function noteList(list: ReviewLists["due"], since: string) {
    return (
      <>
        <ul className="settings-list">
          {list.notes.map((note) => (
            <li key={note.path} className="settings-list-item">
              <div className="settings-list-item-main review-note">
                <Link to={noteRoute(vault, note.path)} title={note.path}>
                  {note.title}
                </Link>
              </div>
              <div className="settings-list-item-meta">
                <span>
                  {since} {dayFormatter.format(localDateFromIso(note.day))}
                </span>
              </div>
              {canWrite && (
                <button
                  type="button"
                  className="btn btn-sm"
                  aria-label={`Mark ${note.title} as reviewed`}
                  disabled={marking !== null}
                  onClick={() => void markReviewed(note)}
                >
                  {marking === note.path ? "Saving..." : "Reviewed"}
                </button>
              )}
            </li>
          ))}
        </ul>
        {list.total > list.notes.length && (
          <p className="empty-hint">
            Showing the first {list.notes.length} of {list.total}.
          </p>
        )}
      </>
    );
  }

  return (
    <div className="tasks-page">
      <h1 ref={titleRef} tabIndex={-1}>
        Review
      </h1>
      <div role="status">{notice !== null && <p>{notice}</p>}</div>
      {failed !== null && (
        <p className="error-text" role="alert">
          {failed}
        </p>
      )}
      {error !== null && (
        <div className="settings-load-error">
          <p className="error-text" role="alert">
            Could not load the notes to review: {error}
          </p>
          <button type="button" className="btn btn-sm" onClick={() => void load()}>
            Retry
          </button>
        </div>
      )}
      {lists === null && error === null && (
        <p className="loading-indicator">Loading...</p>
      )}
      {lists !== null && (
        <>
          {maySetPeriod ? (
            <PeriodForm
              key={lists.period_days}
              vault={info.name}
              days={lists.period_days}
              disabled={isOffline}
              onSaved={async () => {
                setFailed(null);
                await load();
                setNotice("Saved the review period.");
                // The form is a new one, for the new period.
                titleRef.current?.focus();
              }}
            />
          ) : (
            <p className="empty-hint">
              {lists.period_days === null
                ? "This vault has no review period."
                : `A review is due every ${lists.period_days} days.`}
            </p>
          )}
          <section className="task-group">
            <h2 className="task-group-title">Due for review</h2>
            {lists.due.total === 0 ? (
              <p className="empty-hint">
                Nothing is due. A note is listed here by a <code>reviewed</code> or{" "}
                <code>review_by</code> date in its frontmatter.
              </p>
            ) : (
              noteList(lists.due, "Due since")
            )}
          </section>
          {lists.period_days !== null && (
            <section className="task-group">
              <h2 className="task-group-title">Not changed for a long time</h2>
              {lists.stale.total === 0 ? (
                <p className="empty-hint">
                  Every note changed in the last {lists.period_days} days, or says when
                  to review it.
                </p>
              ) : (
                noteList(lists.stale, "Last changed")
              )}
            </section>
          )}
        </>
      )}
    </div>
  );
}

/** How often a review is due, for whoever maintains the vault. */
function PeriodForm({
  vault,
  days,
  disabled,
  onSaved,
}: {
  vault: string;
  days: number | null;
  disabled: boolean;
  onSaved: () => Promise<void>;
}) {
  const [text, setText] = useState(days === null ? "" : String(days));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setError(null);
    try {
      await setReviewPeriod(vault, text === "" ? null : Number(text));
      await onSaved();
    } catch (err) {
      setError(errorMessage(err));
    }
    setSaving(false);
  }

  return (
    <form className="review-period" onSubmit={save}>
      <label>
        Review every{" "}
        <input
          type="number"
          className="review-days text-field"
          min={1}
          max={36500}
          value={text}
          placeholder="no"
          onChange={(event) => setText(event.target.value)}
          disabled={saving}
        />{" "}
        days
      </label>
      <button
        type="submit"
        className="btn btn-sm"
        disabled={disabled || saving || text === (days === null ? "" : String(days))}
      >
        {saving ? "Saving..." : "Save"}
      </button>
      {error !== null && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
    </form>
  );
}
