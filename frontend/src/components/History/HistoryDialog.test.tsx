import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Note, NoteHistory, NoteVersion, NoteVersionText } from "../../types/note";

const { mockHistory, mockVersion, mockRestore } = vi.hoisted(() => ({
  mockHistory: vi.fn<(...args: unknown[]) => Promise<NoteHistory>>(),
  mockVersion:
    vi.fn<(vault: unknown, version: { id: string }) => Promise<NoteVersionText>>(),
  mockRestore: vi.fn<(...args: unknown[]) => Promise<Note>>(),
}));
vi.mock("../../api/client", async () => ({
  ...(await vi.importActual<typeof import("../../api/client")>("../../api/client")),
  getNoteHistory: mockHistory,
  getNoteVersion: mockVersion,
  restoreNoteVersion: mockRestore,
}));

import { ApiError } from "../../api/client";
import { HistoryDialog } from "./HistoryDialog";

function version(id: string, overrides: Partial<NoteVersion> = {}): NoteVersion {
  return {
    id,
    path: "b.md",
    at: "2026-12-25T10:30:00Z",
    user_id: 1,
    username: "ada",
    channel: "web",
    action: "edit",
    deleted: false,
    moved_from: null,
    moved_to: null,
    ...overrides,
  };
}

const NOW = "---\ntitle: B\nupdated: '2026-12-25'\n---\n\nkept\nnew\n";
const OLD = "---\ntitle: B\nupdated: '2025-01-01'\n---\n\nkept\nold\n";
const EDIT = version("e1");
const MOVE = version("m1", {
  action: "move",
  moved_from: "a.md",
  channel: "mcp",
  username: "bot",
});
const FIRST = version("c1", { action: "create", path: "a.md" });

function show(props: Partial<ComponentProps<typeof HistoryDialog>> = {}) {
  const onRestored = vi.fn();
  const onClose = vi.fn();
  render(
    <HistoryDialog
      vault={null}
      path="b.md"
      content={NOW}
      baseVersion="v9"
      isDirty={false}
      isOffline={false}
      onRestored={onRestored}
      onClose={onClose}
      {...props}
    />,
  );
  return { onRestored, onClose };
}

beforeEach(() => {
  mockHistory
    .mockReset()
    .mockResolvedValue({ versions: [EDIT, MOVE, FIRST], next_cursor: null });
  mockVersion
    .mockReset()
    .mockImplementation((_vault, { id }) =>
      Promise.resolve({ id, path: "a.md", content: id === "e1" ? NOW : OLD }),
    );
  mockRestore.mockReset().mockResolvedValue({ content: OLD } as Note);
});

const restoreButton = () =>
  screen.getByRole("button", { name: "Restore this version" });

