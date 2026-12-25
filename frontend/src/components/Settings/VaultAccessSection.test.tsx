import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { makeAccount } from "../../test/factories";
import { makeInstanceSettings } from "../../test/instanceSettings";
import { makeVaultInfo } from "../../test/renderWithVault";
import type {
  AccessRole,
  DefaultAccess,
  InstanceSettings,
  VaultPolicy,
  VaultRule,
} from "../../types/auth";
import type { VaultInfo } from "../../types/vault";

const mockListVaultRules = vi.fn<() => Promise<VaultRule[]>>();
const mockListVaults = vi.fn<() => Promise<VaultInfo[]>>();
const mockGetInstanceSettings = vi.fn<() => Promise<InstanceSettings>>();
const mockSetVaultRule =
  vi.fn<(userId: number, vault: string, role: AccessRole) => Promise<VaultRule>>();
const mockDeleteVaultRule = vi.fn<(userId: number, vault: string) => Promise<void>>();
const mockGetVaultPolicy = vi.fn<(vault: string) => Promise<VaultPolicy>>();
const mockSetReadLog = vi.fn<(vault: string, logs: boolean) => Promise<void>>();
const mockSetDefault =
  vi.fn<(vault: string, level: DefaultAccess | null) => Promise<VaultPolicy>>();
vi.mock("../../api/client", async () => {
  const actual =
    await vi.importActual<typeof import("../../api/client")>("../../api/client");
  return {
    ...actual,
    listEmergencyAccess: async () => [],
    listVaultRules: () => mockListVaultRules(),
    listVaults: () => mockListVaults(),
    getInstanceSettings: () => mockGetInstanceSettings(),
    setVaultRule: (userId: number, vault: string, role: AccessRole) =>
      mockSetVaultRule(userId, vault, role),
    deleteVaultRule: (userId: number, vault: string) =>
      mockDeleteVaultRule(userId, vault),
    getVaultPolicy: (vault: string) => mockGetVaultPolicy(vault),
    setReadLog: (vault: string, logs: boolean) => mockSetReadLog(vault, logs),
    setVaultDefaultAccess: (vault: string, level: DefaultAccess | null) =>
      mockSetDefault(vault, level),
  };
});

import { ApiError } from "../../api/client";
import { makeVaultPolicy } from "../../test/vaultPolicy";
import { VaultAccessSection } from "./VaultAccessSection";

const ADMIN = makeAccount(1, "admin", { is_admin: true });
const ANA = makeAccount(2, "ana");
const BEN = makeAccount(3, "ben");
const AGENT = makeAccount(4, "agent-sales", { can_sign_in: false });
const ACCOUNTS = [ADMIN, ANA, BEN, AGENT];

function vaultBlock(name: string) {
  return screen.findByRole("region", { name: new RegExp(`^${name}`) });
}

beforeEach(() => {
  mockListVaultRules.mockReset();
  mockListVaults
    .mockReset()
    .mockResolvedValue([
      makeVaultInfo("notes", { is_default: true }),
      makeVaultInfo("sales"),
      makeVaultInfo("hr"),
    ]);
  mockGetInstanceSettings.mockReset().mockResolvedValue(
    makeInstanceSettings({
      main_vault_access: "read",
      main_vault_access_fallback: "read",
    }),
  );
  mockSetVaultRule.mockReset();
  mockDeleteVaultRule.mockReset().mockResolvedValue(undefined);
  mockGetVaultPolicy.mockReset().mockResolvedValue(makeVaultPolicy());
  mockSetDefault.mockReset();
});

