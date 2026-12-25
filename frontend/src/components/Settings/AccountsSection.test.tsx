import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { makeAccount } from "../../test/factories";

const api = vi.hoisted(() => ({
  createPasswordReset: vi.fn(),
  deactivateAccount: vi.fn(),
  eraseAccount: vi.fn(),
  reactivateAccount: vi.fn(),
}));
vi.mock("../../api/client", async () => ({
  ...(await vi.importActual<typeof import("../../api/client")>("../../api/client")),
  ...api,
}));
vi.mock("../../context/AuthContext", () => ({ useAuth: () => ({ username: "root" }) }));

import { AccountsSection } from "./AccountsSection";

const onChanged = vi.fn();
const ACCOUNTS = [
  makeAccount(1, "root", { is_admin: true }),
  makeAccount(2, "ana"),
  makeAccount(3, "bob", { is_active: false }),
  makeAccount(4, "kc", { has_password: false }),
  makeAccount(5, "erased-5", { is_active: false, is_erased: true }),
];

function button(name: string) {
  return screen.queryByRole("button", { name });
}

async function confirm(label: string) {
  const dialog = screen.getByRole("dialog");
  await userEvent.click(within(dialog).getByRole("button", { name: label }));
}

beforeEach(() => {
  for (const mock of Object.values(api)) mock.mockReset().mockResolvedValue(undefined);
  onChanged.mockReset();
  render(<AccountsSection accounts={ACCOUNTS} onChanged={onChanged} />);
});

describe("AccountsSection", () => {
  it("offers each account what fits it", () => {
    expect(button("Deactivate root")).toBeNull();
    expect(button("Reset the password of root")).toBeNull();
    expect(button("Reset the password of ana")).toBeVisible();
    expect(button("Reactivate ana")).toBeNull();
    expect(button("Reset the password of bob")).toBeNull();
    expect(button("Erase bob")).toBeVisible();
    expect(button("Reset the password of kc")).toBeNull();
    expect(screen.queryAllByRole("button", { name: /erased-5/ })).toHaveLength(0);
  });

  it("makes a link that holds the token after the #", async () => {
    api.createPasswordReset.mockResolvedValue({
      token: "abc",
      expires_at: "2026-12-26T10:00:00Z",
    });
    await userEvent.click(screen.getByLabelText("Reset the password of ana"));
    await confirm("Make a link");
    expect(api.createPasswordReset).toHaveBeenCalledWith(2);
    expect(
      await screen.findByText(`${window.location.origin}/reset-password#abc`),
    ).toBeVisible();
  });

  it("reactivates at once, and erases after a question", async () => {
    await userEvent.click(screen.getByLabelText("Reactivate bob"));
    expect(api.reactivateAccount).toHaveBeenCalledWith(3);
    await userEvent.click(screen.getByLabelText("Erase bob"));
    expect(api.eraseAccount).not.toHaveBeenCalled();
    await confirm("Erase for good");
    expect(api.eraseAccount).toHaveBeenCalledWith(3);
    expect(onChanged).toHaveBeenCalledTimes(2);
  });

  it("keeps the question open with the server's refusal", async () => {
    api.deactivateAccount.mockRejectedValue(new Error("the last admin"));
    await userEvent.click(screen.getByLabelText("Deactivate ana"));
    await confirm("Deactivate");
    expect(await screen.findByRole("alert")).toHaveTextContent("the last admin");
    expect(onChanged).not.toHaveBeenCalled();
  });
});
