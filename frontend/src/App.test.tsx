import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { setCachedHomeNote, setCachedVaultReadOnly } from "./test/factories";

const mockIsZen = vi.fn<() => boolean>(() => false);

vi.mock("./context/AuthContext", () => ({
  useAuth: () => ({ logout: vi.fn() }),
}));
vi.mock("./context/ZenModeContext", () => ({
  useZenMode: () => ({ isZen: mockIsZen(), toggleZen: vi.fn() }),
  ZenModeProvider: ({ children }: { children: React.ReactNode }) => children,
}));
const mockIsOffline = vi.fn<() => boolean>(() => false);
vi.mock("./components/OfflineBanner", () => ({
  OfflineBanner: () =>
    mockIsOffline() ? <p role="status">offline banner stub</p> : null,
}));
vi.mock("./context/OfflineContext", () => ({
  useOffline: () => ({ isOffline: mockIsOffline() }),
}));
const mockNotes = vi.fn(() => ({ loading: false, error: null as string | null }));
vi.mock("./context/NotesContext", () => ({
  useNotes: () => mockNotes(),
  NotesProvider: ({ children }: { children: React.ReactNode }) => children,
}));
vi.mock("./components/IosInstallHint", () => ({ IosInstallHint: () => null }));
// Uncontrolled input: its value survives parent re-renders but not an
// unmount -- exactly the signal for "the drawer subtree is hidden with
// CSS, never conditionally rendered".
const startNewNote = vi.fn();
vi.mock("./components/NoteBrowser/NoteBrowser", () => ({
  NoteBrowser: ({ ref }: { ref: React.RefObject<unknown> }) => {
    ref.current = { startNewNote };
    return (
      <input
        aria-label="note-search-stub"
        className="search-box-input"
        defaultValue=""
      />
    );
  },
}));
vi.mock("./pages/GraphViewPage", () => ({
  GraphViewPage: () => <div>graph page</div>,
}));
vi.mock("./pages/TasksPage", () => ({
  TasksPage: () => <div>tasks page</div>,
}));
vi.mock("./pages/SettingsPage", () => ({
  SettingsPage: () => <div>settings page</div>,
}));
vi.mock("./pages/NoteViewPage", () => ({
  NoteViewPage: () => <div>note page</div>,
}));
// The real front page reads useNotes(), and these tests mount no
// NotesProvider.
vi.mock("./pages/HomePage", () => ({ HomePage: () => <div>tag browser page</div> }));
vi.mock("./pages/StartPage", () => ({ StartPage: () => <div>home page</div> }));

import { AppShell } from "./App";
import { ThemeProvider } from "./context/ThemeContext";

function setViewport(isMobile: boolean) {
  window.matchMedia = ((query: string) => ({
    matches: isMobile && query.includes("max-width: 768px"),
    media: query,
    onchange: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(() => false),
  })) as unknown as typeof window.matchMedia;
}

function renderShell(path = "/") {
  return render(
    <ThemeProvider>
      <MemoryRouter initialEntries={[path]}>
        <AppShell />
      </MemoryRouter>
    </ThemeProvider>,
  );
}

const sidebar = () => document.getElementById("app-sidebar") as HTMLElement;
const menu = () => screen.getByRole("button", { name: "Menu" });

afterEach(() => {
  setCachedHomeNote(null);
  mockIsZen.mockReturnValue(false);
  mockIsOffline.mockReturnValue(false);
  setCachedVaultReadOnly(null);
  setViewport(false);
});

describe("AppShell mobile drawer (U2)", () => {
  it("toggles the drawer and tracks aria-expanded on the hamburger", async () => {
    setViewport(true);
    renderShell();

    expect(menu()).toHaveAttribute("aria-expanded", "false");
    expect(sidebar().className).not.toContain("is-open");

    await userEvent.click(menu());
    expect(menu()).toHaveAttribute("aria-expanded", "true");
    expect(sidebar().className).toContain("is-open");

    await userEvent.click(menu());
    expect(menu()).toHaveAttribute("aria-expanded", "false");
    expect(sidebar().className).not.toContain("is-open");
  });

  it("closes on navigation and returns focus to the hamburger", async () => {
    setViewport(true);
    renderShell();

    await userEvent.click(menu());
    expect(sidebar().className).toContain("is-open");

    await userEvent.click(screen.getByRole("link", { name: "Graph" }));

    expect(sidebar().className).not.toContain("is-open");
    expect(document.activeElement).toBe(menu());
  });

  it("closes on Escape and returns focus to the hamburger", async () => {
    setViewport(true);
    renderShell();

    await userEvent.click(menu());
    await userEvent.keyboard("{Escape}");

    expect(sidebar().className).not.toContain("is-open");
    expect(document.activeElement).toBe(menu());
  });

  it("closes on backdrop click; backdrop and hamburger have accessible names", async () => {
    setViewport(true);
    renderShell();

    await userEvent.click(menu());
    const backdrop = screen.getByRole("button", { name: "Close menu" });
    expect(backdrop).toHaveAccessibleName("Close menu");
    expect(menu()).toHaveAccessibleName("Menu");

    await userEvent.click(backdrop);

    expect(sidebar().className).not.toContain("is-open");
    expect(document.activeElement).toBe(menu());
  });

  it("inerts the closed drawer on mobile but never on desktop", async () => {
    setViewport(true);
    const { unmount } = renderShell();

    expect(sidebar().hasAttribute("inert")).toBe(true);
    expect(sidebar().getAttribute("aria-hidden")).toBe("true");

    await userEvent.click(menu());
    expect(sidebar().hasAttribute("inert")).toBe(false);
    expect(sidebar().getAttribute("aria-hidden")).toBe("false");

    unmount();

    setViewport(false);
    renderShell();
    // Desktop: docked sidebar, never inert regardless of drawer state.
    expect(sidebar().hasAttribute("inert")).toBe(false);
    expect(sidebar().getAttribute("aria-hidden")).toBe("false");
  });

  it("inerts the sidebar in Zen mode", () => {
    mockIsZen.mockReturnValue(true);
    setViewport(false);
    renderShell();

    expect(sidebar().className).toContain("is-zen");
    expect(sidebar().hasAttribute("inert")).toBe(true);
  });

  it("keeps NoteBrowser mounted across an open/close cycle", async () => {
    setViewport(true);
    renderShell();

    const search = screen.getByLabelText("note-search-stub");
    await userEvent.type(search, "graph theory");
    expect(search).toHaveValue("graph theory");

    await userEvent.click(menu());
    await userEvent.click(screen.getByRole("button", { name: "Close menu" }));

    expect(screen.getByLabelText("note-search-stub")).toHaveValue("graph theory");
  });
});