describe("VaultAccessSection", () => {
  it("shows each vault's rules, the default for everyone else and admins once", async () => {
    mockListVaultRules.mockResolvedValue([
      { user_id: 2, vault: "sales", role: "write" },
      { user_id: 4, vault: "sales", role: "read" },
      // Ignored by the server (KTD2), so not shown.
      { user_id: 1, vault: "sales", role: "none" },
    ]);

    render(<VaultAccessSection accounts={ACCOUNTS} />);

    const main = await vaultBlock("notes");
    const mainDefault = within(main).getByLabelText("Access without a rule on notes");
    expect(mainDefault).toHaveValue("");
    expect(
      within(mainDefault).getByRole("option", { name: "Instance default (Read)" }),
    ).toBeInTheDocument();
    // Nothing locks it, so the variable is not mentioned.
    expect(within(main).queryByText("CEREBRUM_MAIN_VAULT_ACCESS")).toBeNull();
    const sales = await vaultBlock("sales");
    expect(
      within(within(sales).getByLabelText("Access without a rule on sales")).getByRole(
        "option",
        { name: "Instance default (No access)" },
      ),
    ).toBeInTheDocument();
    expect(within(sales).getByText("Admins").closest("li")).toHaveTextContent(
      "Write everywhere",
    );
    expect(within(sales).getByLabelText("Role for ana on sales")).toHaveValue("write");
    expect(within(sales).getByLabelText("Role for agent-sales on sales")).toHaveValue(
      "read",
    );
    expect(within(sales).queryByLabelText("Role for admin on sales")).toBeNull();
  });

  it("names what clearing the saved default falls back to, not the saved default itself", async () => {
    // The main vault's own saved default is Read, so Read applies now; clearing
    // it goes back to the built-in Write.
    mockGetInstanceSettings.mockResolvedValue(
      makeInstanceSettings({
        main_vault_access: "read",
        main_vault_access_fallback: "write",
      }),
    );
    mockListVaultRules.mockResolvedValue([]);
    mockGetVaultPolicy.mockResolvedValue(
      makeVaultPolicy({ access_without_rule: "read" }),
    );

    render(<VaultAccessSection accounts={ACCOUNTS} />);

    const main = await vaultBlock("notes");
    const mainDefault = within(main).getByLabelText("Access without a rule on notes");
    expect(mainDefault).toHaveValue("read");
    expect(
      within(mainDefault).getByRole("option", { name: "Instance default (Write)" }),
    ).toBeInTheDocument();
    expect(
      within(mainDefault).queryByRole("option", { name: "Instance default (Read)" }),
    ).toBeNull();
  });

  it("lists admins like others where they need a rule", async () => {
    mockGetInstanceSettings.mockResolvedValue(
      makeInstanceSettings({ admins_use_every_vault: false }),
    );
    mockListVaults.mockResolvedValue([
      makeVaultInfo("notes", { is_default: true }),
      { ...makeVaultInfo("hr"), role: "none" },
    ]);
    mockListVaultRules.mockResolvedValue([
      { user_id: 1, vault: "notes", role: "read" },
    ]);
    render(<VaultAccessSection accounts={ACCOUNTS} />);

    expect(await screen.findByText(/read one only with a rule/)).toBeVisible();
    expect(screen.queryByText("Write everywhere")).toBeNull();
    expect(within(await vaultBlock("notes")).getAllByText("Remove")).toHaveLength(1);
    const hr = await vaultBlock("hr");
    expect(within(hr).getByText(/You can't read this vault/)).toBeVisible();
    expect(within(await vaultBlock("notes")).queryByText(/You can't read/)).toBeNull();
  });

  it("offers a person every rung and an agent none above write", async () => {
    mockListVaultRules.mockResolvedValue([
      { user_id: 2, vault: "sales", role: "write" },
      { user_id: 4, vault: "sales", role: "write" },
    ]);
    render(<VaultAccessSection accounts={ACCOUNTS} />);

    const offered = async (label: string) =>
      within(await screen.findByLabelText(label))
        .getAllByRole("option")
        .map((o) => o.textContent);
    expect(await offered("Role for ana on sales")).toEqual([
      "Read",
      "Propose",
      "Write",
      "Maintainer",
      "Owner",
      "No access",
    ]);
    expect(await offered("Role for agent-sales on sales")).toEqual([
      "Read",
      "Propose",
      "Write",
      "No access",
    ]);
  });

  it("shows a vault's own default and saves a changed one at once", async () => {
    mockListVaultRules.mockResolvedValue([]);
    mockGetVaultPolicy.mockImplementation(async (vault) =>
      makeVaultPolicy({ access_without_rule: vault === "hr" ? "read" : null }),
    );
    mockSetDefault.mockResolvedValue(makeVaultPolicy({ access_without_rule: "write" }));
    render(<VaultAccessSection accounts={ACCOUNTS} />);

    const hr = await vaultBlock("hr");
    const select = within(hr).getByLabelText("Access without a rule on hr");
    expect(select).toHaveValue("read");
    await userEvent.selectOptions(select, "write");

    expect(mockSetDefault).toHaveBeenCalledWith("hr", "write");
    await waitFor(() => expect(select).toHaveValue("write"));
    expect(within(hr).queryByRole("alert")).toBeNull();
    // Back to the instance default.
    mockSetDefault.mockResolvedValue(makeVaultPolicy());
    await userEvent.selectOptions(select, "");
    expect(mockSetDefault).toHaveBeenLastCalledWith("hr", null);
  });

  describe("when CEREBRUM_MAIN_VAULT_ACCESS locks the main vault's default", () => {
    const LOCKED = {
      access_without_rule: "read",
      locked: true,
      env_var: "CEREBRUM_MAIN_VAULT_ACCESS",
      shadowed: "write",
    } as const;

    beforeEach(() => {
      mockListVaultRules.mockResolvedValue([]);
      mockGetVaultPolicy.mockImplementation(async (vault) =>
        makeVaultPolicy(vault === "notes" ? LOCKED : {}),
      );
    });

    it("shows it read-only with the variable and the saved value under it", async () => {
      render(<VaultAccessSection accounts={ACCOUNTS} />);

      const main = await vaultBlock("notes");
      expect(
        within(main).queryByLabelText("Access without a rule on notes"),
      ).toBeNull();
      const row = within(main).getByText("People without a rule").closest("li");
      expect(row).toHaveTextContent("Read");
      expect(row).toHaveTextContent("Set on the server by CEREBRUM_MAIN_VAULT_ACCESS.");
      expect(row).toHaveTextContent(
        "Your saved default (Write) applies if CEREBRUM_MAIN_VAULT_ACCESS is removed.",
      );
      // Another vault is not locked.
      const sales = await vaultBlock("sales");
      expect(
        within(sales).getByLabelText("Access without a rule on sales"),
      ).toBeEnabled();
    });

    it("clears the saved value without changing what applies", async () => {
      mockSetDefault.mockResolvedValue(makeVaultPolicy({ ...LOCKED, shadowed: null }));
      render(<VaultAccessSection accounts={ACCOUNTS} />);

      const main = await vaultBlock("notes");
      await userEvent.click(
        within(main).getByRole("button", {
          name: "Clear: saved default access on notes",
        }),
      );

      expect(mockSetDefault).toHaveBeenCalledWith("notes", null);
      await waitFor(() =>
        expect(within(main).queryByRole("button", { name: /^Clear/ })).toBeNull(),
      );
      expect(within(main).queryByText(/Your saved default/)).toBeNull();
    });

    it("offers no Clear when nothing is saved under the lock", async () => {
      mockGetVaultPolicy.mockImplementation(async () =>
        makeVaultPolicy({ ...LOCKED, shadowed: null }),
      );
      render(<VaultAccessSection accounts={ACCOUNTS} />);

      const main = await vaultBlock("notes");
      expect(within(main).getByText("People without a rule")).toBeInTheDocument();
      expect(within(main).queryByRole("button", { name: /^Clear/ })).toBeNull();
    });
  });

  it("keeps the old default and says why when saving a new one fails", async () => {
    mockListVaultRules.mockResolvedValue([]);
    mockSetDefault.mockRejectedValue(new ApiError("Owner access required", 403));
    render(<VaultAccessSection accounts={ACCOUNTS} />);

    const hr = await vaultBlock("hr");
    const select = within(hr).getByLabelText("Access without a rule on hr");
    await userEvent.selectOptions(select, "write");

    expect(await within(hr).findByRole("alert")).toHaveTextContent(
      "Owner access required",
    );
    expect(select).toHaveValue("");
  });

  it("shows a rule set to a level the selector does not offer, instead of a blank", async () => {
    // An agent's selector stops at write; a rule stored before it was an
    // agent may say more.
    mockListVaultRules.mockResolvedValue([
      { user_id: 4, vault: "sales", role: "owner" },
    ]);
    render(<VaultAccessSection accounts={ACCOUNTS} />);

    const select = await screen.findByLabelText("Role for agent-sales on sales");

    expect(select).toHaveValue("owner");
    expect(within(select).getByRole("option", { name: "Owner" })).toBeInTheDocument();
  });

  it("saves a changed role at once", async () => {
    mockListVaultRules.mockResolvedValue([
      { user_id: 2, vault: "sales", role: "write" },
    ]);
    mockSetVaultRule.mockResolvedValue({ user_id: 2, vault: "sales", role: "read" });
    render(<VaultAccessSection accounts={ACCOUNTS} />);

    const select = await screen.findByLabelText("Role for ana on sales");
    await userEvent.selectOptions(select, "read");

    expect(mockSetVaultRule).toHaveBeenCalledWith(2, "sales", "read");
    await waitFor(() => expect(select).toBeEnabled());
    expect(select).toHaveValue("read");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("disables the row while it saves, and brings the old role back on a failure", async () => {
    mockListVaultRules.mockResolvedValue([
      { user_id: 2, vault: "sales", role: "write" },
    ]);
    let fail!: (err: Error) => void;
    mockSetVaultRule.mockReturnValue(
      new Promise((_resolve, reject) => {
        fail = reject;
      }),
    );
    render(<VaultAccessSection accounts={ACCOUNTS} />);

    const select = await screen.findByLabelText("Role for ana on sales");
    await userEvent.selectOptions(select, "none");

    expect(select).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "Remove ana's rule on sales" }),
    ).toBeDisabled();

    fail(new ApiError("Vault not found", 404));

    expect(await screen.findByRole("alert")).toHaveTextContent("Vault not found");
    expect(select).toHaveValue("write");
    expect(select).toBeEnabled();
  });

  it("removes a rule", async () => {
    mockListVaultRules.mockResolvedValue([
      { user_id: 2, vault: "sales", role: "write" },
    ]);
    render(<VaultAccessSection accounts={ACCOUNTS} />);

    await userEvent.click(
      await screen.findByRole("button", { name: "Remove ana's rule on sales" }),
    );

    expect(mockDeleteVaultRule).toHaveBeenCalledWith(2, "sales");
    await waitFor(() =>
      expect(screen.queryByLabelText("Role for ana on sales")).toBeNull(),
    );
  });

  it("adds access for an account without a rule, offering no admin", async () => {
    mockListVaultRules.mockResolvedValue([{ user_id: 2, vault: "hr", role: "read" }]);
    mockSetVaultRule.mockResolvedValue({ user_id: 3, vault: "hr", role: "write" });
    render(<VaultAccessSection accounts={ACCOUNTS} />);

    const hr = await vaultBlock("hr");
    const account = within(hr).getByLabelText("Account to add to hr");
    const offered = within(account)
      .getAllByRole("option")
      .map((o) => o.textContent);
    expect(offered).toEqual(["Choose an account", "ben", "agent-sales"]);
    await userEvent.selectOptions(account, "3");
    await userEvent.selectOptions(
      within(hr).getByLabelText("Role to give on hr"),
      "write",
    );
    await userEvent.click(within(hr).getByRole("button", { name: "Add access to hr" }));

    expect(mockSetVaultRule).toHaveBeenCalledWith(3, "hr", "write");
    expect(await within(hr).findByLabelText("Role for ben on hr")).toHaveValue("write");
  });

  it("shows every vault's rules when one failed to start, its default read-only", async () => {
    mockListVaultRules.mockResolvedValue([{ user_id: 2, vault: "hr", role: "write" }]);
    mockGetVaultPolicy.mockImplementation(async (vault) => {
      if (vault === "hr") throw new ApiError("Vault not found", 404);
      return makeVaultPolicy({ access_without_rule: "read" });
    });

    render(<VaultAccessSection accounts={ACCOUNTS} />);

    const sales = await vaultBlock("sales");
    expect(within(sales).getByLabelText("Access without a rule on sales")).toHaveValue(
      "read",
    );
    const hr = await vaultBlock("hr");
    expect(within(hr).getByLabelText("Role for ana on hr")).toHaveValue("write");
    expect(within(hr).queryByLabelText("Access without a rule on hr")).toBeNull();
    expect(within(hr).getByText("People without a rule")).toBeInTheDocument();
    expect(screen.queryByText(/Could not load vault access/)).toBeNull();
  });

  it("still fails the panel on another policy error", async () => {
    mockListVaultRules.mockResolvedValue([]);
    mockGetVaultPolicy.mockRejectedValue(new ApiError("Server error", 500));

    render(<VaultAccessSection accounts={ACCOUNTS} />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Server error");
  });

  it("says the default is for people and an agent needs a rule", async () => {
    mockListVaultRules.mockResolvedValue([]);
    render(<VaultAccessSection accounts={ACCOUNTS} />);

    const sales = await vaultBlock("sales");
    expect(within(sales).getByText("People without a rule")).toBeInTheDocument();
    expect(
      within(sales).getByText(/Applies to people only: an agent needs a rule/),
    ).toBeInTheDocument();
    expect(screen.getByText(/an agent needs a rule of its own/)).toBeInTheDocument();
  });

  it("says a vault with no rules follows admins and the main-vault default", async () => {
    mockListVaultRules.mockResolvedValue([
      { user_id: 2, vault: "sales", role: "write" },
    ]);
    render(<VaultAccessSection accounts={ACCOUNTS} />);

    const hr = await vaultBlock("hr");
    expect(
      within(hr).getByText(
        "No rules: only admins, and people the default covers can use this vault. An agent needs a rule.",
      ),
    ).toBeInTheDocument();
    const sales = await vaultBlock("sales");
    expect(within(sales).queryByText(/No rules/)).toBeNull();
  });

  it("shows a placeholder while the rules load", () => {
    mockListVaultRules.mockReturnValue(new Promise(() => {}));
    render(<VaultAccessSection accounts={ACCOUNTS} />);

    expect(
      screen.getByRole("heading", { name: "Vault access (admin)" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Loading...")).toBeInTheDocument();
  });

  it("is absent when the rules call is refused (a non-admin)", async () => {
    mockListVaultRules.mockRejectedValue(
      new ApiError("Admin privileges required", 403),
    );
    const { container } = render(<VaultAccessSection accounts={ACCOUNTS} />);

    await waitFor(() => expect(container).toBeEmptyDOMElement());
  });

  it("offers a retry when the rules fail to load otherwise", async () => {
    mockListVaultRules.mockRejectedValueOnce(new ApiError("Server error", 500));
    mockListVaultRules.mockResolvedValueOnce([]);
    render(<VaultAccessSection accounts={ACCOUNTS} />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Server error");
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await vaultBlock("sales")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("loads the rules again when the accounts change, keeping the old ones meanwhile", async () => {
    mockListVaultRules.mockResolvedValueOnce([]);
    const { rerender } = render(<VaultAccessSection accounts={ACCOUNTS} />);
    expect(await vaultBlock("hr")).toBeInTheDocument();

    // A new agent, made for hr, comes with its rule there.
    const agentHr = makeAccount(5, "agent-hr", { can_sign_in: false });
    mockListVaultRules.mockResolvedValueOnce([
      { user_id: 5, vault: "hr", role: "write" },
    ]);
    rerender(<VaultAccessSection accounts={[...ACCOUNTS, agentHr]} />);

    expect(screen.queryByText("Loading...")).toBeNull();
    expect(await screen.findByLabelText("Role for agent-hr on hr")).toHaveValue(
      "write",
    );
  });

  it("lists a rule on a vault no longer served, with remove only", async () => {
    mockListVaultRules.mockResolvedValue([{ user_id: 2, vault: "old", role: "read" }]);
    render(<VaultAccessSection accounts={ACCOUNTS} />);

    const old = await vaultBlock("old");
    expect(within(old).getByText(/isn't served right now/)).toBeInTheDocument();
    expect(within(old).queryByLabelText("Role for ana on old")).toBeNull();
    expect(
      within(old).getByRole("button", { name: "Remove ana's rule on old" }),
    ).toBeEnabled();
    expect(within(old).queryByLabelText("Account to add to old")).toBeNull();
  });

  it("switches the log of who reads what, and says when that failed", async () => {
    mockListVaultRules.mockResolvedValue([]);
    mockSetReadLog.mockResolvedValueOnce(undefined);
    mockSetReadLog.mockRejectedValue(new Error("not now"));
    render(<VaultAccessSection accounts={ACCOUNTS} />);
    const name = "Log who reads notes in sales";
    const box = await screen.findByRole("checkbox", { name });
    expect(box).not.toBeChecked();
    await userEvent.click(box);
    expect(mockSetReadLog).toHaveBeenCalledWith("sales", true);
    expect(box).toBeChecked();
    await userEvent.click(box);
    expect(await screen.findByText("not now")).toBeVisible();
    expect(box).toBeChecked();
  });
});
