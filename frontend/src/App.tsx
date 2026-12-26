import type { ReactNode } from "react";
import { useEffect, useRef, useState } from "react";
import {
  createBrowserRouter,
  Link,
  Navigate,
  NavLink,
  Outlet,
  Route,
  Routes,
  useLocation,
} from "react-router-dom";
import { Icon, type IconName } from "./components/Icon";
import { IosInstallHint } from "./components/IosInstallHint";
import {
  NoteBrowser,
  type NoteBrowserHandle,
} from "./components/NoteBrowser/NoteBrowser";
import { OfflineBanner } from "./components/OfflineBanner";
import { ReadOnlyBanner } from "./components/ReadOnlyBanner";
import { ReloadPrompt } from "./components/ReloadPrompt";
import { VaultSwitcher } from "./components/VaultSwitcher";
import { VaultUnavailableBanner } from "./components/VaultUnavailableBanner";
import { useAuth } from "./context/AuthContext";
import { NotesProvider, useNotes } from "./context/NotesContext";
import { useOffline } from "./context/OfflineContext";
import { TagSelectionProvider } from "./context/TagSelectionContext";
import { useTheme } from "./context/ThemeContext";
import { useVault, useVaults, VaultProvider } from "./context/VaultContext";
import { useZenMode, ZenModeProvider } from "./context/ZenModeContext";
import { useVaultReadOnly } from "./hooks/useCanWrite";
import { useFocusTrap } from "./hooks/useFocusTrap";
import { useHomeNote } from "./hooks/useHomeNote";
import { MOBILE_QUERY, useMediaQuery } from "./hooks/useMediaQuery";
import { vaultRoute } from "./lib/routes";
import { currentVaultInfo, vaultKey } from "./lib/vaultRef";
import { BoardPage } from "./pages/BoardPage";
import { GraphViewPage } from "./pages/GraphViewPage";
import { HomePage } from "./pages/HomePage";
import { LoginPage } from "./pages/LoginPage";
import { NoteViewPage } from "./pages/NoteViewPage";
import { ProposalPage } from "./pages/ProposalPage";
import { ProposalsPage } from "./pages/ProposalsPage";
import { RegisterPage } from "./pages/RegisterPage";
import { ResetPasswordPage } from "./pages/ResetPasswordPage";
import { ReviewPage } from "./pages/ReviewPage";
import { SettingsPage } from "./pages/SettingsPage";
import { StartPage } from "./pages/StartPage";
import { TasksPage } from "./pages/TasksPage";

/** Gates its children behind `isAuthenticated`, redirecting to `/login`
 * otherwise -- the idiomatic react-router-dom v7 pattern for a protected
 * route. Rendering the note/graph/settings shell only inside this wrapper
 * also means `NotesProvider` (nested inside, below) never mounts -- and so
 * never fires its mount-time `listNotes()` call -- for an unauthenticated
 * visitor, avoiding a console-error storm of 401s on first load. */
function RequireAuth({ children }: { children: ReactNode }) {
  const { isAuthenticated } = useAuth();
  if (!isAuthenticated) {
    return <Navigate to="/login" replace />;
  }
  return <>{children}</>;
}

/** The pages every vault has, at the same addresses under the vault's base:
 * `/` for the main vault, `/v/<name>/` for the others (R8). */
const VAULT_PAGES = [
  <Route key="home" index element={<StartPage />} />,
  <Route key="tags" path="tags" element={<HomePage />} />,
  <Route key="notes" path="notes/*" element={<NoteViewPage />} />,
  <Route key="graph" path="graph" element={<GraphViewPage />} />,
  <Route key="tasks" path="tasks" element={<TasksPage />} />,
  <Route key="board" path="board" element={<BoardPage />} />,
  <Route key="review" path="review" element={<ReviewPage />} />,
  <Route key="proposals" path="proposals" element={<ProposalsPage />} />,
  <Route key="proposal" path="proposals/:id" element={<ProposalPage />} />,
];

/** Everything below the vault: keyed by it, so switching vaults starts the
 * note list, tag selection and pages afresh. The key only changes once the
 * address does, which an editor's unsaved-changes guard holds back until
 * the user has answered it (AE4). */
export function VaultShell() {
  const vault = useVault();
  return (
    <NotesProvider key={vaultKey(vault)}>
      <ZenModeProvider>
        <AppShell />
      </ZenModeProvider>
    </NotesProvider>
  );
}

function PageLink({
  to,
  icon,
  end = false,
  children,
}: {
  to: string;
  icon: IconName;
  end?: boolean;
  children: ReactNode;
}) {
  return (
    <NavLink
      to={to}
      end={end}
      className={({ isActive }) => (isActive ? "is-active" : undefined)}
    >
      <Icon name={icon} />
      <span>{children}</span>
    </NavLink>
  );
}

