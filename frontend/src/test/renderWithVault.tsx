import { render } from "@testing-library/react";
import type { ReactNode } from "react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { OfflineProvider } from "../context/OfflineContext";
import { ThemeProvider } from "../context/ThemeContext";
import { VaultProvider } from "../context/VaultContext";
import type { VaultInfo } from "../types/vault";

/** A vault as `GET /api/vaults` lists it: writable, markdown links, folder
 * present, from the settings, unless overridden. `role` follows `read_only`
 * unless given, and `status` follows `ok`. */
export function makeVaultInfo(
  name: string,
  overrides: Partial<VaultInfo> = {},
): VaultInfo {
  return {
    name,
    is_default: false,
    read_only: false,
    role: overrides.read_only ? "read" : "write",
    // The management level follows the role unless a test says otherwise
    // (a read-only vault caps `role` and leaves this alone).
    manages:
      overrides.role === "owner" || overrides.role === "maintainer"
        ? overrides.role
        : null,
    link_format: "markdown",
    note_problems: 0,
    open_proposals: 0,
    history: false,
    logs_reads: false,
    ok: true,
    status: overrides.ok === false ? "unavailable" : "ready",
    source: "env",
    ...overrides,
  };
}

/** Renders `ui` under a real `VaultProvider` at `path`, inside a data
 * router (so `useBlocker` works) with the offline and theme providers the
 * app mounts above it. The caller mocks `listVaults()` and whatever else
 * `ui` fetches. Returns the router, to read or drive the address. */
export function renderWithVault(ui: ReactNode, { path = "/" }: { path?: string } = {}) {
  const router = createMemoryRouter(
    [{ path: "/*", element: <VaultProvider>{ui}</VaultProvider> }],
    { initialEntries: [path] },
  );
  const result = render(
    <ThemeProvider>
      <OfflineProvider>
        <RouterProvider router={router} />
      </OfflineProvider>
    </ThemeProvider>,
  );
  return { router, ...result };
}
