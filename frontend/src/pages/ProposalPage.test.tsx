import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Proposals, ProposalToReview } from "../types/note";
import type { VaultInfo } from "../types/vault";

const mocks = vi.hoisted(() => ({
  listVaults: vi.fn<() => Promise<VaultInfo[]>>(),
  getProposal: vi.fn<() => Promise<ProposalToReview>>(),
  getProposals: vi.fn<(...args: unknown[]) => Promise<Proposals>>(),
  acceptProposal: vi.fn<(...args: unknown[]) => Promise<unknown>>(),
  rejectProposal: vi.fn<(...args: unknown[]) => Promise<unknown>>(),
  reviseProposal: vi.fn<(...args: unknown[]) => Promise<unknown>>(),
  withdrawProposal: vi.fn<(...args: unknown[]) => Promise<unknown>>(),
}));
vi.mock("../api/client", async () => ({
  ...(await vi.importActual<typeof import("../api/client")>("../api/client")),
  ...mocks,
}));
const auth = vi.hoisted(() => ({ username: "ann" }));
vi.mock("../context/AuthContext", async () => ({
  ...(await vi.importActual<typeof import("../context/AuthContext")>(
    "../context/AuthContext",
  )),
  useAuth: () => ({ isAuthenticated: true, ...auth }),
}));

vi.mock("../context/NotesContext", () => ({
  useNotes: () => ({ notes: [], refreshNotes: async () => {} }),
}));

import { ApiError } from "../api/client";
import { makeVaultInfo, renderWithVault } from "../test/renderWithVault";
import { ProposalPage } from "./ProposalPage";
import { ProposalsPage } from "./ProposalsPage";

const PROPOSAL: ProposalToReview = {
  id: 7,
  path: "a.md",
  kind: "edit",
  state: "open",
  author_id: 2,
  author: "bob",
  revision: 3,
  created_at: "2026-12-01T10:00:00Z",
  updated_at: "2026-12-01T10:00:00Z",
  decided_by: null,
  decided_at: null,
  reason: null,
  text: "one\nTWO\nthree\nfour\nfive\n",
  base_version: "v1",
  base_text: "one\ntwo\nthree\nfour\nfive\n",
  current_version: "v1",
  current_text: "one\ntwo\nthree\nfour\nfive\n",
  problem: null,
};

function open(
  change: Partial<ProposalToReview> = {},
  role: VaultInfo["role"] = "write",
) {
  mocks.getProposal.mockResolvedValue({ ...PROPOSAL, ...change });
  mocks.listVaults.mockResolvedValue([
    makeVaultInfo("notes", { is_default: true, role }),
  ]);
  renderWithVault(
    <Routes>
      <Route path="/proposals/:id" element={<ProposalPage />} />
      <Route path="/notes/*" element={<p>The note</p>} />
    </Routes>,
    { path: "/proposals/7" },
  );
}

const button = (name: string) => screen.findByRole("button", { name });

beforeEach(() => {
  for (const mock of Object.values(mocks))
    mock.mockReset().mockResolvedValue({} as never);
  auth.username = "ann";
});

