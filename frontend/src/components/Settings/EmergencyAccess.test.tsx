import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { EmergencyAccess as Access } from "../../types/auth";

const mocks = vi.hoisted(() => ({
  listEmergencyAccess: vi.fn<(vault: string) => Promise<Access[]>>(),
  takeEmergencyAccess: vi.fn<(...args: unknown[]) => Promise<Access[]>>(),
  endEmergencyAccess: vi.fn<(...args: unknown[]) => Promise<void>>(),
}));
vi.mock("../../api/client", async () => ({
  ...(await vi.importActual<typeof import("../../api/client")>("../../api/client")),
  ...mocks,
}));

import { EmergencyAccess } from "./EmergencyAccess";

const TAKEN: Access = {
  user_id: 1,
  username: "root",
  is_mine: true,
  is_active: true,
  reason: "Ana is ill",
  granted_at: "2026-12-01T10:00:00Z",
  expires_at: "2026-12-01T12:00:00Z",
};

beforeEach(() => {
  mocks.listEmergencyAccess.mockReset().mockResolvedValue([]);
  mocks.takeEmergencyAccess.mockReset().mockResolvedValue([TAKEN]);
  mocks.endEmergencyAccess.mockReset().mockResolvedValue(undefined);
});

describe("EmergencyAccess", () => {
  it("takes a reason and a time", async () => {
    render(<EmergencyAccess vault="hr" canTake />);
    await userEvent.click(
      await screen.findByRole("button", { name: "Emergency access to hr..." }),
    );
    const read = screen.getByRole("button", { name: "Read this vault" });
    expect(read).toBeDisabled();
    await userEvent.type(screen.getByRole("textbox"), "Ana is ill");
    await userEvent.selectOptions(screen.getByRole("combobox"), "4 hours");
    await userEvent.click(read);
    expect(mocks.takeEmergencyAccess).toHaveBeenCalledWith("hr", "Ana is ill", 4);
    expect(await screen.findByText(/Reads this vault until/)).toBeVisible();
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it("offers it to an admin while another one has it", async () => {
    mocks.listEmergencyAccess.mockResolvedValue([{ ...TAKEN, is_mine: false }]);
    render(<EmergencyAccess vault="hr" canTake />);
    expect(await screen.findByText(/Ana is ill/)).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Emergency access to hr..." }),
    ).toBeVisible();
  });

  it("shows an owner who reads it, and ends it", async () => {
    mocks.listEmergencyAccess
      .mockResolvedValueOnce([TAKEN])
      .mockResolvedValue([{ ...TAKEN, is_active: false }]);
    render(<EmergencyAccess vault="hr" canTake={false} />);
    expect(await screen.findByText(/Ana is ill/)).toBeVisible();
    await userEvent.click(
      screen.getByRole("button", { name: "End the emergency access of root to hr" }),
    );
    expect(mocks.endEmergencyAccess).toHaveBeenCalledWith("hr", 1);
    expect(
      await screen.findByText(/Could read this vault from.*Ana is ill/),
    ).toBeVisible();
    expect(screen.queryByRole("button")).toBeNull();
  });
});