describe("AppShell banners", () => {
  it("stacks the read-only banner under the offline banner when both apply", () => {
    setViewport(false);
    mockIsOffline.mockReturnValue(true);
    setCachedVaultReadOnly(true);

    renderShell();

    const banners = screen.getAllByRole("status");
    expect(banners.map((banner) => banner.textContent)).toEqual([
      "offline banner stub",
      "This vault is read-only",
    ]);
  });

  it("shows no read-only banner on a writable vault", () => {
    setViewport(false);
    setCachedVaultReadOnly(false);

    renderShell();

    expect(screen.queryByText("This vault is read-only")).toBeNull();
  });
});

describe("AppShell way home", () => {
  it("returns to the front page from the Home link", async () => {
    setViewport(false);
    renderShell("/graph");

    const home = screen.getByRole("link", { name: "Home" });
    expect(home).not.toHaveAttribute("aria-current");

    await userEvent.click(home);

    expect(screen.getByText("home page")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Home" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(screen.getByRole("link", { name: "Graph" })).not.toHaveAttribute(
      "aria-current",
    );
  });

  it("links the wordmark in the sidebar and the phone's top bar to the front page", () => {
    setViewport(false);
    renderShell("/tasks");

    const wordmarks = screen.getAllByRole("link", { name: "Cerebrum" });
    expect(wordmarks).toHaveLength(2);
    for (const link of wordmarks) expect(link).toHaveAttribute("href", "/");
  });
});

describe("AppShell start note", () => {
  it("has no Tags link when the vault has no home note", () => {
    renderShell();

    expect(screen.queryByRole("link", { name: "Tags" })).not.toBeInTheDocument();
    expect(screen.getByText("home page")).toBeInTheDocument();
  });

  it("links Tags to the tag browser when the vault has a home note", async () => {
    setCachedHomeNote("index.md");
    renderShell();

    const tags = screen.getByRole("link", { name: "Tags" });
    expect(tags).toHaveAttribute("href", "/tags");

    await userEvent.click(tags);

    expect(screen.getByText("tag browser page")).toBeInTheDocument();
    expect(tags).toHaveAttribute("aria-current", "page");
  });

  it("serves the tag browser at /tags without a home note too", () => {
    renderShell("/tags");

    expect(screen.getByText("tag browser page")).toBeInTheDocument();
  });
});

describe("AppShell bottom bar", () => {
  const bar = () => screen.queryByRole("navigation", { name: "Shortcuts" });

  it("is there on a phone only, and not in Zen mode", () => {
    setViewport(false);
    const { unmount } = renderShell();
    expect(bar()).toBeNull();
    unmount();

    setViewport(true);
    mockIsZen.mockReturnValue(true);
    const zen = renderShell();
    expect(bar()).toBeNull();
    zen.unmount();

    mockIsZen.mockReturnValue(false);
    renderShell();
    expect(bar()).toBeVisible();
  });

  it("opens the drawer at the search box, and the menu button at its top", async () => {
    setViewport(true);
    renderShell();
    const search = screen.getByRole("button", { name: "Search" });
    await userEvent.click(search);
    expect(sidebar()).toHaveClass("is-open");
    expect(screen.getByLabelText("note-search-stub")).toHaveFocus();

    await userEvent.keyboard("{Escape}");
    expect(search).toHaveFocus();
    await userEvent.click(menu());
    expect(screen.getByLabelText("note-search-stub")).not.toHaveFocus();
  });

  it("starts a note, which a read-only vault has no button for", async () => {
    setViewport(true);
    const { unmount } = renderShell();
    await userEvent.click(screen.getByRole("button", { name: "New" }));
    expect(startNewNote).toHaveBeenCalledTimes(1);
    unmount();

    // Without the list of notes it couldn't tell what is there already.
    mockNotes.mockReturnValueOnce({ loading: false, error: "Failed" });
    const failed = renderShell();
    expect(screen.getByRole("button", { name: "New" })).toBeDisabled();
    failed.unmount();

    setCachedVaultReadOnly(true);
    renderShell();
    expect(screen.queryByRole("button", { name: "New" })).toBeNull();
  });
});

describe("AppShell theme button", () => {
  it("switches between light and dark", async () => {
    setViewport(false);
    renderShell();
    await userEvent.click(screen.getByRole("button", { name: "Use a dark theme" }));
    expect(document.documentElement.dataset.theme).toBe("dark");
    await userEvent.click(screen.getByRole("button", { name: "Use a light theme" }));
    expect(document.documentElement.dataset.theme).toBe("light");
  });
});
