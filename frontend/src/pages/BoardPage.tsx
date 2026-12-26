import {
  type DragEvent,
  type FormEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  ApiError,
  errorMessage,
  getBoard,
  NoteConflictError,
  putNote,
  setNoteProperties,
} from "../api/client";
import { Icon } from "../components/Icon";
import { DueLabel } from "../components/Tasks/DueLabel";
import { useRefreshNotesIfLoaded } from "../context/NotesContext";
import { useVault } from "../context/VaultContext";
import { useCanWrite } from "../hooks/useCanWrite";
import { cardFileName, newCardText } from "../lib/board";
import { noteRoute, vaultRoute } from "../lib/routes";
import type { Board } from "../types/note";

type Column = Board["columns"][number];
type Card = Column["cards"][number];

const NO_VALUE = "None";

/** The vault's task notes in a column for each status, or the notes of a board
 * that a note describes (`?board=<its path>`). A move writes one property, and
 * only onto the card as it is shown here. */
export function BoardPage() {
  const [params] = useSearchParams();
  const boardPath = params.get("board");
  // Another board starts afresh: a save still running then is the old one's.
  return <BoardView key={boardPath ?? ""} boardPath={boardPath} />;
}

function BoardView({ boardPath }: { boardPath: string | null }) {
  const vault = useVault();
  const [, setParams] = useSearchParams();
  const canWrite = useCanWrite();
  const refreshNotes = useRefreshNotesIfLoaded();
  const [board, setBoard] = useState<Board | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [notice, setNotice] = useState<ReactNode>(null);
  // Whose card gets the focus once the board is loaded again.
  const [focused, setFocused] = useState<string | null>(null);
  const pageRef = useRef<HTMLDivElement>(null);
  // The path of the card being saved; others wait, so no two saves race.
  const [saving, setSaving] = useState<string | null>(null);
  const [dragged, setDragged] = useState<Card | null>(null);
  const [target, setTarget] = useState<number | null>(null);
  const newestLoad = useRef(0);

  /** The board as shown now, or null when it didn't load or a newer load
   * replaced this one. */
  const load = useCallback(async (): Promise<Board | null> => {
    const request = ++newestLoad.current;
    try {
      const answer = await getBoard(vault, boardPath);
      if (request !== newestLoad.current) return null;
      setBoard(answer);
      setError(null);
      return answer;
    } catch (err) {
      if (request === newestLoad.current) setError(errorMessage(err));
      return null;
    }
  }, [vault, boardPath]);

  // After a move the control that made it is gone with the card's old place.
  useEffect(() => {
    if (focused === null || saving !== null) return;
    const links = pageRef.current?.querySelectorAll<HTMLElement>("[data-card]") ?? [];
    const link = [...links].find((item) => item.dataset.card === focused);
    (link ?? pageRef.current?.querySelector("h1"))?.focus();
    const column = link?.closest<HTMLElement>(".board-column");
    if (column) showColumn(column);
    setFocused(null);
  }, [focused, saving]);

  useEffect(() => {
    void load();
    return () => {
      newestLoad.current++;
    };
  }, [load]);

  // What others moved shows when the window comes back to the front.
  useEffect(() => {
    let isLoading = false;
    // Coming back to the tab fires both events.
    function loadWhenVisible() {
      if (isLoading || document.visibilityState !== "visible") return;
      isLoading = true;
      void load().finally(() => {
        isLoading = false;
      });
    }
    window.addEventListener("focus", loadWhenVisible);
    document.addEventListener("visibilitychange", loadWhenVisible);
    return () => {
      window.removeEventListener("focus", loadWhenVisible);
      document.removeEventListener("visibilitychange", loadWhenVisible);
    };
  }, [load]);

  async function change(
    card: Card,
    key: string,
    value: string | null,
    done: string,
    isDone: (board: Board) => boolean,
  ) {
    if (saving !== null || !canWrite) return;
    setSaving(card.path);
    setFailed(null);
    setNotice(null);
    let isSaved = false;
    try {
      await setNoteProperties(vault, card.path, { [key]: value }, card.version);
      isSaved = true;
    } catch (err) {
      setFailed(
        err instanceof ApiError && err.status === 412
          ? `${card.title} was changed by someone else since you loaded the board. This is how it is now.`
          : `${card.title} wasn't changed: ${errorMessage(err)}`,
      );
    }
    const now = await load();
    if (isSaved && (now === null || isDone(now))) setNotice(done);
    else if (isSaved) {
      setFailed(
        `${card.title} was saved, but it isn't where you put it: the note says something else about ${key} too, or someone changed it.`,
      );
    }
    setSaving(null);
    setFocused(card.path);
  }

  function move(card: Card, column: Column) {
    if (board === null || hasCard(column, card.path)) return;
    void change(
      card,
      board.group_by,
      column.value,
      `Moved ${card.title} to ${column.value ?? NO_VALUE}.`,
      (now) => {
        const at = now.columns.find((item) => hasCard(item, card.path));
        const wanted = now.columns.find((item) => item.value === column.value);
        // Not among the first cards of a full column, it can't be seen here.
        return at === undefined || at === wanted;
      },
    );
  }

  function drop(event: DragEvent, column: Column) {
    event.preventDefault();
    setTarget(null);
    if (dragged !== null) move(dragged, column);
    setDragged(null);
  }

  async function add(title: string): Promise<boolean> {
    if (board === null) return false;
    setFailed(null);
    setNotice(null);
    const first = board.columns.find((column) => column.value !== null);
    try {
      await putNote(
        vault,
        cardFileName(title),
        newCardText(title, board, first?.value ?? null),
        { createOnly: true },
      );
    } catch (err) {
      setFailed(
        err instanceof NoteConflictError
          ? `There is a note called ${cardFileName(title)} already.`
          : `The task wasn't added: ${errorMessage(err)}`,
      );
      return false;
    }
    const [now] = await Promise.all([load(), refreshNotes()]);
    const path = cardFileName(title);
    const isShown = now === null || now.columns.some((item) => hasCard(item, path));
    setNotice(
      <>
        Added <Link to={noteRoute(vault, path)}>{title}</Link>.
        {!isShown &&
          " This board doesn't show it: the note lacks something it asks for."}
      </>,
    );
    return true;
  }

  return (
    <div ref={pageRef}>
      <div className="tasks-heading">
        <h1 tabIndex={-1}>{board?.title ?? "Board"}</h1>
        <Link to={vaultRoute(vault, "/tasks")}>Tasks in notes</Link>
        {board !== null && (board.boards.length > 0 || boardPath !== null) && (
          <label>
            Board{" "}
            <select
              value={boardPath ?? ""}
              onChange={(event) =>
                setParams(
                  event.target.value === "" ? {} : { board: event.target.value },
                )
              }
            >
              <option value="">All task notes</option>
              {board.boards.map((item) => (
                <option key={item.path} value={item.path}>
                  {item.title}
                </option>
              ))}
            </select>
          </label>
        )}
        {boardPath !== null && (
          <Link to={noteRoute(vault, boardPath)}>Edit this board</Link>
        )}
      </div>
      <div role="status">{notice !== null && <p>{notice}</p>}</div>
      {failed !== null && (
        <p className="error-text" role="alert">
          {failed}
        </p>
      )}
      {error !== null && (
        <div className="settings-load-error">
          <p className="error-text" role="alert">
            Could not load the board: {error}
          </p>
          <button type="button" className="btn btn-sm" onClick={() => void load()}>
            Retry
          </button>
          {boardPath !== null && (
            <Link to={vaultRoute(vault, "/board")}>All task notes</Link>
          )}
        </div>
      )}
      {board === null && error === null && (
        <p className="loading-indicator">Loading...</p>
      )}
      {board !== null && (
        <>
          {canWrite && <NewCard onAdd={add} />}
          <div className="board-columns">
            {board.columns.map((column, index) => (
              <section
                key={column.value ?? ""}
                aria-label={column.value ?? NO_VALUE}
                className={`board-column${target === index ? " is-target" : ""}`}
                onDragOver={(event) => {
                  if (dragged === null) return;
                  event.preventDefault();
                  setTarget(index);
                }}
                onDrop={(event) => drop(event, column)}
                // Only for the keyboard: a press that moved the board would end on
                // another card, and drag that one.
                onFocus={(event) => {
                  if (event.target.matches(":focus-visible")) {
                    showColumn(event.currentTarget);
                  }
                }}
              >
                <h2>
                  {column.value ?? NO_VALUE} ({column.total})
                </h2>
                <ul>
                  {column.cards.map((card) => (
                    <li
                      key={card.path}
                      className="board-card"
                      draggable={canWrite && card.can_move && saving === null}
                      onDragStart={(event) => {
                        event.dataTransfer.effectAllowed = "move";
                        event.dataTransfer.setData("text/plain", card.title);
                        setDragged(card);
                      }}
                      onDragEnd={() => {
                        setDragged(null);
                        setTarget(null);
                      }}
                    >
                      <Link
                        to={noteRoute(vault, card.path)}
                        title={card.path}
                        data-card={card.path}
                        draggable={false}
                      >
                        {card.title}
                      </Link>
                      <CardFacts card={card} isDone={column.value === "done"} />
                      {canWrite && (
                        <div className="board-card-actions">
                          {card.can_move && (
                            <MoveTo
                              title={card.title}
                              columns={board.columns}
                              current={index}
                              disabled={saving !== null}
                              onMove={(to) => move(card, to)}
                            />
                          )}
                          {card.assignee === null && (
                            <button
                              type="button"
                              className="btn btn-sm"
                              aria-label={`Take ${card.title}`}
                              disabled={saving !== null}
                              onClick={() =>
                                void change(
                                  card,
                                  "assignee",
                                  board.you,
                                  `${card.title} is yours.`,
                                  () => true,
                                )
                              }
                            >
                              Take it
                            </button>
                          )}
                        </div>
                      )}
                    </li>
                  ))}
                </ul>
                {column.total > column.cards.length && (
                  <p className="empty-hint">
                    Showing the first {column.cards.length} of {column.total}.
                  </p>
                )}
              </section>
            ))}
          </div>
          {board.hidden_columns > 0 && (
            <p className="empty-hint">
              {board.hidden_columns} more values of <code>{board.group_by}</code> have
              no column.
            </p>
          )}
          {board.columns.every((column) => column.total === 0) && (
            <p className="empty-hint">
              No note matches <code>{board.query}</code> yet.
            </p>
          )}
        </>
      )}
    </div>
  );
}