describe("HistoryDialog", () => {
  it("says who did what, and shows what a version would change", async () => {
    show();
    const move = await screen.findByRole("button", { name: /Moved from a\.md/ });
    expect(move).toHaveTextContent("bot through an assistant");

    await userEvent.click(screen.getByRole("button", { name: /Created, ada/ }));

    const text = screen.getByRole("region", { name: "The version selected" });
    await waitFor(() => expect(within(text).getByText("old")).toBeVisible());
    expect(within(text).getByText("new").parentElement).toHaveTextContent("−new");
    expect(within(text).getByText("old").parentElement).toHaveTextContent("+old");
    // Every save changes the date, so it is left out.
    expect(text).not.toHaveTextContent("updated");
  });

  it("restores the version from the path it had", async () => {
    const { onRestored } = show();
    await userEvent.click(await screen.findByRole("button", { name: /Created/ }));
    await waitFor(() => expect(restoreButton()).toBeEnabled());
    await userEvent.click(restoreButton());

    expect(mockRestore).toHaveBeenCalledWith(null, "b.md", FIRST, "v9");
    expect(onRestored).toHaveBeenCalledWith({ content: OLD });
  });

  it("offers no restore of the same text, a delete, or over unsaved edits", async () => {
    mockHistory.mockResolvedValue({
      versions: [EDIT, version("d1", { action: "delete", deleted: true })],
      next_cursor: null,
    });
    show();
    await userEvent.click(await screen.findByRole("button", { name: /Edited/ }));
    expect(await screen.findByText("The same text as the note now.")).toBeVisible();
    expect(restoreButton()).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: /Deleted/ }));
    expect(screen.getByText(/so it has no text/)).toBeVisible();
    expect(restoreButton()).toBeDisabled();
  });

  it("asks to save unsaved edits first", async () => {
    show({ isDirty: true });
    await userEvent.click(await screen.findByRole("button", { name: /Created/ }));
    expect(await screen.findByText("old")).toBeVisible();
    expect(restoreButton()).toBeDisabled();
    expect(screen.getByText(/Save your changes before/)).toBeVisible();
  });

  it("explains a refused restore and stays open", async () => {
    mockRestore.mockRejectedValue(new ApiError("The note changed", 412));
    const { onRestored } = show();
    await userEvent.click(await screen.findByRole("button", { name: /Created/ }));
    await waitFor(() => expect(restoreButton()).toBeEnabled());
    await userEvent.click(restoreButton());

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "changed somewhere else since you opened it",
    );
    expect(onRestored).not.toHaveBeenCalled();
  });

  it("loads older versions, and again after a failure", async () => {
    mockHistory.mockResolvedValueOnce({ versions: [EDIT], next_cursor: "7:b.md" });
    mockHistory.mockRejectedValueOnce(new ApiError("Try again.", 503));
    mockHistory.mockResolvedValueOnce({ versions: [FIRST], next_cursor: null });
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Show older" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Try again.");
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("button", { name: /Created/ })).toBeVisible();
    expect(screen.getByRole("button", { name: /Edited/ })).toBeVisible();
    expect(mockHistory).toHaveBeenLastCalledWith(null, "b.md", "7:b.md");
    expect(screen.queryByRole("button", { name: "Show older" })).toBeNull();
  });

  it("keeps the focus in the list when older versions arrive", async () => {
    mockHistory.mockResolvedValueOnce({ versions: [EDIT], next_cursor: "7:b.md" });
    mockHistory.mockResolvedValueOnce({ versions: [FIRST], next_cursor: null });
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Show older" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Created/ })).toHaveFocus(),
    );
  });

  it("gives a restore that ends after the dialog is gone to nobody", async () => {
    let answer: (note: Note) => void = () => {};
    mockRestore.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    const onRestored = vi.fn();
    const dialog = render(
      <HistoryDialog
        vault={null}
        path="b.md"
        content={NOW}
        baseVersion="v9"
        isDirty={false}
        isOffline={false}
        onRestored={onRestored}
        onClose={vi.fn()}
      />,
    );
    await userEvent.click(await screen.findByRole("button", { name: /Created/ }));
    await waitFor(() => expect(restoreButton()).toBeEnabled());
    await userEvent.click(restoreButton());
    dialog.unmount();
    answer({ content: OLD } as Note);
    await Promise.resolve();
    await Promise.resolve();
    expect(onRestored).not.toHaveBeenCalled();
  });

  it("says where a note went, and restores a text too different to compare", async () => {
    mockHistory.mockResolvedValue({
      versions: [
        version("d1", { action: "move", deleted: true, moved_to: "c.md" }),
        FIRST,
      ],
      next_cursor: null,
    });
    const long = (word: string) =>
      Array.from({ length: 3000 }, (_, i) => `${word} ${i}`).join("\n");
    mockVersion.mockResolvedValue({ id: "c1", path: "a.md", content: long("a") });
    show({ content: long("b") });
    await userEvent.click(await screen.findByRole("button", { name: /Moved to c/ }));
    expect(screen.getByText(/was moved to c\.md here/)).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: /Created/ }));
    expect(await screen.findByText(/Too much differs/)).toBeVisible();
    expect(restoreButton()).toBeEnabled();
  });
});
