import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Board, Note } from "../types/note";
import type { VaultInfo } from "../types/vault";

const mocks = vi.hoisted(() => ({
  listVaults: vi.fn<() => Promise<VaultInfo[]>>(),
  getBoard: vi.fn<(...args: unknown[]) => Promise<Board>>(),
  setNoteProperties: vi.fn<(...args: unknown[]) => Promise<Note>>(),
  putNote: vi.fn<(...args: unknown[]) => Promise<Note>>(),
}));
vi.mock("../api/client", async () => ({
  ...(await vi.importActual<typeof import("../api/client")>("../api/client")),
  ...mocks,
}));
vi.mock("../context/NotesContext", () => ({
  useRefreshNotesIfLoaded: () => async () => {},
}));

import { ApiError } from "../api/client";
import { makeVaultInfo, renderWithVault } from "../test/renderWithVault";
import { BoardPage } from "./BoardPage";

function card(path: string, more: Partial<Board["columns"][0]["cards"][0]> = {}) {
  return {
    path,
    title: path.replace(".md", ""),
    version: `v-${path}`,
    assignee: null,
    due: null,
    priority: null,
    blocked_by: [],
    can_move: true,
    ...more,
  };
}

const BOARD: Board = {
  path: null,
  title: "Board",
  query: "type:task",
  group_by: "status",
  columns: [
    {
      value: "todo",
      total: 3,
      cards: [
        card("a.md"),
        card("b.md", { assignee: "ann", due: "2020-01-02", blocked_by: ["a.md"] }),
      ],
    },
    { value: "done", total: 0, cards: [] },
  ],
  hidden_columns: 0,
  card_properties: { type: "task" },
  card_tags: [],
  you: "bob",
  boards: [{ path: "boards/web.md", title: "Web" }],
};

/** The board after `path` went to done. */
function afterMoving(...paths: string[]): Board {
  const [todo, done] = BOARD.columns;
  const isMoved = (one: { path: string }) => paths.includes(one.path);
  return {
    ...BOARD,
    columns: [
      { ...todo, cards: todo.cards.filter((one) => !isMoved(one)) },
      { ...done, cards: todo.cards.filter(isMoved) },
    ],
  };
}

function asRole(role: VaultInfo["role"]) {
  mocks.listVaults.mockResolvedValue([
    makeVaultInfo("notes", { is_default: true, role }),
  ]);
}

beforeEach(() => {
  for (const mock of Object.values(mocks)) mock.mockReset();
  asRole("write");
  mocks.getBoard.mockResolvedValue(BOARD);
  mocks.setNoteProperties.mockResolvedValue({} as Note);
  mocks.putNote.mockResolvedValue({} as Note);
});