/** Scrolls the board sideways until `column` is in view as a whole: on a phone
 * the browser stops at the column before when only part of a card shows. */
function showColumn(column: HTMLElement) {
  const board = column.parentElement;
  if (board === null) return;
  const left = column.offsetLeft - board.offsetLeft;
  const isInView =
    left >= board.scrollLeft &&
    left + column.offsetWidth <= board.scrollLeft + board.clientWidth;
  if (!isInView) board.scrollLeft = left;
}

function hasCard(column: Column, path: string): boolean {
  return column.cards.some((card) => card.path === path);
}

/** Moves on the button, not on the choice: the arrow keys change the choice at
 * every press. */
function MoveTo({
  title,
  columns,
  current,
  disabled,
  onMove,
}: {
  title: string;
  columns: Column[];
  current: number;
  disabled: boolean;
  onMove: (to: Column) => void;
}) {
  const [choice, setChoice] = useState(current);
  return (
    <>
      <select
        className="text-field"
        aria-label={`Column for ${title}`}
        value={choice}
        disabled={disabled}
        onChange={(event) => setChoice(Number(event.target.value))}
      >
        {columns.map((column, index) => (
          <option key={column.value ?? ""} value={index}>
            {column.value ?? NO_VALUE}
          </option>
        ))}
      </select>
      {choice !== current && choice < columns.length && (
        <button
          type="button"
          className="btn btn-sm"
          aria-label={`Move ${title}`}
          disabled={disabled}
          onClick={() => onMove(columns[choice])}
        >
          Move
        </button>
      )}
    </>
  );
}

