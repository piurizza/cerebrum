import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import { ThemeProvider } from "../../context/ThemeContext";
import { AppearanceSection } from "./AppearanceSection";

beforeEach(() => {
  try {
    window.localStorage.clear();
  } catch {
    // not needed by these tests
  }
});

function renderSection() {
  return render(<AppearanceSection />, { wrapper: ThemeProvider });
}

describe("AppearanceSection", () => {
  it("lists three light and three dark themes, the current one selected", () => {
    renderSection();

    const light = screen.getByRole("group", { name: "Light" });
    const dark = screen.getByRole("group", { name: "Dark" });
    expect(within(light).getAllByRole("radio")).toHaveLength(3);
    expect(within(dark).getAllByRole("radio")).toHaveLength(3);
    // No stored choice and no dark OS preference: the default light theme.
    expect(within(light).getByRole("radio", { name: /Parchment/ })).toBeChecked();
  });

  it("applies a theme as soon as it is picked and remembers it", async () => {
    renderSection();

    await userEvent.click(screen.getByRole("radio", { name: /Midnight/ }));

    expect(screen.getByRole("radio", { name: /Midnight/ })).toBeChecked();
    expect(screen.getByRole("radio", { name: /Parchment/ })).not.toBeChecked();
    expect(document.documentElement.dataset.theme).toBe("midnight");
    expect(window.localStorage.getItem("cerebrum-theme")).toBe("midnight");
  });

  it("tells the two high-contrast themes apart by their group", () => {
    renderSection();

    const light = screen.getByRole("group", { name: "Light" });
    const dark = screen.getByRole("group", { name: "Dark" });
    expect(within(light).getByRole("radio", { name: /High contrast/ })).toHaveAttribute(
      "value",
      "hc-light",
    );
    expect(within(dark).getByRole("radio", { name: /High contrast/ })).toHaveAttribute(
      "value",
      "hc-dark",
    );
  });
});
