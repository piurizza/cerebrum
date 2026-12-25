import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { makeVaultInfo } from "../../test/renderWithVault";
import type { DeletedNotes, TrashedNotes } from "../../types/note";

const { mockGet, mockRestore, mockPurge, mockGetDeleted, mockRestoreVersion } =
  vi.hoisted(() => ({
    mockGet: vi.fn<(vault: string | null, limit: number) => Promise<TrashedNotes>>(),
    mockRestore: vi.fn<(vault: string | null, path: string) => Promise<void>>(),
    mockPurge: vi.fn<(vault: string | null, path: string) => Promise<void>>(),
    mockGetDeleted: vi.fn<() => Promise<DeletedNotes>>(),
    mockRestoreVersion: vi.fn<(...args: unknown[]) => Promise<void>>(),
  }));
vi.mock("../../api/client", async () => ({
  ...(await vi.importActual<typeof import("../../api/client")>("../../api/client")),
  getTrash: mockGet,
  restoreNote: mockRestore,
  purgeNote: mockPurge,
  getDeletedNotes: mockGetDeleted,
  restoreNoteVersion: mockRestoreVersion,
}));

import { ApiError } from "../../api/client";
import { TrashSection } from "./TrashSection";

const MAIN = makeVaultInfo("notes", { is_default: true });
const HR = makeVaultInfo("hr");
const EMPTY: TrashedNotes = { total: 0, notes: [], retention_days: 30 };
const PLAN = ".trash/20261225T103000Z/garden/plan.md";
const ONE: TrashedNotes = {
  total: 1,
  notes: [
    { path: PLAN, original_path: "garden/plan.md", deleted_at: "2026-12-25T10:30:00Z" },
  ],
  retention_days: 30,
};

beforeEach(() => {
  mockGet.mockReset().mockResolvedValue(EMPTY);
  mockRestore.mockReset().mockResolvedValue(undefined);
  mockPurge.mockReset().mockResolvedValue(undefined);
  mockGetDeleted.mockReset().mockResolvedValue({ total: 0, notes: [] });
  mockRestoreVersion.mockReset().mockResolvedValue(undefined);
});