function CardFacts({ card, isDone }: { card: Card; isDone: boolean }) {
  const { assignee, due, priority, blocked_by } = card;
  if (!assignee && !due && priority === null && blocked_by.length === 0) return null;
  return (
    <p className="facts">
      {due && <DueLabel due={due} isDone={isDone} />}
      {priority !== null && <span className="fact">Priority {priority}</span>}
      {assignee && (
        <span className="fact">
          <Icon name="person" />
          <span className="visually-hidden">Assigned to </span>
          {assignee}
        </span>
      )}
      {blocked_by.length > 0 && (
        <span className="fact">Waits for {blocked_by.join(", ")}</span>
      )}
    </p>
  );
}

function NewCard({ onAdd }: { onAdd: (title: string) => Promise<boolean> }) {
  const [title, setTitle] = useState("");
  const [saving, setSaving] = useState(false);

  async function save(event: FormEvent) {
    event.preventDefault();
    if (cardFileName(title) === ".md") return;
    setSaving(true);
    if (await onAdd(title.trim())) setTitle("");
    setSaving(false);
  }

  return (
    <form className="board-new" onSubmit={save}>
      <input
        type="text"
        className="text-field"
        aria-label="New task"
        placeholder="New task"
        maxLength={150}
        value={title}
        disabled={saving}
        onChange={(event) => setTitle(event.target.value)}
      />
      <button
        type="submit"
        className="btn"
        disabled={saving || cardFileName(title) === ".md"}
      >
        {saving ? "Adding..." : "Add"}
      </button>
    </form>
  );
}