describe("BoardPage", () => {
  it("shows the cards of each column with what is known of them", async () => {
    renderWithVault(<BoardPage />, { path: "/board" });
    const todo = await screen.findByRole("region", { name: "todo" });
    expect(within(todo).getByRole("heading")).toHaveTextContent("todo (3)");
    expect(within(todo).getByRole("link", { name: "a" })).toHaveAttribute(
      "href",
      "/notes/a.md",
    );
    expect(todo).toHaveTextContent(/ann · Due .*2020, past · Waits for a.md/);
    expect(todo).toHaveTextContent("Showing the first 2 of 3.");
    expect(within(todo).queryByRole("button", { name: "Take b" })).toBeNull();
  });

  it("moves a card by choosing or dropping, with the version shown", async () => {
    renderWithVault(<BoardPage />, { path: "/board" });
    await userEvent.selectOptions(
      await screen.findByRole("combobox", { name: "Column for a" }),
      "done",
    );
    expect(mocks.setNoteProperties).not.toHaveBeenCalled();
    mocks.getBoard.mockResolvedValue(afterMoving("a.md"));
    await userEvent.click(screen.getByRole("button", { name: "Move a" }));
    expect(await screen.findByText("Moved a to done.")).toBeVisible();
    await waitFor(() => expect(screen.getByRole("link", { name: "a" })).toHaveFocus());
    mocks.getBoard.mockResolvedValue(afterMoving("a.md", "b.md"));
    const dataTransfer = { setData: vi.fn(), effectAllowed: "" };
    const dragged = screen
      .getByRole("link", { name: "b" })
      .closest("li") as HTMLElement;
    fireEvent.dragStart(dragged, { dataTransfer });
    const done = screen.getByRole("region", { name: "done" });
    fireEvent.dragOver(done);
    fireEvent.drop(done);
    expect(await screen.findByText("Moved b to done.")).toBeVisible();
    expect(mocks.setNoteProperties.mock.calls).toEqual([
      [null, "a.md", { status: "done" }, "v-a.md"],
      [null, "b.md", { status: "done" }, "v-b.md"],
    ]);
  });

  it("says when the card isn't where it was put", async () => {
    renderWithVault(<BoardPage />, { path: "/board" });
    await userEvent.selectOptions(
      await screen.findByRole("combobox", { name: "Column for a" }),
      "done",
    );
    await userEvent.click(screen.getByRole("button", { name: "Move a" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "isn't where you put it",
    );
  });

  it("leaves a card with several values where it is", async () => {
    const todo = {
      value: "todo",
      total: 1,
      cards: [card("a.md", { can_move: false })],
    };
    mocks.getBoard.mockResolvedValue({ ...BOARD, columns: [todo] });
    renderWithVault(<BoardPage />, { path: "/board" });
    await screen.findByRole("link", { name: "a" });
    expect(screen.queryByRole("combobox", { name: "Column for a" })).toBeNull();
  });

  it("shows the board chosen while a move was being saved", async () => {
    let finish = (_note: Note) => {};
    mocks.setNoteProperties.mockReturnValue(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    renderWithVault(<BoardPage />, { path: "/board" });
    await userEvent.click(await screen.findByRole("button", { name: "Take a" }));
    mocks.getBoard.mockImplementation(async (_vault, path) =>
      path === null ? BOARD : { ...BOARD, title: "Web" },
    );
    await userEvent.selectOptions(screen.getByLabelText("Board"), "Web");
    await screen.findByRole("heading", { name: "Web" });
    await act(async () => finish({} as Note));
    expect(screen.getByRole("heading", { name: "Web" })).toBeVisible();
    expect(screen.queryByText("a is yours.")).toBeNull();
  });

  it("says when someone else was first, and loads the board again", async () => {
    mocks.setNoteProperties.mockRejectedValue(new ApiError("changed", 412));
    renderWithVault(<BoardPage />, { path: "/board" });
    await userEvent.click(await screen.findByRole("button", { name: "Take a" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "a was changed by someone else",
    );
    expect(mocks.setNoteProperties).toHaveBeenCalledWith(
      null,
      "a.md",
      { assignee: "bob" },
      "v-a.md",
    );
    expect(mocks.getBoard).toHaveBeenCalledTimes(2);
  });

  it("adds a task to the first column, never over a note", async () => {
    renderWithVault(<BoardPage />, { path: "/board" });
    await userEvent.type(await screen.findByLabelText("New task"), "Call Bo{enter}");
    expect(await screen.findByText(/This board doesn't show it/)).toBeVisible();
    expect(screen.getByRole("link", { name: "Call Bo" })).toHaveAttribute(
      "href",
      "/notes/tasks/Call%20Bo.md",
    );
    expect(mocks.putNote).toHaveBeenCalledWith(
      null,
      "tasks/Call Bo.md",
      '---\ntitle: "Call Bo"\ntype: "task"\nstatus: "todo"\n---\n',
      { createOnly: true },
    );
  });

  it("opens another board", async () => {
    const { router } = renderWithVault(<BoardPage />, { path: "/board" });
    await userEvent.selectOptions(await screen.findByLabelText("Board"), "Web");
    expect(router.state.location.search).toBe("?board=boards%2Fweb.md");
    expect(mocks.getBoard).toHaveBeenLastCalledWith(null, "boards/web.md");
    expect(await screen.findByRole("link", { name: "Edit this board" })).toBeVisible();
  });

  it("can only be looked at without write access", async () => {
    asRole("read");
    renderWithVault(<BoardPage />, { path: "/board" });
    await screen.findByRole("region", { name: "todo" });
    expect(screen.queryByLabelText("New task")).toBeNull();
    expect(screen.queryByRole("combobox", { name: "Column for a" })).toBeNull();
  });
});
