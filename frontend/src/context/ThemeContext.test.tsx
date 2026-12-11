import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ThemeProvider, useTheme } from "./ThemeContext";

function Consumer() {
  const { theme, toggleTheme } = useTheme();
  return (
    <button type="button" onClick={toggleTheme}>
      {theme}
    </button>
  );
}

function themeColors(): string[] {
  return [
    ...document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]'),
  ].map((m) => m.content);
}

beforeEach(() => {
  document.head.innerHTML = `
    <meta name="theme-color" content="#000000" />
    <meta name="theme-color" content="#000000" media="(prefers-color-scheme: light)" />
    <meta name="theme-color" content="#000000" media="(prefers-color-scheme: dark)" />
  `;
  try {
    window.localStorage.clear();
  } catch {
    // storage may be unavailable in some runners -- the tests below don't rely on it
  }
});

afterEach(() => {
  document.head.innerHTML = "";
});

describe("ThemeProvider theme-color sync (U7)", () => {
  it("mounts without throwing (reads prefers-color-scheme via the matchMedia stub)", () => {
    expect(() => render(<Consumer />, { wrapper: ThemeProvider })).not.toThrow();
  });

  it("sets every theme-color meta to the current theme on mount", () => {
    render(<Consumer />, { wrapper: ThemeProvider });
    // The matchMedia stub reports no match -> osPreference() is "light".
    expect(themeColors()).toEqual(["#f4ede0", "#f4ede0", "#f4ede0"]);
  });

  it("updates every theme-color meta when the theme is toggled", async () => {
    render(<Consumer />, { wrapper: ThemeProvider });
    expect(screen.getByRole("button")).toHaveTextContent("light");

    await act(() => userEvent.click(screen.getByRole("button")));

    expect(screen.getByRole("button")).toHaveTextContent("dark");
    expect(themeColors()).toEqual(["#26221d", "#26221d", "#26221d"]);
  });
});

function Picker() {
  const { theme, themeId, setThemeId, toggleTheme } = useTheme();
  return (
    <>
      <p data-testid="state">{`${themeId}/${theme}`}</p>
      <button type="button" onClick={() => setThemeId("midnight")}>
        midnight
      </button>
      <button type="button" onClick={() => setThemeId("paper")}>
        paper
      </button>
      <button type="button" onClick={() => setThemeId("nonsense")}>
        nonsense
      </button>
      <button type="button" onClick={toggleTheme}>
        toggle
      </button>
    </>
  );
}

const state = () => screen.getByTestId("state").textContent;

describe("ThemeProvider themes", () => {
  it("applies a chosen theme to the root, the status bar and storage", async () => {
    render(<Picker />, { wrapper: ThemeProvider });

    await act(() => userEvent.click(screen.getByText("midnight")));

    expect(state()).toBe("midnight/dark");
    expect(document.documentElement.dataset.theme).toBe("midnight");
    expect(document.documentElement.style.colorScheme).toBe("dark");
    expect(themeColors()).toEqual(["#141a24", "#141a24", "#141a24"]);
    expect(window.localStorage.getItem("cerebrum-theme")).toBe("midnight");
  });

  it("restores the stored theme, including the old light and dark values", () => {
    window.localStorage.setItem("cerebrum-theme", "paper");
    const { unmount } = render(<Picker />, { wrapper: ThemeProvider });
    expect(state()).toBe("paper/light");
    unmount();

    window.localStorage.setItem("cerebrum-theme", "dark");
    render(<Picker />, { wrapper: ThemeProvider });
    expect(state()).toBe("dark/dark");
  });

  it("ignores a stored or requested theme it does not know", async () => {
    window.localStorage.setItem("cerebrum-theme", "gone");
    render(<Picker />, { wrapper: ThemeProvider });
    expect(state()).toBe("light/light");

    await act(() => userEvent.click(screen.getByText("nonsense")));

    expect(state()).toBe("light/light");
  });

  it("toggles to the last theme used in the other mode", async () => {
    render(<Picker />, { wrapper: ThemeProvider });
    await act(() => userEvent.click(screen.getByText("midnight")));
    await act(() => userEvent.click(screen.getByText("paper")));
    expect(state()).toBe("paper/light");

    await act(() => userEvent.click(screen.getByText("toggle")));
    expect(state()).toBe("midnight/dark");

    await act(() => userEvent.click(screen.getByText("toggle")));
    expect(state()).toBe("paper/light");
  });

  it("toggles to the default theme of a mode that was never chosen", async () => {
    window.localStorage.setItem("cerebrum-theme", "paper");
    window.localStorage.removeItem("cerebrum-theme-last-dark");
    render(<Picker />, { wrapper: ThemeProvider });

    await act(() => userEvent.click(screen.getByText("toggle")));

    expect(state()).toBe("dark/dark");
  });
});
