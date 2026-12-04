import react from "@vitejs/plugin-react";
import { VitePWA } from "vite-plugin-pwa";
// `defineConfig` comes from "vitest/config", not "vite" -- it re-exports
// Vite's own defineConfig merged with Vitest's `test` typing. Vite's plain
// `UserConfig` type has no `test` property, so importing from "vite" here
// would fail `tsc -b` (and therefore `npm run build`, since
// tsconfig.node.json includes this file in its build graph) the moment a
// `test` block is added below.
import { configDefaults, defineConfig } from "vitest/config";
import type { WorkboxPlugin } from "workbox-core";
import {
  API_GRAPH_CACHE,
  API_NOTES_CACHE,
  API_TASKS_CACHE,
  API_VAULTS_CACHE,
  matchGraphRequest,
  matchNotesRequest,
  matchTasksRequest,
  matchVaultListRequest,
} from "./src/offline/cacheRoutes.ts";

// Applied to every `/api` NetworkFirst rule below. NetworkFirst only falls
// back to the cache when `fetch()` itself rejects or `networkTimeoutSeconds`
// fires -- a *resolved* 5xx (backend container down, nginx still up -> 502)
// is handed to the app as-is, so the sidebar shows "Failed to load notes:
// 502" instead of the cached vault.
//
//  1. `fetchDidSucceed` throwing on a 5xx makes NetworkFirst treat it like a
//     network failure and serve the cached response (rethrowing only on a
//     genuine cache miss -- unchanged from today).
//  2. `cachedResponseWillBeUsed` then stamps every cache-served response with
//     `X-SW-Cache-Fallback: 1`. The app (`src/api/client.ts`) reads that
//     header to keep `OfflineContext.isOffline` stable while `sync.ts`'s pool
//     of proactive GETs settles during an outage -- without the marker each
//     cache hit looks like a live 200 and fires a false "back online". This
//     is safe *because* every rule using it is NetworkFirst: `cachedResponseWillBeUsed`
//     fires only on the fallback path here, never on the happy path (it would
//     be unsafe under StaleWhileRevalidate).
const apiOfflineFallbackPlugins: WorkboxPlugin[] = [
  {
    fetchDidSucceed: async ({ response }) => {
      if (response.status >= 500) {
        throw new Error("5xx -- fall back to the cached response");
      }
      return response;
    },
  },
  {
    cachedResponseWillBeUsed: async ({ cachedResponse }) => {
      if (!cachedResponse) return cachedResponse;
      const headers = new Headers(cachedResponse.headers);
      headers.set("X-SW-Cache-Fallback", "1");
      return new Response(cachedResponse.body, {
        status: cachedResponse.status,
        statusText: cachedResponse.statusText,
        headers,
      });
    },
  },
];

