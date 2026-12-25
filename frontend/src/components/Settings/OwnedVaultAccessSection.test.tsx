import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { makeVaultInfo } from "../../test/renderWithVault";
import type {
  AccessRole,
  DefaultAccess,
  VaultPolicy,
  VaultRule,
} from "../../types/auth";

const mockDirectory = vi.fn<() => Promise<{ id: number; username: string }[]>>();
const mockRules = vi.fn<(vault: string) => Promise<VaultRule[]>>();
const mockPolicy = vi.fn<(vault: string) => Promise<VaultPolicy>>();
const mockSetRule =
  vi.fn<(vault: string, userId: number, role: AccessRole) => Promise<VaultRule>>();
const mockDeleteRule = vi.fn<(vault: string, userId: number) => Promise<void>>();
const mockSetDefault =
  vi.fn<(vault: string, level: DefaultAccess | null) => Promise<VaultPolicy>>();
vi.mock("../../api/client", async () => {
  const actual =
    await vi.importActual<typeof import("../../api/client")>("../../api/client");
  return {
    ...actual,
    listEmergencyAccess: async () => [],
    listAccountDirectory: () => mockDirectory(),
    listRulesOfVault: (vault: string) => mockRules(vault),
    getVaultPolicy: (vault: string) => mockPolicy(vault),
    setRuleOfVault: (vault: string, userId: number, role: AccessRole) =>
      mockSetRule(vault, userId, role),
    deleteRuleOfVault: (vault: string, userId: number) => mockDeleteRule(vault, userId),
    setVaultDefaultAccess: (vault: string, level: DefaultAccess | null) =>
      mockSetDefault(vault, level),
  };
});

import { ApiError } from "../../api/client";
import { makeVaultPolicy } from "../../test/vaultPolicy";
import { OwnedVaultAccessSection } from "./OwnedVaultAccessSection";

const HR = makeVaultInfo("hr", { role: "owner" });
const NOTES = makeVaultInfo("notes", { is_default: true, role: "owner" });

function block(name: string) {
  return screen.findByRole("region", { name: new RegExp(`^${name}`) });
}

beforeEach(() => {
  mockDirectory.mockReset().mockResolvedValue([
    { id: 2, username: "ana" },
    { id: 3, username: "ben" },
  ]);
  mockRules.mockReset().mockResolvedValue([]);
  mockPolicy.mockReset().mockResolvedValue(makeVaultPolicy());
  mockSetRule.mockReset();
  mockDeleteRule.mockReset().mockResolvedValue(undefined);
  mockSetDefault.mockReset();
});

