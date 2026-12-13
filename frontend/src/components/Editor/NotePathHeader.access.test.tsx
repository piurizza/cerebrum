import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MAIN_VAULT } from "../../lib/vaultRef";
import { setCachedVaultReadOnly } from "../../test/factories";
import { makeVaultInfo } from "../../test/renderWithVault";
import type { VaultRole } from "../../types/vault";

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
};

describe("NotePathHeader by access level", () => {
  it("shows a propose account Delete, which becomes a request, but not Rename", () => {
    role = "propose";

    render(<NotePathHeader {...props} />);

    expect(screen.getByRole("button", { name: "Delete" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Rename" })).toBeNull();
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