describe("TrashSection", () => {
  it("restores a note of the vault it is in", async () => {
    mockGet.mockImplementation((vault) =>
      Promise.resolve(vault === "hr" ? ONE : EMPTY),
    );
    render(<TrashSection vaults={[MAIN, HR]} />);
    const button = await screen.findByRole("button", {
      name: "Restore garden/plan.md",
    });
    expect(
      screen.getByText(/^No deleted notes\. A deleted note is kept/),
    ).toBeVisible();

    mockGet.mockResolvedValue(EMPTY);
    await userEvent.click(button);

    expect(mockRestore).toHaveBeenCalledWith("hr", PLAN);
    expect(await screen.findByText("Restored garden/plan.md.")).toBeVisible();
    await waitFor(() => expect(button).not.toBeInTheDocument());
    // The focus stays in the list, not lost with the button.
    expect(screen.getAllByText(/^No deleted notes\./)[1]).toHaveFocus();
  });

  it("says why a note can't be restored and keeps it", async () => {
    mockGet.mockResolvedValue(ONE);
    mockRestore.mockRejectedValue(
      new ApiError("A note already exists at garden/plan.md", 409),
    );
    render(<TrashSection vaults={[MAIN]} />);

    const name = "Restore garden/plan.md";
    await userEvent.click(await screen.findByRole("button", { name }));

    const why = await screen.findByRole("alert");
    expect(why).toHaveTextContent("A note already exists at garden/plan.md");
    expect(why.closest("li")).toHaveTextContent("garden/plan.md");
    await waitFor(() => expect(screen.getByRole("button", { name })).toBeEnabled());
  });

  it("deletes a note for good only after asking", async () => {
    mockGet.mockResolvedValue(ONE);
    render(<TrashSection vaults={[MAIN]} />);

    await userEvent.click(
      await screen.findByRole("button", { name: "Delete garden/plan.md for good" }),
    );
    expect(mockPurge).not.toHaveBeenCalled();
    mockGet.mockResolvedValue(EMPTY);
    await userEvent.click(screen.getByRole("button", { name: "Delete for good" }));

    expect(mockPurge).toHaveBeenCalledWith(null, PLAN);
    expect(await screen.findByText("Deleted garden/plan.md for good.")).toBeVisible();
    await waitFor(() => expect(screen.getByText(/^No deleted notes\./)).toHaveFocus());
  });

  it("keeps the question open until the answer, to show a failure in it", async () => {
    mockGet.mockResolvedValue(ONE);
    let fail: (error: Error) => void = () => {};
    mockPurge.mockReturnValue(
      new Promise((_, reject) => {
        fail = reject;
      }),
    );
    render(<TrashSection vaults={[MAIN]} />);
    await userEvent.click(
      await screen.findByRole("button", { name: "Delete garden/plan.md for good" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Delete for good" }));

    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("dialog")).toBeVisible();
    fail(new ApiError("disk trouble", 500));

    expect(await screen.findByRole("alert")).toHaveTextContent("disk trouble");
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("drops a note from the list that was gone from the trash already", async () => {
    mockGet.mockResolvedValue(ONE);
    mockPurge.mockRejectedValue(new ApiError("Note not found", 404));
    render(<TrashSection vaults={[MAIN]} />);
    await userEvent.click(
      await screen.findByRole("button", { name: "Delete garden/plan.md for good" }),
    );
    mockGet.mockResolvedValue(EMPTY);
    await userEvent.click(screen.getByRole("button", { name: "Delete for good" }));

    expect(await screen.findByText(/was no longer in the trash/)).toBeVisible();
    expect(await screen.findByText(/^No deleted notes\./)).toBeVisible();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("says when the trash is off, when more is there, and when it can't load", async () => {
    mockGet.mockImplementation((vault) =>
      vault === "hr"
        ? Promise.resolve({ ...ONE, total: 5 })
        : Promise.resolve({ ...EMPTY, retention_days: 0 }),
    );
    const { unmount } = render(<TrashSection vaults={[MAIN, HR]} />);
    expect(await screen.findByText(/The trash is off/)).toBeVisible();
    expect(await screen.findByText(/Showing the last 1 of 5\./)).toBeVisible();
    unmount();

    mockGet.mockReset().mockRejectedValueOnce(new ApiError("boom", 500));
    mockGet.mockResolvedValue(ONE);
    render(<TrashSection vaults={[MAIN]} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("boom");
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });

  it("restores the text of a note that only the history has", async () => {
    const id = "a".repeat(40);
    mockGetDeleted.mockResolvedValue({
      total: 1,
      notes: [
        {
          path: "old.md",
          deleted_at: "2026-01-01T00:00:00Z",
          username: "ada",
          version: id,
        },
      ],
    });
    render(<TrashSection vaults={[{ ...HR, history: true }]} />);
    const button = await screen.findByRole("button", {
      name: "Restore the text of old.md",
    });
    expect(button.closest("li")).toHaveTextContent("by ada");

    mockGetDeleted.mockResolvedValue({ total: 0, notes: [] });
    await userEvent.click(button);

    expect(mockRestoreVersion).toHaveBeenCalledWith(
      "hr",
      "old.md",
      { id, path: "old.md" },
      null,
    );
    expect(await screen.findByText("Restored old.md.")).toBeVisible();
    await waitFor(() => expect(button).not.toBeInTheDocument());
  });

  it("asks for no history where none is kept, and says what a purge leaves", async () => {
    mockGet.mockResolvedValue(ONE);
    const { rerender } = render(<TrashSection vaults={[MAIN]} />);
    const purge = { name: "Delete garden/plan.md for good" };
    await userEvent.click(await screen.findByRole("button", purge));
    expect(screen.getByRole("dialog")).toHaveTextContent("can't be undone");
    expect(mockGetDeleted).not.toHaveBeenCalled();

    rerender(<TrashSection vaults={[{ ...MAIN, history: true }]} />);
    expect(screen.getByRole("dialog")).toHaveTextContent("stay in the history");
  });

  it("doesn't call a delete final where the history has the text", async () => {
    mockGet.mockResolvedValue({ ...EMPTY, retention_days: 0 });
    render(<TrashSection vaults={[MAIN, { ...HR, history: true }]} />);
    expect(
      await screen.findByText(
        "No deleted notes. The trash is off: deleting a note is final.",
      ),
    ).toBeVisible();
    expect(
      screen.getByText(/^The trash is empty\..*keeps only its text/),
    ).toBeVisible();
  });
});