// https://vite.dev/config/
export default defineConfig({
  plugins: [
    react(),
    // App-shell precaching + PWA installability. A service worker is the
    // only thing that can intercept the webview's request for the app's own
    // HTML/JS/CSS when the configured server is unreachable and answer from
    // the Cache API instead; the manifest below makes the app installable
    // to a phone's home screen (over a browser-trusted origin -- see the
    // docs' Phone app and HTTPS pages).
    VitePWA({
      // `prompt`, not `autoUpdate` (KTD7): a waiting SW surfaces a Reload
      // toast (ReloadPrompt, U8) instead of silently skip-waiting and
      // reloading, which could drop an unsaved edit. `autoUpdate` also
      // never fires `needRefresh`. `injectRegister: "auto"` lets the
      // plugin wire registration through the single `useRegisterSW`
      // consumer in ReloadPrompt (the literal `false` also failed the
      // plugin's `== null` guard, so skip-waiting never engaged anyway).
      registerType: "prompt",
      injectRegister: "auto",
      // KTD9: static manifest colours cannot track the runtime theme
      // toggle, so both pin to the dark palette (which matches the app
      // icon). `<meta name="theme-color">` carries the light/dark pair and
      // is JS-updated for the toggle case (U7). `background_color` is the
      // splash colour and accepts a one-frame mismatch on the light theme.
      manifest: {
        name: "Cerebrum",
        short_name: "Cerebrum",
        id: "/",
        description:
          "A self-hosted second brain: plain-markdown notes with a graph view.",
        display: "standalone",
        start_url: "/",
        scope: "/",
        orientation: "any",
        theme_color: "#26221d",
        background_color: "#26221d",
        icons: [
          {
            src: "pwa-192x192.png",
            sizes: "192x192",
            type: "image/png",
            purpose: "any",
          },
          {
            src: "pwa-512x512.png",
            sizes: "512x512",
            type: "image/png",
            purpose: "any",
          },
          {
            src: "maskable-icon-512x512.png",
            sizes: "512x512",
            type: "image/png",
            purpose: "maskable",
          },
        ],
      },
      workbox: {
        // NOT `skipWaiting` (KTD7 stays in force -- an *update* deployed
        // while the app is open still waits for the user's manual Reload
        // via ReloadPrompt, so an in-progress edit is never dropped by a
        // silent reload). `clientsClaim` is a different, safe axis: once a
        // worker *is* active (this first-ever install, or later after the
        // user's own manual reload), it takes control of already-open
        // pages immediately instead of only future navigations. Without
        // it, confirmed live (2026-09-08): a fresh login's page is NEVER
        // claimed by the SW it just installed for the rest of that
        // session, so none of `sync.ts`'s `syncVault()` fetches -- even
        // though they succeed over the live network -- are ever seen by
        // the SW's fetch handler to get cached.
        // `navigator.serviceWorker.controller` stayed `null` through an
        // entire 15s+ online session; the vault synced (`lastSyncedAt`
        // set) but nothing was actually retrievable offline. A page
        // reload while already authenticated worked around this by
        // accident (the SW is controlling by the *next* navigation even
        // without this option) -- that's why earlier testing never caught
        // it.
        clientsClaim: true,
        // Covers the built JS/CSS/HTML plus bundled font/image assets
        // (`png,ico` so the icons precache -- R9); `dist` is Vite's build
        // output root at the time workbox scans it.
        globPatterns: ["**/*.{js,css,html,svg,png,ico,woff,woff2,ttf,eot}"],
        // Lazy chunks (today: mermaid and its diagram/layout engines, ~5 MB)
        // are cached on first use by the CacheFirst rule below instead of
        // precached, so installing or updating the PWA doesn't download
        // them for a vault that never shows a diagram. The trade-off: a
        // diagram never rendered online won't render offline.
        globIgnores: ["assets/lazy/**"],
        // The SPA navigation fallback serves index.html for unknown routes;
        // exclude `/api/*` so an offline API request fails (and hits the
        // NetworkFirst rules below) instead of resolving to the app shell.
        navigateFallback: "index.html",
        navigateFallbackDenylist: [/^\/api\//],
        // Full-vault offline snapshot (R1): every note-list/note-content/
        // graph GET response the app makes -- both the ones `sync.ts`'s
        // proactive full-vault sync fires on a successful load and the
        // ordinary ones normal navigation triggers -- gets cached here as
        // a side effect of succeeding, so a later connection loss can
        // serve the whole last-synced vault, not just app-shell assets.
        //
        // `NetworkFirst`, not `CacheFirst` or `StaleWhileRevalidate`: a
        // live connection must always win when one is available (viewing
        // a note online should never show a stale cached copy over a
        // fresh one), and the cache is a fallback strictly for when the
        // network fails.
        //
        // `networkTimeoutSeconds: 4` (KTD4) matters specifically for the
        // "hanging, not refusing" case -- a dropped wifi connection or a
        // firewall that silently swallows packets doesn't fail fast the
        // way a refused connection does, and Workbox's `NetworkFirst`
        // waits indefinitely for the network by default. Without this,
        // that scenario would leave the offline UI (U4) stalled with no
        // signal for an unbounded time instead of falling back to the
        // cached snapshot within a few seconds.
        //
        // Matched with a function, not a plain `RegExp`/string `urlPattern`,
        // because `VITE_API_BASE_URL` can point the app at a different
        // origin than the one serving the built assets (e.g. the desktop
        // app) -- matching on `url.pathname` alone works regardless of
        // origin, whereas a `RegExp` tested against the full URL would
        // silently stop matching the moment the origin isn't the SW's own.
        runtimeCaching: [
          {
            // Content-hashed file names, so a cached chunk is never stale.
            urlPattern: ({ url, request }) =>
              request.method === "GET" && url.pathname.startsWith("/assets/lazy/"),
            handler: "CacheFirst",
            options: {
              cacheName: "lazy-chunks",
              expiration: { maxEntries: 200 },
            },
          },
          // The matchers and cache names live in src/offline/cacheRoutes.ts
          // (tested there, and shared with sync.ts's clean-up of removed
          // vaults). Each vault-scoped matcher takes the main vault's bare
          // `/api/...` path and another vault's `/api/v/<name>/...` alike,
          // into one cache per category (KTD12).
          {
            urlPattern: matchNotesRequest,
            handler: "NetworkFirst",
            options: {
              cacheName: API_NOTES_CACHE,
              networkTimeoutSeconds: 4,
              plugins: apiOfflineFallbackPlugins,
            },
          },
          {
            urlPattern: matchGraphRequest,
            handler: "NetworkFirst",
            options: {
              cacheName: API_GRAPH_CACHE,
              networkTimeoutSeconds: 4,
              plugins: apiOfflineFallbackPlugins,
            },
          },
          {
            // `since` moves every day, so the done list ignores the query
            // string: offline, the last done list loaded is better than none.
            urlPattern: matchTasksRequest,
            handler: "NetworkFirst",
            options: {
              cacheName: API_TASKS_CACHE,
              networkTimeoutSeconds: 4,
              matchOptions: { ignoreSearch: true },
              plugins: apiOfflineFallbackPlugins,
            },
          },
          {
            // The vault list, so the switcher and `/v/<name>/` pages open
            // offline.
            urlPattern: matchVaultListRequest,
            handler: "NetworkFirst",
            options: {
              cacheName: API_VAULTS_CACHE,
              networkTimeoutSeconds: 4,
              plugins: apiOfflineFallbackPlugins,
            },
          },
        ],
      },
    }),
  ],
  build: {
    rollupOptions: {
      output: {
        // Non-entry chunks only exist for dynamic imports; a folder of
        // their own lets the service worker cache them on first use
        // instead of precaching them. The one exception is workbox-window,
        // which the PWA registration imports dynamically on every start:
        // it is part of the app shell and must stay precached, or a first
        // offline start couldn't register the service worker.
        chunkFileNames: (chunk) =>
          chunk.moduleIds.some((id) => id.includes("/node_modules/workbox-window/"))
            ? "assets/[name]-[hash].js"
            : "assets/lazy/[name]-[hash].js",
      },
    },
  },
  server: {
    proxy: {
      "/api": {
        target: "http://localhost:8000",
        changeOrigin: true,
      },
    },
  },
  // `vite preview` serves the production build for the local-only Playwright
  // mobile suite; proxy its API calls to the running Docker frontend (nginx
  // -> backend) so a locally-built `dist/` can be exercised end-to-end
  // without rebuilding the frontend image.
  preview: {
    proxy: {
      "/api": {
        target: process.env.E2E_API_TARGET ?? "http://localhost:7811",
        changeOrigin: true,
      },
    },
  },
  test: {
    // Most tests render components or touch the DOM and need jsdom.
    // Pure-logic files that don't (src/lib/*.test.ts) opt out with a
    // `// @vitest-environment node` docblock instead, to skip jsdom's
    // window/document bootstrap cost where it buys nothing.
    environment: "jsdom",
    globals: false,
    setupFiles: ["./src/test/setup.ts"],
    // `e2e/` holds Playwright specs (`*.spec.ts` importing `@playwright/test`),
    // a different runner entirely -- keep Vitest from collecting them.
    exclude: [...configDefaults.exclude, "e2e/**"],
  },
});
