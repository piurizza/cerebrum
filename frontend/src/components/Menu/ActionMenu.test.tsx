import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { ActionMenu } from "./ActionMenu";

const rename = vi.fn();
const remove = vi.fn();
const button = () => screen.getByRole("button", { name: "Note actions" });

function renderMenu() {
  return render(
    <>
      <ActionMenu
        label="Note actions"
        actions={[
          { label: "Rename", onSelect: rename, isDisabled: true, hint: "Save first" },
          { label: "Copy path", onSelect: vi.fn() },
          { label: "Delete", onSelect: remove, isDanger: true },
        ]}
      />
      <p>outside</p>
    </>,
  );
}

it("is used with the keyboard alone", async () => {
  renderMenu();
  button().focus();
  await userEvent.keyboard("{Enter}");
  expect(button()).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("menuitem", { name: /Rename/ })).toHaveFocus();
  await userEvent.keyboard("{ArrowUp}");
  expect(screen.getByRole("menuitem", { name: "Delete" })).toHaveFocus();
  await userEvent.keyboard("{ArrowDown}{ArrowDown}");
  expect(screen.getByRole("menuitem", { name: "Copy path" })).toHaveFocus();
  await userEvent.keyboard("{End}{Enter}");

  expect(remove).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("menu")).toBeNull();
  expect(button()).toHaveFocus();
});

it("says why an action can't be used, and doesn't do it", async () => {
  renderMenu();
  await userEvent.click(button());
  await userEvent.click(screen.getByRole("menuitem", { name: /Rename.*Save first/ }));
  expect(rename).not.toHaveBeenCalled();
  expect(screen.getByRole("menu")).toBeVisible();
});

it("closes with Escape, and on a tap elsewhere", async () => {
  renderMenu();
  await userEvent.click(button());
  await userEvent.keyboard("{Escape}");
  expect(screen.queryByRole("menu")).toBeNull();
  expect(button()).toHaveFocus();

  await userEvent.click(button());
  await userEvent.click(screen.getByText("outside"));
  expect(screen.queryByRole("menu")).toBeNull();
});
