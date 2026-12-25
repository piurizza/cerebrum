import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { makeVaultInfo } from "../../test/renderWithVault";
import type { NoteProblems } from "../../types/note";

const mockGet = vi.fn<(vault: string | null) => Promise<NoteProblems>>();
vi.mock("../../api/client", async () => {
  const actual =
    await vi.importActual<typeof import("../../api/client")>("../../api/client");
  return { ...actual, getNoteProblems: (vault: string | null) => mockGet(vault) };
});

import { ApiError } from "../../api/client";
import { NoteProblemsSection } from "./NoteProblemsSection";

const MAIN = makeVaultInfo("notes", { is_default: true });
const HR = makeVaultInfo("hr");
const NONE: NoteProblems = { total: 0, notes: [] };
const ONE: NoteProblems = {
  total: 3,
  notes: [
    {
      path: "team/a b.md",
      error: "malformed frontmatter: line 2",
      first_seen: "2026-12-25T00:00:00Z",
    },
  ],
};

function show() {
  return render(<NoteProblemsSection vaults={[MAIN, HR]} />, { wrapper: MemoryRouter });
}

beforeEach(() => {
  mockGet.mockReset().mockResolvedValue(NONE);
});

describe("NoteProblemsSection", () => {
  it("shows nothing while every note reads well", async () => {
    const { container } = show();
    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(2));
    expect(container).toBeEmptyDOMElement();
  });

  it("links each note in its own vault, with what is wrong and the full count", async () => {
    mockGet.mockImplementation((vault) => Promise.resolve(vault === "hr" ? ONE : NONE));
    show();

    const link = await screen.findByRole("link", { name: "team/a b.md" });
    expect(link).toHaveAttribute("href", "/v/hr/notes/team/a%20b.md");
    expect(screen.getByText(/malformed frontmatter: line 2/)).toBeInTheDocument();
    expect(screen.getByText("Showing the first 1 of 3.")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "notes" })).not.toBeInTheDocument();
  });

  it("says when a vault's list failed, keeps the others, and tries again", async () => {
    mockGet.mockImplementation((vault) =>
      vault === "hr" ? Promise.resolve(ONE) : Promise.reject(new ApiError("boom", 500)),
    );
    show();
    expect(await screen.findByRole("alert")).toHaveTextContent("boom");
    expect(screen.getByRole("link", { name: "team/a b.md" })).toBeInTheDocument();

    mockGet.mockResolvedValue(NONE);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });

  it("leaves out a vault the server doesn't serve", async () => {
    mockGet.mockRejectedValue(new ApiError("Vault not found", 404));
    const { container } = show();
    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(2));
    expect(container).toBeEmptyDOMElement();
  });
});