export function AppShell() {
  const { logout } = useAuth();
  const vault = useVault();
  const homeNote = useHomeNote();
  const { shownName, vaults } = useVaults();
  const info = currentVaultInfo(vaults, vault);
  const waiting = info?.open_proposals ?? 0;
  const showsProposals = info?.role === "propose" || waiting > 0;
  const { isZen } = useZenMode();
  const isMobile = useMediaQuery(MOBILE_QUERY);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const drawerRef = useRef<HTMLElement>(null);
  const hamburgerRef = useRef<HTMLButtonElement>(null);
  const browserRef = useRef<NoteBrowserHandle>(null);
  // Whether the drawer was opened to search.
  const wantsSearch = useRef(false);
  const { theme, toggleTheme } = useTheme();
  const themeLabel = theme === "dark" ? "Use a light theme" : "Use a dark theme";
  const { isOffline } = useOffline();
  const { loading, error } = useNotes();
  const vaultReadOnly = useVaultReadOnly();
  const location = useLocation();

  // Navigating (a nav link, a note, the graph) closes an open drawer. The
  // body reads no dependency -- it must simply re-fire whenever the path
  // changes, which is exactly the array the exhaustive-deps lint wants to
  // shrink to `[]` (that would run it once and never close on nav).
  // biome-ignore lint/correctness/useExhaustiveDependencies: must re-fire on every pathname change
  useEffect(() => {
    setDrawerOpen(false);
  }, [location.pathname]);

  // Growing past the breakpoint dissolves the drawer concept: drop any
  // open state so the sidebar reverts cleanly to its docked desktop form.
  useEffect(() => {
    if (!isMobile) setDrawerOpen(false);
  }, [isMobile]);

  const isDrawerOnTop = useFocusTrap(drawerRef, isMobile && drawerOpen, () =>
    wantsSearch.current
      ? (drawerRef.current?.querySelector<HTMLElement>(".search-box-input") ?? null)
      : null,
  );

  // Escape closes the drawer, but not under a dialog opened from it. Focus return to the hamburger is handled by
  // useFocusTrap's restore (the hamburger is focused before we open, so it
  // is the trap's captured trigger).
  useEffect(() => {
    if (!isMobile || !drawerOpen) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && isDrawerOnTop) setDrawerOpen(false);
    }
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [isMobile, drawerOpen, isDrawerOnTop]);

  // Inert the sidebar when Zen mode has collapsed it, or when it is an
  // off-canvas drawer that is currently closed -- never for a merely
  // "closed drawer" at desktop width, which would inert the docked sidebar.
  const sidebarHidden = isZen || (isMobile && !drawerOpen);
  const sidebarClass = ["app-sidebar", isZen && "is-zen", drawerOpen && "is-open"]
    .filter(Boolean)
    .join(" ");

  return (
    // Above both the sidebar and <Routes>, so the tags picked in the search
    // box and on the front page are one selection that survives navigation.
    <TagSelectionProvider>
      <div className="app-layout">
        {/* Mobile-only chrome (index.css hides it at desktop widths). The
          wordmark lives here on mobile; the drawer keeps nav + browser +
          Log out only. */}
        <header className="app-topbar">
          <button
            type="button"
            ref={hamburgerRef}
            className="app-hamburger"
            aria-label="Menu"
            aria-expanded={drawerOpen}
            aria-controls="app-sidebar"
            onClick={() => {
              // Focus first so the trap captures the hamburger as its
              // restore target on open, and so a pointer toggle-to-close
              // still lands focus somewhere sane.
              hamburgerRef.current?.focus();
              wantsSearch.current = false;
              setDrawerOpen((open) => !open);
            }}
          >
            <span aria-hidden="true">☰</span>
          </button>
          <Link to={vaultRoute(vault, "/")} className="app-topbar-brand">
            Cerebrum
          </Link>
          {shownName !== null && <span className="app-topbar-vault">{shownName}</span>}
        </header>

        {drawerOpen && (
          <button
            type="button"
            className="drawer-backdrop"
            aria-label="Close menu"
            onClick={() => setDrawerOpen(false)}
          />
        )}

        {/* Zen mode only collapses the sidebar visually (width/opacity in
          index.css) -- without `inert`/`aria-hidden`, every nav link,
          search box, tag filter, note, and Logout stays keyboard- and
          screen-reader-reachable while invisible. `inert` (React 19) drops
          it from both the tab order and the accessibility tree; `aria-
          hidden` covers browsers where `inert` isn't yet respected by
          assistive tech. The same treatment applies to the closed drawer
          on mobile. */}
        <aside
          id="app-sidebar"
          ref={drawerRef}
          className={sidebarClass}
          aria-label="Menu"
          inert={sidebarHidden}
          aria-hidden={sidebarHidden}
        >
          <div className="app-title">
            <Link to={vaultRoute(vault, "/")}>Cerebrum</Link>
          </div>
          <nav className="app-nav" aria-label="Pages">
            {/* `end`, or every route would mark Home active. Home opens the
              vault's start note when it has one; otherwise the front page is
              the tag browser, which keeps the tags picked there, so this is the
              way back to them. With a start note, the Tags link is. */}
            <PageLink to={vaultRoute(vault, "/")} icon="home" end>
              Home
            </PageLink>
            <PageLink to={vaultRoute(vault, "/tasks")} icon="tasks">
              Tasks
            </PageLink>
            <PageLink to={vaultRoute(vault, "/board")} icon="board">
              Board
            </PageLink>
            <PageLink to={vaultRoute(vault, "/review")} icon="review">
              Review
            </PageLink>
            {homeNote !== "" && (
              <PageLink to={vaultRoute(vault, "/tags")} icon="tags">
                Tags
              </PageLink>
            )}
            <PageLink to={vaultRoute(vault, "/graph")} icon="graph">
              Graph
            </PageLink>
            {showsProposals && (
              <PageLink to={vaultRoute(vault, "/proposals")} icon="proposals">
                Proposals{waiting > 0 && ` (${waiting})`}
              </PageLink>
            )}
          </nav>
          <VaultSwitcher />
          <NoteBrowser ref={browserRef} />
          <div className="app-sidebar-foot">
            <PageLink to="/settings" icon="settings">
              Settings
            </PageLink>
            <button
              type="button"
              className="btn btn-sm btn-icon"
              aria-label={themeLabel}
              title={themeLabel}
              onClick={toggleTheme}
            >
              <Icon name={theme === "dark" ? "sun" : "moon"} />
            </button>
            <button type="button" className="btn btn-sm" onClick={logout}>
              Log out
            </button>
          </div>
        </aside>
        <main className="app-main" inert={isMobile && drawerOpen}>
          <VaultUnavailableBanner />
          <OfflineBanner />
          <ReadOnlyBanner />
          <IosInstallHint />
          <Routes>
            <Route path="/">{VAULT_PAGES}</Route>
            <Route path="/v/:vault">{VAULT_PAGES}</Route>
            <Route path="/settings" element={<SettingsPage />} />
          </Routes>
        </main>

        {/* The pages and actions used most, in reach of a thumb. index.css
          shows it on a phone only, and not while a note is edited. */}
        {isMobile && !isZen && (
          <nav className="app-bottombar" aria-label="Shortcuts" inert={drawerOpen}>
            <PageLink to={vaultRoute(vault, "/")} icon="home" end>
              Home
            </PageLink>
            <button
              type="button"
              onClick={(event) => {
                event.currentTarget.focus();
                wantsSearch.current = true;
                setDrawerOpen(true);
              }}
            >
              <Icon name="search" />
              Search
            </button>
            {!vaultReadOnly && (
              <button
                type="button"
                // As for the button in the drawer, which has the reasons.
                disabled={isOffline || loading || error !== null}
                onClick={(event) => {
                  event.currentTarget.focus();
                  browserRef.current?.startNewNote();
                }}
              >
                <Icon name="plus" />
                New
              </button>
            )}
            <PageLink to={vaultRoute(vault, "/tasks")} icon="tasks">
              Tasks
            </PageLink>
            <PageLink to={vaultRoute(vault, "/board")} icon="board">
              Board
            </PageLink>
          </nav>
        )}
      </div>
    </TagSelectionProvider>
  );
}

