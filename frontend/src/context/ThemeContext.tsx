import type { ReactNode } from "react";
import {
  createContext,
  useCallback,
  useContext,
  useLayoutEffect,
  useState,
} from "react";
import { setThemeColor } from "../lib/themeColor";
import { DEFAULT_THEME, findTheme, THEMES, type ThemeMode } from "../lib/themes";

interface ThemeContextValue {
  /** Light or dark: what the editor, diagrams and graph follow. */
  theme: ThemeMode;
  /** The chosen colour theme (see `lib/themes.ts`). */
  themeId: string;
  setThemeId: (id: string) => void;
  /** Switch between light and dark, to the last theme used in the other
   * mode. */
  toggleTheme: () => void;
}

const ThemeContext = createContext<ThemeContextValue | null>(null);

// `light` and `dark` were the only stored values before there were more
// themes, and they are still the ids of the two original ones.
const STORAGE_KEY = "cerebrum-theme";
// The last theme chosen in each mode, so the Light/Dark button returns to it.
const LAST_KEY: Record<ThemeMode, string> = {
  light: "cerebrum-theme-last-light",
  dark: "cerebrum-theme-last-dark",
};

function osPreference(): ThemeMode {
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

// This runs on every app's very first render (ThemeProvider is the
// outermost provider, and there's no ErrorBoundary anywhere) -- storage
// access can throw (Safari's "Block all cookies", enterprise storage
// policies, a sandboxed iframe embed without allow-same-origin), and an
// uncaught throw here would blank the whole app with no recovery path. Every
// read and write is guarded and falls back to the defaults.
function readStored(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStored(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Persistence is a nice-to-have: the theme still applies for this
    // session via the DOM attribute, it just won't survive a reload.
  }
}

function initialThemeId(): string {
  const stored = readStored(STORAGE_KEY);
  if (findTheme(stored)) return stored as string;
  return DEFAULT_THEME[osPreference()];
}

function lastUsed(mode: ThemeMode): string {
  const stored = readStored(LAST_KEY[mode]);
  const theme = findTheme(stored);
  return theme && theme.mode === mode ? theme.id : DEFAULT_THEME[mode];
}

/** The per-device colour theme, persisted across reloads. Sets a
 * `data-theme` attribute on the document root; index.css pairs it with one
 * `:root[data-theme="<id>"]` block per theme that overrides every token to a
 * literal value -- a `[data-theme]` attribute selector on `:root` has
 * higher specificity than the bare `:root` rule that declares the
 * `light-dark()` defaults, so this deterministically wins regardless of OS
 * preference. Still sets `color-scheme` to the theme's mode, so native UA
 * chrome (scrollbars, form controls) matches. Falls back to the OS
 * preference only on first load, before any explicit choice has been
 * stored -- once chosen, the explicit choice always wins. */
export function ThemeProvider({ children }: { children: ReactNode }) {
  const [themeId, setThemeIdState] = useState<string>(initialThemeId);
  const mode = findTheme(themeId)?.mode ?? "light";

  // Before the effects of what is inside, some of which read the colours
  // back from the page (the graph).
  useLayoutEffect(() => {
    document.documentElement.dataset.theme = themeId;
    document.documentElement.style.colorScheme = mode;
    setThemeColor(themeId);
    writeStored(STORAGE_KEY, themeId);
    writeStored(LAST_KEY[mode], themeId);
  }, [themeId, mode]);

  const setThemeId = useCallback((id: string) => {
    if (THEMES.some((theme) => theme.id === id)) setThemeIdState(id);
  }, []);

  const toggleTheme = useCallback(() => {
    setThemeIdState((current) => {
      const currentMode = findTheme(current)?.mode ?? "light";
      return lastUsed(currentMode === "dark" ? "light" : "dark");
    });
  }, []);

  return (
    <ThemeContext.Provider value={{ theme: mode, themeId, setThemeId, toggleTheme }}>
      {children}
    </ThemeContext.Provider>
  );
}

export function useTheme(): ThemeContextValue {
  const context = useContext(ThemeContext);
  if (!context) {
    throw new Error("useTheme must be used within a ThemeProvider");
  }
  return context;
}
