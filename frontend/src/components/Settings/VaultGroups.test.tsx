import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { GroupRule } from "../../types/auth";

const mocks = vi.hoisted(() => ({
  listGroupRules: vi.fn<(vault: string) => Promise<GroupRule[]>>(),
  setGroupRule: vi.fn<(...args: unknown[]) => Promise<GroupRule[]>>(),
  deleteGroupRule: vi.fn<(...args: unknown[]) => Promise<void>>(),
}));
vi.mock("../../api/client", async () => ({
  ...(await vi.importActual<typeof import("../../api/client")>("../../api/client")),
  ...mocks,
}));

import { VaultGroups } from "./VaultGroups";

const TEAM: GroupRule = { group: "/teams/hr", role: "read", members: 2 };

beforeEach(() => {
  mocks.listGroupRules.mockReset().mockResolvedValue([TEAM]);
  mocks.setGroupRule.mockReset();
  mocks.deleteGroupRule.mockReset().mockResolvedValue(undefined);
  render(<VaultGroups vault="hr" providerName="Authentik" />);
});

describe("VaultGroups", () => {
  it("changes and removes a group's rule", async () => {
    const role = await screen.findByLabelText("Role for the group /teams/hr on hr");
    expect(screen.getByText("2 accounts signed in with it")).toBeVisible();
    mocks.setGroupRule.mockResolvedValue([{ ...TEAM, role: "write" }]);
    await userEvent.selectOptions(role, "write");
    expect(mocks.setGroupRule).toHaveBeenCalledWith("hr", "/teams/hr", "write");
    expect(role).toHaveValue("write");

    await userEvent.click(
      screen.getByRole("button", { name: "Remove the group /teams/hr from hr" }),
    );
    expect(mocks.deleteGroupRule).toHaveBeenCalledWith("hr", "/teams/hr");
    expect(screen.queryByText("/teams/hr")).toBeNull();
  });

  it("adds one, and says when nobody has it", async () => {
    mocks.setGroupRule.mockResolvedValue([{ group: "x", role: "propose", members: 0 }]);
    await userEvent.type(await screen.findByLabelText("Group to add to hr"), "x");
    await userEvent.selectOptions(
      screen.getByLabelText("Role to give the group on hr"),
      "propose",
    );
    await userEvent.click(screen.getByRole("button", { name: "Add the group to hr" }));
    expect(mocks.setGroupRule).toHaveBeenCalledWith("hr", "x", "propose");
    expect(await screen.findByText(/Is its name right/)).toBeVisible();
    expect(screen.getByLabelText("Group to add to hr")).toHaveValue("");
  });

  it("doesn't change a group that is already in the list", async () => {
    await userEvent.type(
      await screen.findByLabelText("Group to add to hr"),
      " /teams/hr ",
    );
    await userEvent.click(screen.getByRole("button", { name: "Add the group to hr" }));
    expect(screen.getByRole("alert")).toHaveTextContent("already in the list");
    expect(mocks.setGroupRule).not.toHaveBeenCalled();
  });

  it("keeps what was typed when it is refused", async () => {
    mocks.setGroupRule.mockRejectedValue(new Error("No"));
    await userEvent.type(await screen.findByLabelText("Group to add to hr"), "x");
    await userEvent.click(screen.getByRole("button", { name: "Add the group to hr" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("No");
    expect(screen.getByLabelText("Group to add to hr")).toHaveValue("x");
  });
});