/** Pathless root layout: replaces `AppRoutes`'s old pre-`<Routes>` `loading`
 * gate, which has no equivalent in a data router's route tree (see KTD1).
 * Blocks rendering every route until the initial silent-refresh attempt
 * resolves one way or the other -- otherwise an unauthenticated visitor
 * would flash the authenticated shell (and its mount-time `listNotes()`
 * 401) before the redirect to `/login` kicks in.
 *
 * This gate now only fires for a genuine first-load with no session on
 * record: a browser that has logged in before seeds `loading=false` from
 * its `sessionEstablished` marker (KTD-B) and renders the cached app
 * immediately, with `AuthProvider`'s mount effect reconciling in the
 * background. */
export function RootLayout() {
  const { loading } = useAuth();
  return (
    <>
      {/* Above the auth gate on purpose: registering the service worker
          (ReloadPrompt owns the single `useRegisterSW`) must not depend on
          being logged in, or a logged-out visit stops precaching the
          offline shell. The toast still renders inside the themed tree. */}
      <ReloadPrompt />
      {loading ? <p className="loading-indicator">Loading...</p> : <Outlet />}
    </>
  );
}

export const router = createBrowserRouter([
  {
    element: <RootLayout />,
    children: [
      { path: "/login", element: <LoginPage /> },
      { path: "/register", element: <RegisterPage /> },
      { path: "/reset-password", element: <ResetPasswordPage /> },
      {
        path: "/*",
        element: (
          <RequireAuth>
            <VaultProvider>
              <VaultShell />
            </VaultProvider>
          </RequireAuth>
        ),
      },
    ],
  },
]);
