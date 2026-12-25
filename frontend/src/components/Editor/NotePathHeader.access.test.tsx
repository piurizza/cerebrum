import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MAIN_VAULT } from "../../lib/vaultRef";
import { setCachedVaultReadOnly } from "../../test/factories";
import { makeVaultInfo } from "../../test/renderWithVault";
import type { Proposal } from "../../types/note";
import type { VaultRole } from "../../types/vault";

const deleteNote = vi.hoisted(() => vi.fn<() => Promise<void>>());
vi.mock("../../api/client", async () => ({
  ...(await vi.importActual<typeof import("../../api/client")>("../../api/client")),
  deleteNote,
}));

vi.mock("../../context/NotesContext", () => ({
  useNotes: () => ({ notes: [], refreshNotes: vi.fn() }),
}));

// The role the vault list gives this account in the main vault.
let role: VaultRole = "write";
vi.mock("../../context/VaultContext", () => ({
  useVaults: () => ({
    vault: MAIN_VAULT,
    vaults: [makeVaultInfo("default", { is_default: true, role })],
    shownName: null,
    unavailable: false,
  }),
}));

import { ProposedError } from "../../api/client";
import { NotePathHeader } from "./NotePathHeader";

beforeEach(() => {
  setCachedVaultReadOnly(null);
});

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

describe("NotePathHeader by access level", () => {
  it("lets a propose account propose a deletion, not rename", async () => {
    role = "propose";
    const onProposed = vi.fn();
    const proposal = { id: 4 } as Proposal;
    deleteNote.mockRejectedValue(new ProposedError(proposal));

    render(<NotePathHeader {...props} onProposed={onProposed} />);

    expect(screen.queryByRole("button", { name: "Rename" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(screen.getByText(/It stays until someone accepts that/)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Propose" }));
    await waitFor(() => expect(onProposed).toHaveBeenCalledWith(proposal));
  });

  it.each<VaultRole>(["write", "maintainer", "owner"])(
    "shows a %s account Rename and Delete",
    (level) => {
      role = level;

      render(<NotePathHeader {...props} />);

      expect(screen.getByRole("button", { name: "Rename" })).toBeEnabled();
      expect(screen.getByRole("button", { name: "Delete" })).toBeEnabled();
    },
  );

  it("shows a read account neither", () => {
    role = "read";

    render(<NotePathHeader {...props} />);

    expect(screen.queryByRole("button", { name: "Rename" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
  });
});