describe("ProposalPage", () => {
  it("shows the change and accepts it against the note it was compared with", async () => {
    open();
    expect(await screen.findByText("TWO")).toBeVisible();
    expect(screen.getByText("two")).toBeVisible();
    await userEvent.click(await button("Accept"));
    expect(mocks.acceptProposal).toHaveBeenCalledWith(null, 7, {
      revision: 3,
      version: "v1",
      text: null,
    });
    expect(await screen.findByText("The note")).toBeVisible();
  });

  it("keeps what changed in the note since", async () => {
    open({ current_version: "v2", current_text: "one\ntwo\nthree\nfour\nFIVE\n" });
    expect(await screen.findByText(/The note changed since. Its new/)).toBeVisible();
    await userEvent.click(await button("Accept"));
    expect(mocks.acceptProposal.mock.calls[0]?.[2]).toEqual({
      revision: 3,
      version: "v2",
      text: "one\nTWO\nthree\nfour\nFIVE\n",
    });
  });

  it("asks for a person when both changed the same line", async () => {
    open({ current_version: "v2", current_text: "one\n2\nthree\nfour\nfive\n" });
    expect(await button("Accept")).toBeDisabled();
    expect(screen.getByText(/in the same lines/)).toBeVisible();
    await userEvent.click(await button("Edit the text"));
    await userEvent.type(screen.getByRole("textbox"), "6");
    await userEvent.click(await button("Accept"));
    expect(mocks.acceptProposal.mock.calls[0]?.[2]).toMatchObject({
      version: "v2",
      text: "one\nTWO\nthree\nfour\nfive\n6",
    });
  });

  it("shows it again when it was changed meanwhile", async () => {
    open();
    mocks.acceptProposal.mockRejectedValue(new ApiError("read it again", 409));
    await userEvent.click(await button("Accept"));
    expect(await screen.findByText("read it again")).toBeVisible();
    expect(mocks.getProposal).toHaveBeenCalledTimes(2);
  });

  it("puts an edited text on top of what changed when it is refused", async () => {
    open();
    await userEvent.click(await button("Edit the text"));
    expect(screen.getByRole("textbox")).toHaveFocus();
    await userEvent.type(screen.getByRole("textbox"), "6");
    mocks.acceptProposal.mockRejectedValueOnce(new ApiError("changed", 412));
    mocks.getProposal.mockResolvedValue({
      ...PROPOSAL,
      current_version: "v2",
      current_text: "zero\none\ntwo\nthree\nfour\nfive\n",
    });
    await userEvent.click(await button("Accept"));
    expect(await screen.findByText("changed")).toBeVisible();
    await userEvent.click(await button("Accept"));
    expect(mocks.acceptProposal.mock.calls[1]?.[2]).toEqual({
      revision: 3,
      version: "v2",
      text: "zero\none\nTWO\nthree\nfour\nfive\n6",
    });
  });

  it("asks again when its author changed the lines that were edited", async () => {
    open();
    await userEvent.click(await button("Edit the text"));
    const box = screen.getByRole("textbox");
    await userEvent.clear(box);
    await userEvent.type(box, "mine");
    mocks.acceptProposal.mockRejectedValueOnce(new ApiError("changed", 409));
    mocks.getProposal.mockResolvedValue({ ...PROPOSAL, revision: 4, text: "theirs" });
    await userEvent.click(await button("Accept"));
    expect(await screen.findByText("theirs")).toBeVisible();
    expect(box).toHaveValue("mine");
    expect(await button("Accept")).toBeDisabled();
    await userEvent.type(box, " and theirs");
    await userEvent.click(await button("Accept"));
    expect(mocks.acceptProposal.mock.calls[1]?.[2]).toMatchObject({
      revision: 4,
      text: "mine and theirs",
    });
  });

  it("asks before leaving an edited text", async () => {
    open();
    await userEvent.click(await button("Edit the text"));
    await userEvent.type(screen.getByRole("textbox"), "6");
    await userEvent.click(screen.getByRole("link", { name: "All proposals" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("textbox")).toHaveValue(`${PROPOSAL.text}6`);
  });

  it("can't accept what it can't compare", async () => {
    open({ current_version: null, current_text: null, problem: "invalid UTF-8" });
    expect(await screen.findByText(/invalid UTF-8/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Accept" })).toBeNull();
    expect(await button("Reject")).toBeEnabled();
  });

  it("gives the focus back when a rejection is cancelled", async () => {
    open();
    await userEvent.click(await button("Reject"));
    await userEvent.click(await button("Cancel"));
    expect(await button("Reject")).toHaveFocus();
  });

  it("rejects with a reason", async () => {
    open();
    await userEvent.click(await button("Reject"));
    expect(await button("Reject")).toBeDisabled();
    await userEvent.type(screen.getByRole("textbox"), "Not true");
    await userEvent.click(await button("Reject"));
    expect(mocks.rejectProposal).toHaveBeenCalledWith(null, 7, {
      revision: 3,
      reason: "Not true",
    });
  });

  it("lets its author change and withdraw it, not accept it", async () => {
    auth.username = "bob";
    open({}, "propose");
    await userEvent.click(await button("Edit the text"));
    expect(screen.queryByRole("button", { name: "Accept" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Reject" })).toBeNull();
    await userEvent.type(screen.getByRole("textbox"), "6");
    await userEvent.click(await button("Save the proposal"));
    expect(mocks.reviseProposal).toHaveBeenCalledWith(null, 7, {
      revision: 3,
      version: "v1",
      text: `${PROPOSAL.text}6`,
    });
    await userEvent.click(await button("Withdraw"));
    expect(mocks.withdrawProposal).not.toHaveBeenCalled();
    const dialog = screen.getByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Withdraw" }));
    expect(mocks.withdrawProposal).toHaveBeenCalledWith(null, 7);
  });

  it("says why it was rejected, and offers nothing more", async () => {
    open({ state: "rejected", decided_by: "ann", reason: "Not true" });
    expect(await screen.findByText(/Not true/)).toBeVisible();
    expect(screen.getByText(/Rejected by ann/)).toBeVisible();
    expect(screen.queryByRole("button")).toBeNull();
  });
});

describe("ProposalsPage", () => {
  it("lists what waits and what was decided", async () => {
    mocks.listVaults.mockResolvedValue([makeVaultInfo("notes", { is_default: true })]);
    mocks.getProposals.mockImplementation(async (_vault, state) =>
      state === "open"
        ? { total: 4, proposals: [PROPOSAL] }
        : {
            total: 1,
            proposals: [{ ...PROPOSAL, id: 8, state: "accepted", decided_by: "ann" }],
          },
    );
    renderWithVault(<ProposalsPage />, { path: "/proposals" });
    const [waiting] = await screen.findAllByRole("link", { name: "a.md" });
    expect(waiting).toHaveAttribute("href", "/proposals/7");
    expect(screen.getByText("Showing the last 1 of 4.")).toBeVisible();
    expect(screen.getByText("Accepted by ann")).toBeVisible();
  });
});
