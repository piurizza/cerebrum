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

describe("NotePathHeader by access level", () => {
  it("lets a propose account propose a deletion, not rename", async () => {
    role = "propose";
    const onProposed = vi.fn();
    const proposal = { id: 4 } as Proposal;
    deleteNote.mockRejectedValue(new ProposedError(proposal));

    render(<NotePathHeader {...props} onProposed={onProposed} />);

    expect(menuItem("Rename")).toBeNull();
    choose("Delete");
    expect(screen.getByText(/It stays until someone accepts that/)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Propose" }));
    await waitFor(() => expect(onProposed).toHaveBeenCalledWith(proposal));
  });

  it.each<VaultRole>(["write", "maintainer", "owner"])(
    "shows a %s account Rename and Delete",
    (level) => {
      role = level;

      render(<NotePathHeader {...props} />);

      expect(menuItem("Rename")).not.toHaveAttribute("aria-disabled");
      expect(menuItem("Delete")).not.toHaveAttribute("aria-disabled");
    },
  );

  it("shows a read account neither", () => {
    role = "read";

    render(<NotePathHeader {...props} />);

    expect(menuItem("Rename")).toBeNull();
    expect(menuItem("Delete")).toBeNull();
  });
});