describe("OwnedVaultAccessSection", () => {
  it("shows a block for each owned vault, with its rules by username", async () => {
    mockRules.mockImplementation(async (vault) =>
      vault === "hr"
        ? [
            { user_id: 2, vault: "hr", role: "propose" },
            { user_id: 9, vault: "hr", role: "read" },
          ]
        : [],
    );
    render(<OwnedVaultAccessSection vaults={[NOTES, HR]} />);

    const hr = await block("hr");
    expect(within(hr).getByLabelText("Role for ana on hr")).toHaveValue("propose");
    // An account the directory does not list (an admin, or deactivated).
    expect(within(hr).getByLabelText("Role for account 9 on hr")).toHaveValue("read");
    expect(await block("notes")).toBeInTheDocument();
    expect(mockRules).toHaveBeenCalledTimes(2);
  });

  it("tells the owner the default is for people and an agent needs a rule", async () => {
    render(<OwnedVaultAccessSection vaults={[HR]} />);

    const hr = await block("hr");
    expect(
      within(hr).getByText(/Applies to people only: an agent needs a rule/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/an agent nothing until you give it a rule/),
    ).toBeInTheDocument();
  });

  it("does not claim to know the instance default on the main vault", async () => {
    render(<OwnedVaultAccessSection vaults={[NOTES]} />);

    const notes = await block("notes");
    const select = within(notes).getByLabelText("Access without a rule on notes");
    expect(
      within(select).getByRole("option", { name: "Instance default" }),
    ).toBeInTheDocument();
  });

  it("shows the main vault's locked default read-only, with the saved value under it", async () => {
    mockPolicy.mockResolvedValue(
      makeVaultPolicy({
        access_without_rule: "none",
        locked: true,
        env_var: "CEREBRUM_MAIN_VAULT_ACCESS",
        shadowed: "write",
      }),
    );
    mockSetDefault.mockResolvedValue(
      makeVaultPolicy({
        access_without_rule: "none",
        locked: true,
        env_var: "CEREBRUM_MAIN_VAULT_ACCESS",
      }),
    );
    render(<OwnedVaultAccessSection vaults={[NOTES]} />);

    const notes = await block("notes");
    expect(within(notes).queryByLabelText("Access without a rule on notes")).toBeNull();
    const row = within(notes).getByText("People without a rule").closest("li");
    expect(row).toHaveTextContent("No access");
    expect(row).toHaveTextContent("Set on the server by CEREBRUM_MAIN_VAULT_ACCESS");
    expect(row).toHaveTextContent("Your saved default (Write) applies if");

    await userEvent.click(
      within(notes).getByRole("button", {
        name: "Clear: saved default access on notes",
      }),
    );
    expect(mockSetDefault).toHaveBeenCalledWith("notes", null);
    await waitFor(() =>
      expect(within(notes).queryByText(/Your saved default/)).toBeNull(),
    );
  });

  it("gives a rule through the owner's route, up to owner", async () => {
    mockSetRule.mockResolvedValue({ user_id: 3, vault: "hr", role: "owner" });
    render(<OwnedVaultAccessSection vaults={[HR]} />);

    const hr = await block("hr");
    await userEvent.selectOptions(
      await within(hr).findByLabelText("Account to add to hr"),
      "3",
    );
    await userEvent.selectOptions(
      within(hr).getByLabelText("Role to give on hr"),
      "owner",
    );
    await userEvent.click(within(hr).getByRole("button", { name: "Add access to hr" }));

    expect(mockSetRule).toHaveBeenCalledWith("hr", 3, "owner");
    expect(await within(hr).findByLabelText("Role for ben on hr")).toHaveValue("owner");
  });

  it("shows the server's refusal and restores the role", async () => {
    mockRules.mockResolvedValue([{ user_id: 2, vault: "hr", role: "owner" }]);
    mockSetRule.mockRejectedValue(
      new ApiError("A vault keeps an owner: make someone else its owner first", 403),
    );
    render(<OwnedVaultAccessSection vaults={[HR]} />);

    const select = await screen.findByLabelText("Role for ana on hr");
    await userEvent.selectOptions(select, "write");

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "A vault keeps an owner",
    );
    expect(select).toHaveValue("owner");
  });

  it("removes a rule through the owner's route", async () => {
    mockRules.mockResolvedValue([{ user_id: 2, vault: "hr", role: "read" }]);
    render(<OwnedVaultAccessSection vaults={[HR]} />);

    await userEvent.click(
      await screen.findByRole("button", { name: "Remove ana's rule on hr" }),
    );

    expect(mockDeleteRule).toHaveBeenCalledWith("hr", 2);
    await waitFor(() =>
      expect(screen.queryByLabelText("Role for ana on hr")).toBeNull(),
    );
  });

  it("saves the vault's default at once", async () => {
    mockSetDefault.mockResolvedValue(makeVaultPolicy({ access_without_rule: "write" }));
    render(<OwnedVaultAccessSection vaults={[HR]} />);

    const select = await screen.findByLabelText("Access without a rule on hr");
    await userEvent.selectOptions(select, "write");

    expect(mockSetDefault).toHaveBeenCalledWith("hr", "write");
    await waitFor(() => expect(select).toHaveValue("write"));
  });

  it("offers no default above write", async () => {
    render(<OwnedVaultAccessSection vaults={[HR]} />);

    const select = await screen.findByLabelText("Access without a rule on hr");

    expect(
      within(select)
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual([
      "Instance default (No access)",
      "No access",
      "Read",
      "Propose",
      "Write",
    ]);
  });

  it("still shows the other vaults when one failed to start", async () => {
    const gone = new ApiError("Vault not found", 404);
    mockRules.mockImplementation(async (vault) => {
      if (vault === "hr") throw gone;
      return [{ user_id: 2, vault: "notes", role: "read" }];
    });
    mockPolicy.mockImplementation(async (vault) => {
      if (vault === "hr") throw gone;
      return makeVaultPolicy({ access_without_rule: "read" });
    });
    render(<OwnedVaultAccessSection vaults={[NOTES, HR]} />);

    const notes = await block("notes");
    expect(within(notes).getByLabelText("Role for ana on notes")).toHaveValue("read");
    expect(within(notes).getByLabelText("Access without a rule on notes")).toHaveValue(
      "read",
    );
    const hr = await block("hr");
    expect(within(hr).getByText(/isn't served right now/)).toBeInTheDocument();
    expect(within(hr).queryByLabelText("Access without a rule on hr")).toBeNull();
    expect(within(hr).queryByLabelText("Account to add to hr")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("offers a retry when loading fails", async () => {
    mockDirectory.mockRejectedValueOnce(new ApiError("Server error", 500));
    render(<OwnedVaultAccessSection vaults={[HR]} />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Server error");
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await block("hr")).toBeInTheDocument();
  });

  it("hides itself when the server refuses the account", async () => {
    mockDirectory.mockRejectedValue(
      new ApiError("Only an admin or a vault owner", 403),
    );
    const { container } = render(<OwnedVaultAccessSection vaults={[HR]} />);

    await waitFor(() => expect(container).toBeEmptyDOMElement());
  });
});
