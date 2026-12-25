import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

const mockReset = vi.fn<(token: string, password: string) => Promise<string>>();
vi.mock("../api/client", async () => ({
  ...(await vi.importActual<typeof import("../api/client")>("../api/client")),
  resetPassword: (token: string, password: string) => mockReset(token, password),
}));

import { ResetPasswordPage } from "./ResetPasswordPage";

function open(hash: string) {
  window.history.replaceState(null, "", `/reset-password${hash}`);
  const router = createMemoryRouter(
    [
      { path: "/reset-password", element: <ResetPasswordPage /> },
      { path: "/login", element: <p>login page</p> },
    ],
    { initialEntries: ["/reset-password"] },
  );
  render(<RouterProvider router={router} />);
  return router;
}

async function fill(first: string, second: string) {
  await userEvent.type(screen.getByLabelText("New password"), first);
  await userEvent.type(screen.getByLabelText("The same again"), second);
  await userEvent.click(screen.getByRole("button", { name: "Set password" }));
}

beforeEach(() => {
  mockReset.mockReset().mockResolvedValue("bob");
});

describe("ResetPasswordPage", () => {
  it("sets the password with the link's token and goes to the log in page", async () => {
    const router = open("#secret");
    expect(window.location.hash).toBe("");
    await fill("a-new-password", "a-new-password");
    expect(mockReset).toHaveBeenCalledWith("secret", "a-new-password");
    expect(await screen.findByText("login page")).toBeVisible();
    expect(router.state.location.state).toEqual({
      passwordReset: true,
      username: "bob",
    });
  });

  it("asks for the same password twice", async () => {
    open("#secret");
    await fill("a-new-password", "a-new-pasword");
    expect(screen.getByRole("alert")).toHaveTextContent("not the same");
    expect(mockReset).not.toHaveBeenCalled();
  });

  it("says why a link is refused, or not complete", async () => {
    mockReset.mockRejectedValue(new Error("This link is used up"));
    open("#secret");
    await fill("a-new-password", "a-new-password");
    expect(await screen.findByRole("alert")).toHaveTextContent("used up");
  });

  it("can't do anything without a token", () => {
    open("");
    expect(screen.getByRole("alert")).toHaveTextContent("not complete");
    expect(screen.getByRole("button", { name: "Set password" })).toBeDisabled();
  });

  it("takes another link opened in the same tab", async () => {
    open("");
    window.history.replaceState(null, "", "/reset-password#whole");
    fireEvent(window, new HashChangeEvent("hashchange"));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(window.location.hash).toBe("");
    await fill("a-new-password", "a-new-password");
    expect(mockReset).toHaveBeenCalledWith("whole", "a-new-password");
  });
});
