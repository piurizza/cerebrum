import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MAIN_VAULT } from "../../lib/vaultRef";
import { setCachedVaultReadOnly } from "../../test/factories";
import type { TrashedNotes } from "../../types/note";

// NotePathHeader reads `notes`/`refreshNotes` from NotesContext (used by
// the rename-path-collision check and the post-mutation refresh) -- these
// tests never enter the rename/delete flow itself, so a minimal stub is
// enough, matching NoteBrowser.test.tsx's mocking pattern for the same
// context.
const { mockRefreshNotes, mockDeleteNote, mockGetTrash } = vi.hoisted(() => ({
  mockRefreshNotes: vi.fn<() => Promise<void>>(),
  mockDeleteNote: vi.fn<() => Promise<void>>(),
  mockGetTrash: vi.fn<() => Promise<TrashedNotes>>(),
}));
vi.mock("../../context/NotesContext", () => ({
  useNotes: () => ({ notes: [], refreshNotes: mockRefreshNotes }),
}));
vi.mock("../../api/client", async () => ({
  ...(await vi.importActual<typeof import("../../api/client")>("../../api/client")),
  deleteNote: mockDeleteNote,
  getTrash: mockGetTrash,
}));

import { NotePathHeader } from "./NotePathHeader";

beforeEach(() => {
  mockRefreshNotes.mockReset().mockResolvedValue(undefined);
  mockDeleteNote.mockReset().mockResolvedValue(undefined);
  mockGetTrash.mockReset().mockRejectedValue(new Error("offline"));
  // Never fetched: counts as writable.
  setCachedVaultReadOnly(null);
});

/** The entry of the note's menu, which is opened if it isn't yet. */
function menuItem(name: string): HTMLElement | null {
  if (screen.queryByRole("menu") === null) {
    fireEvent.click(screen.getByRole("button", { name: "Note actions" }));
  }
  return screen.queryByRole("menuitem", { name });
}

function choose(name: string) {
  fireEvent.click(menuItem(name) as HTMLElement);
}

// Regression coverage for review finding #3 (2026-08-31 code review): this
// file did not exist before -- the `disabled={readOnly}` JSX on Rename and
// Delete was never rendered or asserted anywhere in the suite (the only
// prior coverage, in NoteViewPage.test.tsx, mocks this component entirely
// and only checks that the prop value reaches the mock).
describe("NotePathHeader offline gating (R3)", () => {
  const baseProps = {
    vault: MAIN_VAULT,
    path: "notes/example.md",
    title: "Example",
    created: null,
    updated: null,
    onRenamed: vi.fn(),
    onDeleted: vi.fn(),
    onProposed: vi.fn(),
  };

  it("enables Rename and Delete when online (default)", () => {
    render(<NotePathHeader {...baseProps} />);

    expect(menuItem("Rename")).not.toHaveAttribute("aria-disabled");
    expect(menuItem("Delete")).not.toHaveAttribute("aria-disabled");
  });

  it("disables Rename and Delete while offline", () => {
    // NoteViewPage passes `readOnly={!canWrite}`; on a writable vault that
    // is the offline case.
    render(<NotePathHeader {...baseProps} readOnly={true} />);

    expect(menuItem("Rename")).toHaveAttribute("aria-disabled", "true");
    expect(menuItem("Delete")).toHaveAttribute("aria-disabled", "true");
  });
});

describe("NotePathHeader read-only vault", () => {
  const baseProps = {
    vault: MAIN_VAULT,
    path: "notes/example.md",
    title: "Example",
    created: null,
    updated: null,
    onRenamed: vi.fn(),
    onDeleted: vi.fn(),
    onProposed: vi.fn(),
  };

  it("hides Rename and Delete, keeping Copy path", () => {
    setCachedVaultReadOnly(true);

    render(<NotePathHeader {...baseProps} readOnly={true} />);

    expect(menuItem("Rename")).toBeNull();
    expect(menuItem("Delete")).toBeNull();
    expect(menuItem("Copy path")).not.toHaveAttribute("aria-disabled");
    expect(screen.getByText("notes/example.md")).toBeInTheDocument();
  });

  it("shows Rename and Delete on a vault known to be writable", () => {
    setCachedVaultReadOnly(false);

    render(<NotePathHeader {...baseProps} readOnly={false} />);

    expect(menuItem("Rename")).not.toHaveAttribute("aria-disabled");
    expect(menuItem("Delete")).not.toHaveAttribute("aria-disabled");
  });
});

