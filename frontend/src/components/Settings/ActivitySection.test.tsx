import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { makeAccount } from "../../test/factories";
import { makeVaultInfo } from "../../test/renderWithVault";
import type { ActivityEntry, ActivityPage } from "../../types/auth";
import type { VaultInfo } from "../../types/vault";

const mockGetActivity =
  vi.fn<(filters: object, cursor?: number | null) => Promise<ActivityPage>>();
const mockDownload = vi.fn<(filters: object) => Promise<Blob>>();
const mockListVaults = vi.fn<() => Promise<VaultInfo[]>>();
vi.mock("../../api/client", async () => {
  const actual =
    await vi.importActual<typeof import("../../api/client")>("../../api/client");
  return {
    ...actual,
    getActivity: (filters: object, cursor?: number | null) =>
      mockGetActivity(filters, cursor),
    downloadActivityCsv: (filters: object) => mockDownload(filters),
    listVaults: () => mockListVaults(),
  };
});

import { ApiError } from "../../api/client";
import { ActivitySection } from "./ActivitySection";

const ACCOUNTS = [
  makeAccount(1, "alpha-lead", { is_admin: true }),
  makeAccount(2, "beta-member"),
  makeAccount(3, "agent-alpha", { can_sign_in: false }),
];

function entry(id: number, overrides: Partial<ActivityEntry> = {}): ActivityEntry {
  return {
    id,
    at: "2026-03-01T10:00:00+00:00",
    user_id: 1,
    username: "alpha-lead",
    user_active: true,
    token_id: null,
    token_name: null,
    token_revoked_at: null,
    channel: "web",
    vault: "alpha",
    action: "edit",
    path: "plans/roadmap.md",
    detail: null,
    ...overrides,
  };
}

function page(entries: ActivityEntry[], overrides: Partial<ActivityPage> = {}) {
  return {
    entries,
    next_cursor: null,
    enabled: true,
    retention_days: null,
    ...overrides,
  };
}

const originalTz = process.env.TZ;

beforeEach(() => {
  mockGetActivity.mockReset().mockResolvedValue(page([entry(1)]));
  mockDownload.mockReset().mockResolvedValue(new Blob(["time\n"]));
  mockListVaults
    .mockReset()
    .mockResolvedValue([
      makeVaultInfo("alpha", { is_default: true }),
      makeVaultInfo("beta"),
    ]);
  URL.createObjectURL = vi.fn(() => "blob:activity");
  URL.revokeObjectURL = vi.fn();
});

afterEach(() => {
  if (originalTz === undefined) delete process.env.TZ;
  else process.env.TZ = originalTz;
});

