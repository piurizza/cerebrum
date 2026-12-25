import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Note, ReviewLists } from "../types/note";
import type { VaultInfo } from "../types/vault";

const mocks = vi.hoisted(() => ({
  listVaults: vi.fn<() => Promise<VaultInfo[]>>(),
  getReviews: vi.fn<() => Promise<ReviewLists>>(),
  getNote: vi.fn<() => Promise<Note>>(),
  setNoteProperties: vi.fn<(...args: unknown[]) => Promise<Note>>(),
  setReviewPeriod: vi.fn<(...args: unknown[]) => Promise<unknown>>(),
}));
vi.mock("../api/client", async () => ({
  ...(await vi.importActual<typeof import("../api/client")>("../api/client")),
  ...mocks,
}));

import { ApiError } from "../api/client";
import { localIsoDate } from "../lib/dailyNote";
import { makeVaultInfo, renderWithVault } from "../test/renderWithVault";
import { ReviewPage } from "./ReviewPage";

const NONE = { total: 0, notes: [] };
const LISTS: ReviewLists = {
  today: "2000-01-01",
  period_days: 30,
  due: { total: 1, notes: [{ path: "a.md", title: "Alpha", day: "2026-12-01" }] },
  stale: { total: 3, notes: [{ path: "b.md", title: "Beta", day: "2026-01-01" }] },
};

function asRole(role: VaultInfo["role"]) {
  mocks.listVaults.mockResolvedValue([
    makeVaultInfo("notes", { is_default: true, role, read_only: role === "read" }),
  ]);
}

beforeEach(() => {
  for (const mock of Object.values(mocks)) mock.mockReset();
  asRole("write");
  mocks.getReviews.mockResolvedValue(LISTS);
  mocks.getNote.mockResolvedValue({ version: "v1" } as Note);
  mocks.setNoteProperties.mockResolvedValue({} as Note);
  mocks.setReviewPeriod.mockResolvedValue({});
});

describe("ReviewPage", () => {
  it("lists both kinds and marks a note as reviewed today", async () => {
    renderWithVault(<ReviewPage />, { path: "/review" });
    const link = await screen.findByRole("link", { name: "Alpha" });
    expect(link).toHaveAttribute("href", "/notes/a.md");
    expect(screen.getByText("Showing the first 1 of 3.")).toBeVisible();

    mocks.getReviews.mockResolvedValue({ ...LISTS, due: NONE });
    await userEvent.click(
      screen.getByRole("button", { name: "Mark Alpha as reviewed" }),
    );
    expect(await screen.findByText("Marked Alpha as reviewed.")).toBeVisible();
    expect(mocks.setNoteProperties).toHaveBeenCalledWith(
      null,
      "a.md",
      { reviewed: localIsoDate(new Date()) },
      "v1",
    );
    expect(screen.getByText(/Nothing is due/)).toBeVisible();
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: "Review" })).toHaveFocus(),
    );
  });

  it("uses the server's day when that is ahead", async () => {
    mocks.getReviews.mockResolvedValue({ ...LISTS, today: "2999-01-02" });
    renderWithVault(<ReviewPage />);
    await userEvent.click(
      await screen.findByRole("button", { name: "Mark Alpha as reviewed" }),
    );
    expect(mocks.setNoteProperties.mock.calls[0]?.[2]).toEqual({
      reviewed: "2999-01-02",
    });
  });

  it("says when the note changed meanwhile, and keeps it listed", async () => {
    mocks.setNoteProperties.mockRejectedValue(new ApiError("changed", 412));
    renderWithVault(<ReviewPage />);
    const button = { name: "Mark Alpha as reviewed" };
    await userEvent.click(await screen.findByRole("button", button));
    expect(await screen.findByRole("alert")).toHaveTextContent("just changed");
    expect(screen.getByRole("button", button)).toBeEnabled();
  });

  it("lets who maintains the vault set the period, and turn it off", async () => {
    asRole("maintainer");
    renderWithVault(<ReviewPage />);
    const days = await screen.findByRole("spinbutton", { name: /Review every/ });
    expect(days).toHaveValue(30);
    await userEvent.clear(days);
    await userEvent.type(days, "7");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(mocks.setReviewPeriod).toHaveBeenCalledWith("notes", 7);
    expect(await screen.findByText("Saved the review period.")).toBeVisible();
    expect(screen.getByRole("heading", { name: "Review" })).toHaveFocus();
    await userEvent.clear(days);
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(mocks.setReviewPeriod).toHaveBeenLastCalledWith("notes", null);
  });

  it("offers a reader no change", async () => {
    asRole("read");
    renderWithVault(<ReviewPage />);
    expect(await screen.findByText("A review is due every 30 days.")).toBeVisible();
    await waitFor(() => expect(screen.queryByRole("button")).toBeNull());
  });
});
