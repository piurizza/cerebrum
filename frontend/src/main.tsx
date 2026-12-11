import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { RouterProvider } from "react-router-dom";
import { router } from "./App.tsx";
import { AuthProvider } from "./context/AuthContext";
import { OfflineProvider } from "./context/OfflineContext";
import { ThemeProvider } from "./context/ThemeContext";
import "@fontsource-variable/atkinson-hyperlegible-next/wght.css";
import "@fontsource-variable/atkinson-hyperlegible-next/wght-italic.css";
import "./index.css";
import { wasSessionEstablished } from "./lib/sessionEstablished";
import { MAIN_VAULT } from "./lib/vaultRef";
import { loadVaultSettings } from "./lib/vaultSettings";
import { syncOnAppStart } from "./offline/sync";

// The service worker is now registered by `ReloadPrompt` (mounted in
// RootLayout) via `useRegisterSW` -- `registerType: "prompt"` needs a
// single `virtual:pwa-register` consumer that also owns the update toast,
// so the standalone `registerSW()` call that used to live here was removed
// (U8 / R14). Registration still happens on first render, unconditionally
// and above the auth gate.

// Proactively caches *every* vault this account can see (R11) -- not just
// notes the user opens -- while there's a live connection, so a later connection loss can show
// the complete last-synced vault instead of an error screen (R1). Fired
// once here, on successful load, not on a timer (KTD3 -- confirmed
// out-of-scope for this feature): this covers both a fresh desktop-app
// launch and a browser reload, which is every point this app "loads".
// Fire-and-forget -- `syncAllVaults()` never throws (see its own docstring)
// and must not delay the initial render below.
//
// This module-load call alone never authenticates -- there's no access
// token yet on a fresh /login page load, so it 401s and gives up
// harmlessly. `AuthContext.login()` fires it again on a successful login
// for exactly that reason (2026-09-08 fix): without that second call, a
// fresh login-then-browse-then-offline session had nothing proactively
// cached, only whichever individual notes were opportunistically cached
// by ordinary navigation. This call still matters on its own for a
// reload while already authenticated (a valid refresh-token cookie makes
// its internal 401-retry succeed).
//
// Deliberately UNCONDITIONAL, not gated on `navigator.onLine` -- an
// earlier version checked it here as a "why race a sync we already know
// is doomed" optimization, but `navigator.onLine` is read at module-load
// time, before the very first paint, and real WebKitGTK testing (the
// Tauri desktop app) showed it can still report stale/inaccurate state
// this early -- silently skipping the sync for the entire session even
// though the app is genuinely online a moment later, with nothing to
// retry it. `syncAllVaults()`'s own failure handling already
// covers the case where this call turns out to be genuinely offline --
// a fast, harmless failed fetch, not a real cost worth an early-exit
// optimization that can silently disable the feature.
//
// With no session on record it first deletes other vaults' offline copies,
// as logout does, and syncs the main vault only -- unless a provider
// sign-in lands on this load (`?oidc=1`, read here before AuthContext
// strips it), which syncs every vault like any login. See syncOnAppStart.
void syncOnAppStart(
  wasSessionEstablished(),
  new URLSearchParams(window.location.search).get("oidc") === "1",
);
// The server's vault folder settings (lib/vaultSettings.ts) load the same
// way, for the same reasons: fire-and-forget, never throws, re-fired by
// `AuthContext.login()`, and harmlessly 401s on a fresh /login load.
void loadVaultSettings(MAIN_VAULT);

const rootElement = document.getElementById("root");
if (!rootElement) {
  throw new Error("Root element not found");
}

createRoot(rootElement).render(
  <StrictMode>
    <ThemeProvider>
      <OfflineProvider>
        <AuthProvider>
          <RouterProvider router={router} />
        </AuthProvider>
      </OfflineProvider>
    </ThemeProvider>
  </StrictMode>,
);