describe("ActivitySection", () => {
  it("lists entries with the account, token, channel, vault, action and path", async () => {
    mockGetActivity.mockResolvedValue(
      page([
        entry(2, {
          channel: "api",
          token_id: 7,
          token_name: "agent-alpha-key",
          action: "create",
        }),
        entry(1),
      ]),
    );

    render(<ActivitySection accounts={ACCOUNTS} />);

    const rows = await screen.findAllByRole("row");
    expect(rows).toHaveLength(3);
    const first = within(rows[1]);
    expect(first.getByText("agent-alpha-key")).toBeInTheDocument();
    expect(first.getByText("api")).toBeInTheDocument();
    expect(first.getByText("create")).toBeInTheDocument();
    expect(first.getByText("plans/roadmap.md")).toBeInTheDocument();
    expect(within(rows[2]).getByText("session")).toBeInTheDocument();
  });

  it("shows loading first, then the empty message for an empty range", async () => {
    mockGetActivity.mockResolvedValue(page([]));

    render(<ActivitySection accounts={ACCOUNTS} />);

    expect(screen.getByText(/loading activity/i)).toBeInTheDocument();
    expect(await screen.findByText("No activity in this range")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("shows an error with a retry that loads again", async () => {
    mockGetActivity.mockRejectedValueOnce(new ApiError("database is busy", 500));
    const user = userEvent.setup();

    render(<ActivitySection accounts={ACCOUNTS} />);

    expect(await screen.findByRole("alert")).toHaveTextContent("database is busy");
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("table")).toBeInTheDocument();
  });

  it("hides itself from a member (403)", async () => {
    mockGetActivity.mockRejectedValue(new ApiError("Admin privileges required", 403));

    const { container } = render(<ActivitySection accounts={ACCOUNTS} />);

    await waitFor(() => expect(mockGetActivity).toHaveBeenCalled());
    await waitFor(() => expect(container).toBeEmptyDOMElement());
  });

  it("narrows by vault, account and dates", async () => {
    const user = userEvent.setup();
    render(<ActivitySection accounts={ACCOUNTS} />);
    await screen.findByRole("table");
    await screen.findByRole("option", { name: "beta" });

    await user.selectOptions(screen.getByLabelText("Vault"), "beta");
    await user.selectOptions(screen.getByLabelText("Account"), "2");
    await user.type(screen.getByLabelText("From"), "2026-03-01");
    await user.type(screen.getByLabelText("To"), "2026-03-02");

    await waitFor(() => {
      const [filters] = mockGetActivity.mock.calls.at(-1) ?? [];
      expect(filters).toEqual({
        vault: "beta",
        userId: 2,
        since: new Date(2026, 2, 1).toISOString(),
        // The "to" day is included: the range ends where the next day starts.
        until: new Date(2026, 2, 3).toISOString(),
      });
    });
  });

  it("pages older entries in with the cursor", async () => {
    mockGetActivity
      .mockResolvedValueOnce(page([entry(2, { path: "newer.md" })], { next_cursor: 2 }))
      .mockResolvedValueOnce(page([entry(1, { path: "older.md" })]));
    const user = userEvent.setup();

    render(<ActivitySection accounts={ACCOUNTS} />);
    await user.click(await screen.findByRole("button", { name: "Load older entries" }));

    expect(await screen.findByText("older.md")).toBeInTheDocument();
    expect(screen.getByText("newer.md")).toBeInTheDocument();
    expect(mockGetActivity).toHaveBeenLastCalledWith({}, 2);
    expect(
      screen.queryByRole("button", { name: "Load older entries" }),
    ).not.toBeInTheDocument();
  });

  it("shows who read what", async () => {
    render(<ActivitySection accounts={[]} />);
    await userEvent.selectOptions(
      await screen.findByLabelText("Show"),
      "Who read what",
    );
    await waitFor(() =>
      expect(mockGetActivity.mock.lastCall?.[0]).toEqual({ action: "read" }),
    );
  });

  it("loads again with the same filters when the settings were saved", async () => {
    mockGetActivity.mockResolvedValue(page([entry(1)], { enabled: false }));
    const { rerender } = render(<ActivitySection accounts={ACCOUNTS} />);
    await screen.findByRole("status");
    const filters = mockGetActivity.mock.lastCall?.[0];

    mockGetActivity.mockResolvedValue(page([entry(1)]));
    rerender(<ActivitySection accounts={ACCOUNTS} settingsVersion={1} />);

    await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
    expect(mockGetActivity).toHaveBeenCalledTimes(2);
    expect(mockGetActivity.mock.lastCall?.[0]).toEqual(filters);
  });

  it("says the log is off above earlier entries, which stay downloadable", async () => {
    mockGetActivity.mockResolvedValue(page([entry(1)], { enabled: false }));
    const user = userEvent.setup();

    render(<ActivitySection accounts={ACCOUNTS} />);

    const notice = await screen.findByRole("status");
    expect(notice).toHaveTextContent("Activity log is off");
    expect(notice).toHaveTextContent("turned on in Instance settings above");
    expect(notice).not.toHaveTextContent("CEREBRUM_ACTIVITY_LOG");
    const table = screen.getByRole("table");
    expect(
      notice.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Download CSV" }));
    await waitFor(() => expect(mockDownload).toHaveBeenCalled());
  });

  it("names a revoked token with its date and a deactivated account", async () => {
    mockGetActivity.mockResolvedValue(
      page([
        entry(1, {
          username: "beta-member",
          user_active: false,
          channel: "api",
          token_id: 4,
          token_name: "old-key",
          token_revoked_at: "2026-03-02T12:00:00+00:00",
        }),
      ]),
    );

    render(<ActivitySection accounts={ACCOUNTS} />);

    const date = new Date("2026-03-02T12:00:00+00:00").toLocaleDateString();
    expect(await screen.findByText(`old-key (revoked ${date})`)).toBeInTheDocument();
    expect(screen.getByText("beta-member (deactivated)")).toBeInTheDocument();
  });

  it("shows what a settings entry changed, in words, under its action", async () => {
    mockGetActivity.mockResolvedValue(
      page([
        entry(1, {
          action: "settings.changed",
          path: null,
          detail: { field: "activity_retention_days", old: null, new: 0 },
        }),
        entry(2, {
          action: "settings.changed",
          path: null,
          detail: { field: "activity_log", old: false, new: true },
        }),
        entry(3, {
          action: "settings.changed",
          path: null,
          detail: { field: "timezone", old: "Europe/Rome", new: "server" },
        }),
        entry(4, {
          action: "vault.preferences_changed",
          path: null,
          detail: { field: "link_format", old: "markdown", new: "wikilink" },
        }),
        entry(5, {
          action: "vault.preferences_changed",
          path: null,
          detail: { field: "home_note", old: "Start.md", new: null },
        }),
      ]),
    );

    render(<ActivitySection accounts={ACCOUNTS} />);

    expect(
      await screen.findByText("Activity log retention: not set → Kept forever"),
    ).toBeInTheDocument();
    expect(screen.getByText("Activity log: Off → On")).toBeInTheDocument();
    expect(
      screen.getByText("Time zone: Europe/Rome → Server's zone"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Link format: Markdown links → Wikilinks"),
    ).toBeInTheDocument();
    expect(screen.getByText("Home note: Start.md → not set")).toBeInTheDocument();
  });

  it("shows no change line for an action that only has ids in its detail", async () => {
    mockGetActivity.mockResolvedValue(
      page([entry(1, { action: "token-created", detail: { token_id: 4 } })]),
    );

    render(<ActivitySection accounts={ACCOUNTS} />);

    await screen.findByText("token-created");
    expect(document.querySelector(".activity-change")).toBeNull();
    expect(screen.queryByText(/token_id/)).toBeNull();
  });

  it("shows times in the browser's time zone, keeping UTC in the markup", async () => {
    process.env.TZ = "Asia/Tokyo";
    mockGetActivity.mockResolvedValue(
      page([entry(1, { at: "2026-03-01T23:30:00+00:00" })]),
    );

    render(<ActivitySection accounts={ACCOUNTS} />);

    const time = await screen.findByText(
      new Date("2026-03-01T23:30:00+00:00").toLocaleString(),
    );
    expect(time).toHaveAttribute("datetime", "2026-03-01T23:30:00+00:00");
    expect(time.textContent).toContain("8:30");
    expect(time.textContent).not.toContain("23:30");
  });

  it("downloads the CSV with the current filters, showing progress", async () => {
    let finish: (blob: Blob) => void = () => {};
    mockDownload.mockReturnValue(new Promise<Blob>((resolve) => (finish = resolve)));
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => {});
    const user = userEvent.setup();
    render(<ActivitySection accounts={ACCOUNTS} />);
    await screen.findByRole("table");
    await screen.findByRole("option", { name: "beta" });
    await user.selectOptions(screen.getByLabelText("Vault"), "beta");

    await user.click(screen.getByRole("button", { name: "Download CSV" }));

    const busy = await screen.findByRole("button", { name: "Preparing download..." });
    expect(busy).toBeDisabled();
    expect(mockDownload).toHaveBeenCalledWith({ vault: "beta" });
    finish(new Blob(["time\n"]));
    await screen.findByRole("button", { name: "Download CSV" });
    expect(click).toHaveBeenCalledTimes(1);
    click.mockRestore();
  });

  it("turns a failed download into an inline error", async () => {
    mockDownload.mockRejectedValue(new ApiError("Not allowed", 403));
    const user = userEvent.setup();
    render(<ActivitySection accounts={ACCOUNTS} />);
    await screen.findByRole("table");

    await user.click(screen.getByRole("button", { name: "Download CSV" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Could not download the log: Not allowed",
    );
    expect(screen.getByRole("button", { name: "Download CSV" })).toBeEnabled();
  });
});
