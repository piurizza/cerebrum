import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SettingsTabList } from "./SettingsTabs";

const TABS = [
  { id: "account", label: "Account" },
  { id: "access", label: "Access" },
  { id: "server", label: "Server" },
];

const original = Object.getOwnPropertyDescriptor(
  HTMLElement.prototype,
  "scrollIntoView",
);

function stubScroll() {
  const scroll = vi.fn(function (this: HTMLElement) {
    return this.id;
  });
  HTMLElement.prototype.scrollIntoView = scroll;
  return scroll;
}

function Harness({ initial }: { initial: string }) {
  const [active, setActive] = useState(initial);
  return <SettingsTabList tabs={TABS} active={active} onSelect={setActive} />;
}

afterEach(() => {
  if (original)
    Object.defineProperty(HTMLElement.prototype, "scrollIntoView", original);
  else Reflect.deleteProperty(HTMLElement.prototype, "scrollIntoView");
});

describe("SettingsTabList", () => {
  it("scrolls the active tab into view on mount, so a deep link shows it", () => {
    const scroll = stubScroll();

    render(<Harness initial="server" />);

    expect(scroll).toHaveBeenCalledTimes(1);
    expect(scroll.mock.contexts[0]).toBe(screen.getByRole("tab", { name: "Server" }));
    expect(scroll).toHaveBeenCalledWith({ block: "nearest", inline: "nearest" });
  });

  it("scrolls the newly selected tab into view when the selection changes", async () => {
    const scroll = stubScroll();
    render(<Harness initial="account" />);
    scroll.mockClear();

    await userEvent.click(screen.getByRole("tab", { name: "Access" }));

    expect(scroll).toHaveBeenCalledTimes(1);
    expect(scroll.mock.contexts[0]).toBe(screen.getByRole("tab", { name: "Access" }));
  });

  it("renders without scrollIntoView, as in jsdom", () => {
    Reflect.deleteProperty(HTMLElement.prototype, "scrollIntoView");

    render(<Harness initial="server" />);

    expect(screen.getByRole("tab", { name: "Server" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });
});
