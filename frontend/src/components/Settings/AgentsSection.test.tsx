import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { makeAccount, makeApiToken } from "../../test/factories";
import { makeVaultInfo } from "../../test/renderWithVault";
import type {
  ApiTokenMeta,
  CreateAgentRequest,
  CreateAgentResult,
  CreateApiTokenResult,
} from "../../types/auth";
import type { VaultInfo } from "../../types/vault";

const mockCreateAgent =
  vi.fn<(body: CreateAgentRequest) => Promise<CreateAgentResult>>();
const mockListVaults = vi.fn<() => Promise<VaultInfo[]>>();
const mockListAccountTokens = vi.fn<(id: number) => Promise<ApiTokenMeta[]>>();
const mockCreateAccountToken =
  vi.fn<
    (id: number, name: string, readOnly: boolean) => Promise<CreateApiTokenResult>
  >();
const mockRevokeAccountToken = vi.fn<(id: number, tokenId: number) => Promise<void>>();
vi.mock("../../api/client", async () => {
  const actual =
    await vi.importActual<typeof import("../../api/client")>("../../api/client");
  return {
    ...actual,
    createAgent: (body: CreateAgentRequest) => mockCreateAgent(body),
    listVaults: () => mockListVaults(),
    listAccountTokens: (id: number) => mockListAccountTokens(id),
    createAccountToken: (id: number, name: string, readOnly: boolean) =>
      mockCreateAccountToken(id, name, readOnly),
    revokeAccountToken: (id: number, tokenId: number) =>
      mockRevokeAccountToken(id, tokenId),
  };
});

import { AgentsSection } from "./AgentsSection";

const ANA = makeAccount(2, "ana");
const AGENT = makeAccount(4, "agent-sales", { can_sign_in: false });
const TOKEN = makeApiToken(7, "assistant", { created_by: 1 });

function created(): CreateAgentResult {
  return {
    ...makeApiToken(8, "assistant", { created_by: 1 }),
    token: "ag_secret",
    account: makeAccount(5, "agent-hr", { can_sign_in: false }),
  };
}

beforeEach(() => {
  mockCreateAgent.mockReset();
  mockListVaults
    .mockReset()
    .mockResolvedValue([
      makeVaultInfo("notes", { is_default: true }),
      makeVaultInfo("hr"),
    ]);
  mockListAccountTokens.mockReset().mockResolvedValue([TOKEN]);
  mockCreateAccountToken.mockReset();
  mockRevokeAccountToken.mockReset().mockResolvedValue(undefined);
});

function renderReady(accounts = [ANA, AGENT], onChanged = vi.fn()) {
  render(
    <AgentsSection
      accounts={{ status: "ready", value: accounts }}
      onRetry={vi.fn()}
      onChanged={onChanged}
    />,
  );
  return onChanged;
}

describe("AgentsSection", () => {
  it("lists each agent with its tokens, and no person", async () => {
    renderReady();

    const agent = await screen.findByRole("region", { name: "agent-sales" });
    expect(await within(agent).findByText("assistant")).toBeInTheDocument();
    expect(within(agent).getByText("Made by an admin")).toBeInTheDocument();
    expect(mockListAccountTokens).toHaveBeenCalledWith(4);
    expect(mockListAccountTokens).not.toHaveBeenCalledWith(2);
  });

  it("says when there are no agents", () => {
    renderReady([ANA]);

    expect(screen.getByText("No agent accounts yet.")).toBeInTheDocument();
  });

  it("shows a failed load with a retry, and nothing for a member", async () => {
    const onRetry = vi.fn();
    const { rerender } = render(
      <AgentsSection
        accounts={{ status: "error", message: "Server error" }}
        onRetry={onRetry}
        onChanged={vi.fn()}
      />,
    );

    expect(screen.getByRole("alert")).toHaveTextContent("Server error");
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(onRetry).toHaveBeenCalled();

    rerender(
      <AgentsSection
        accounts={{ status: "hidden" }}
        onRetry={onRetry}
        onChanged={vi.fn()}
      />,
    );
    expect(screen.queryByRole("heading", { name: "Agents (admin)" })).toBeNull();
  });

  it("can't create an agent without a vault", async () => {
    renderReady([ANA]);
    await userEvent.click(screen.getByRole("button", { name: "New agent" }));
    const dialog = screen.getByRole("dialog", { name: "New agent" });

    await userEvent.type(within(dialog).getByLabelText("Username"), "agent-hr");
    await userEvent.type(within(dialog).getByLabelText("Token name"), "assistant");

    const submit = within(dialog).getByRole("button", { name: "Create agent" });
    expect(submit).toBeDisabled();
    expect(within(dialog).getByLabelText("Vault")).toBeRequired();
    expect(within(dialog).getByLabelText("Role in that vault")).toHaveValue("write");
  });

  it("creates an agent for a vault, shows its token once, and forgets it on close", async () => {
    mockCreateAgent.mockResolvedValue(created());
    const onChanged = renderReady([ANA]);
    await userEvent.click(screen.getByRole("button", { name: "New agent" }));
    const dialog = screen.getByRole("dialog", { name: "New agent" });

    await userEvent.type(within(dialog).getByLabelText("Username"), "agent-hr");
    await userEvent.type(within(dialog).getByLabelText("Token name"), "assistant");
    await waitFor(() =>
      expect(within(dialog).getByRole("option", { name: "hr" })).toBeInTheDocument(),
    );
    await userEvent.selectOptions(within(dialog).getByLabelText("Vault"), "hr");
    await userEvent.selectOptions(
      within(dialog).getByLabelText("Role in that vault"),
      "read",
    );
    await userEvent.click(within(dialog).getByLabelText("Read-only token"));
    await userEvent.click(within(dialog).getByRole("button", { name: "Create agent" }));

    expect(mockCreateAgent).toHaveBeenCalledWith({
      username: "agent-hr",
      token_name: "assistant",
      read_only: true,
      expires_in_days: null,
      vault: "hr",
      role: "read",
    });
    expect(await within(dialog).findByText("ag_secret")).toBeInTheDocument();
    expect(onChanged).toHaveBeenCalled();

    await userEvent.click(within(dialog).getByRole("button", { name: "Done" }));

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByText("ag_secret")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "New agent" }));
    expect(screen.queryByText("ag_secret")).toBeNull();
  });

  it("generates another token for an agent, read-only when ticked", async () => {
    mockCreateAccountToken.mockResolvedValue({
      ...makeApiToken(9, "reader", { read_only: true, created_by: 1 }),
      token: "ro_secret",
    });
    renderReady();
    const agent = await screen.findByRole("region", { name: "agent-sales" });

    await userEvent.type(
      within(agent).getByLabelText("Token name for agent-sales"),
      "reader",
    );
    await userEvent.click(
      within(agent).getByLabelText("Read-only token for agent-sales"),
    );
    await userEvent.click(
      within(agent).getByRole("button", { name: "Generate token for agent-sales" }),
    );

    expect(mockCreateAccountToken).toHaveBeenCalledWith(4, "reader", true);
    expect(await within(agent).findByText("ro_secret")).toBeInTheDocument();
  });

  it("revokes an agent's token after asking", async () => {
    renderReady();
    const agent = await screen.findByRole("region", { name: "agent-sales" });

    await userEvent.click(
      await within(agent).findByRole("button", {
        name: "Revoke assistant of agent-sales",
      }),
    );
    const dialog = screen.getByRole("dialog", { name: "Revoke API token" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Revoke" }));

    expect(mockRevokeAccountToken).toHaveBeenCalledWith(4, 7);
  });
});