describe("NotePathHeader rename form", () => {
  it("asks to Confirm the rename, not to Rename again", () => {
    render(
      <NotePathHeader
        vault={MAIN_VAULT}
        path="notes/example.md"
        title="Example"
        created={null}
        updated={null}
        onRenamed={vi.fn()}
        onDeleted={vi.fn()}
        onProposed={vi.fn()}
      />,
    );

    choose("Rename");

    expect(screen.getByRole("button", { name: "Confirm" })).toBeEnabled();
    expect(screen.queryByRole("menuitem", { name: "Rename" })).toBeNull();
  });
});

describe("NotePathHeader delete", () => {
  it.each([
    [30, "Delete this note? You can restore it for 30 days in Settings, Trash."],
    [1, "Delete this note? You can restore it for 1 day in Settings, Trash."],
    [0, "Delete this note? This can't be undone."],
    [null, "Delete this note?"],
  ])("with notes kept for %s days, asks: %s", async (days, question) => {
    if (days !== null) {
      mockGetTrash.mockResolvedValue({ total: 0, notes: [], retention_days: days });
    }
    render(
      <NotePathHeader
        vault={MAIN_VAULT}
        path="a.md"
        title="A"
        created={null}
        updated={null}
        onRenamed={vi.fn()}
        onDeleted={vi.fn()}
        onProposed={vi.fn()}
      />,
    );

    choose("Delete");

    expect(await screen.findByText(question)).toBeInTheDocument();
  });

  it("refreshes the note list before reporting the deletion", async () => {
    // The caller navigates to the vault's front address, which may redirect
    // to a home note: it must not still find the deleted note in the list.
    let finishRefresh: () => void = () => {};
    mockRefreshNotes.mockReturnValue(
      new Promise<void>((resolve) => {
        finishRefresh = resolve;
      }),
    );
    const onDeleted = vi.fn();
    render(
      <NotePathHeader
        vault={MAIN_VAULT}
        path="notes/example.md"
        title="Example"
        created={null}
        updated={null}
        onRenamed={vi.fn()}
        onDeleted={onDeleted}
        onProposed={vi.fn()}
      />,
    );

    choose("Delete");
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(mockRefreshNotes).toHaveBeenCalled());
    expect(onDeleted).not.toHaveBeenCalled();

    finishRefresh();
    await waitFor(() => expect(onDeleted).toHaveBeenCalledTimes(1));
  });
});

describe("NotePathHeader focus", () => {
  const props = {
    vault: MAIN_VAULT,
    path: "notes/example.md",
    title: "Example",
    created: null,
    updated: null,
    onRenamed: vi.fn(),
    onDeleted: vi.fn(),
    onProposed: vi.fn(),
  };

  it("goes to the form that opens, and back to the menu's button", () => {
    render(<NotePathHeader {...props} />);
    const cancel = () => screen.getByRole("button", { name: "Cancel" });

    choose("Delete");
    expect(cancel()).toHaveFocus();
    fireEvent.click(cancel());
    expect(screen.getByRole("button", { name: "Note actions" })).toHaveFocus();

    choose("Rename");
    expect(screen.getByLabelText("Title")).toHaveFocus();
    fireEvent.click(cancel());
    expect(screen.getByRole("button", { name: "Note actions" })).toHaveFocus();
  });

  it("has no rename while text is unsaved, and says why", () => {
    render(<NotePathHeader {...props} hasUnsavedText />);
    fireEvent.click(screen.getByRole("button", { name: "Note actions" }));
    const rename = screen.getByRole("menuitem", {
      name: /Rename.*Save the note first/,
    });
    expect(rename).toHaveAttribute("aria-disabled", "true");
  });
});
