import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { makeInstanceSettings } from "../../test/instanceSettings";
import { makeSettingField } from "../../test/vaultPreferences";
import type { InstanceSettings } from "../../types/auth";
import type { InstanceSettingsUpdate } from "../../types/settings";

const mockGet = vi.fn<() => Promise<InstanceSettings>>();
const mockUpdate =
  vi.fn<(change: InstanceSettingsUpdate) => Promise<InstanceSettings>>();
vi.mock("../../api/client", async () => {
  const actual =
    await vi.importActual<typeof import("../../api/client")>("../../api/client");
  return {
    ...actual,
    getInstanceSettings: () => mockGet(),
    updateInstanceSettings: (change: InstanceSettingsUpdate) => mockUpdate(change),
  };
});

const mockUseOffline = vi.fn<() => { isOffline: boolean; lastSyncedAt: null }>();
vi.mock("../../context/OfflineContext", () => ({
  useOffline: () => mockUseOffline(),
}));

import { ApiError } from "../../api/client";
import { InstanceSettingsSection } from "./InstanceSettingsSection";

type Fields = InstanceSettings["fields"];

/** Instance settings with some fields replaced, the flat values following. */
function settingsWith(fields: Partial<Fields>, rest: Partial<InstanceSettings> = {}) {
  const base = makeInstanceSettings();
  const merged = { ...base.fields, ...fields };
  const retention = merged.activity_retention_days.value;
  return makeInstanceSettings({
    activity_log: merged.activity_log.value,
    activity_retention_days: retention === 0 ? null : retention,
    fields: merged,
    ...rest,
  });
}

const stored = <T,>(value: T, fallback: T) =>
  makeSettingField(value, {
    source: "stored",
    fallback_value: fallback,
  });

beforeEach(() => {
  mockGet.mockReset().mockResolvedValue(makeInstanceSettings());
  mockUpdate.mockReset();
  mockUseOffline.mockReset().mockReturnValue({ isOffline: false, lastSyncedAt: null });
  vi.spyOn(Intl, "supportedValuesOf").mockReturnValue([
    "America/New_York",
    "Asia/Tokyo",
    "Europe/Rome",
    "Europe/Paris",
  ]);
});

async function renderSection() {
  render(<InstanceSettingsSection />);
  return screen.findByRole("region", { name: "Instance settings (admin)" });
}

describe("InstanceSettingsSection", () => {
  it("shows an admin the editable fields with what applies now", async () => {
    mockGet.mockResolvedValue(
      settingsWith({
        activity_log: stored(true, false),
        activity_retention_days: stored(30, 0),
        timezone: stored("Europe/Rome", "server"),
      }),
    );
    const section = await renderSection();

    expect(within(section).getByText("Editable here")).toBeInTheDocument();
    expect(
      within(section).getByRole("checkbox", { name: "Activity log" }),
    ).toBeChecked();
    // The box says what ticking does; its state is the tick itself.
    expect(within(section).getByText("Record activity")).toBeInTheDocument();
    expect(within(section).queryByText("Off", { selector: "label" })).toBeNull();
    expect(
      within(section).getByRole("spinbutton", { name: "Activity log retention" }),
    ).toHaveValue(30);
    expect(
      within(section).getByRole("checkbox", { name: "Keep forever" }),
    ).not.toBeChecked();
    expect(within(section).getByRole("combobox", { name: "Time zone" })).toHaveValue(
      "Europe/Rome",
    );
    expect(within(section).getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("points to the Access tab for the main vault access, unless a variable sets it", async () => {
    mockGet.mockResolvedValue(makeInstanceSettings({ main_vault_access: "read" }));
    const section = await renderSection();

    const row = within(section).getByRole("group", {
      name: "Main vault access without a rule",
    });
    expect(row).toHaveAccessibleDescription("Change it in the Access tab.");
    expect(section).not.toHaveTextContent("unless");
  });

  it("says the variable sets the main vault access when it locks it", async () => {
    mockGet.mockResolvedValue(
      makeInstanceSettings({
        main_vault_access: "read",
        main_vault_access_env_var: "CEREBRUM_MAIN_VAULT_ACCESS",
      }),
    );
    const section = await renderSection();

    const row = within(section).getByRole("group", {
      name: "Main vault access without a rule",
    });
    expect(row).toHaveAccessibleDescription(
      "Set on the server by CEREBRUM_MAIN_VAULT_ACCESS.",
    );
    expect(within(section).getByText("CEREBRUM_MAIN_VAULT_ACCESS")).toBeInTheDocument();
    expect(section).not.toHaveTextContent("Access tab");
  });

  it("groups what only the environment sets, read-only", async () => {
    mockGet.mockResolvedValue(
      makeInstanceSettings({ main_vault_access: "read", vaults_dir: "/vaults" }),
    );
    const section = await renderSection();

    expect(
      within(section).getByRole("heading", {
        name: "Set in the environment (read-only)",
      }),
    ).toBeInTheDocument();
    expect(within(section).getByText("CEREBRUM_VAULTS_DIR")).toBeInTheDocument();
    expect(within(section).getByText("/vaults")).toBeInTheDocument();
    expect(within(section).getByText("Read")).toBeInTheDocument();
    expect(section).not.toHaveTextContent("set its variable and restart");
    expect(section).toHaveTextContent("A setting that is also set in the server's");
  });

  it("shows nothing to a member and a retry when the load fails", async () => {
    mockGet.mockRejectedValue(new ApiError("Admin access required", 403));
    const { container } = render(<InstanceSettingsSection />);
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();

    mockGet.mockReset().mockRejectedValueOnce(new ApiError("boom", 500));
    mockGet.mockResolvedValue(makeInstanceSettings());
    const retry = render(<InstanceSettingsSection />);
    expect(await retry.findByRole("alert")).toHaveTextContent(
      "Could not load the instance settings: boom",
    );
    await userEvent.click(retry.getByRole("button", { name: "Retry" }));
    expect(await retry.findByRole("button", { name: "Save" })).toBeInTheDocument();
  });

  describe("a field a variable sets", () => {
    const locked = makeSettingField(true, {
      source: "env",
      env_var: "CEREBRUM_ACTIVITY_LOG",
      locked: true,
      shadowed: false,
    });

    it("shows its value and the variable, with no control", async () => {
      mockGet.mockResolvedValue(settingsWith({ activity_log: locked }));
      const section = await renderSection();

      expect(
        within(section).queryByRole("checkbox", { name: "Activity log" }),
      ).toBeNull();
      const value = within(section).getByRole("group", { name: "Activity log" });
      expect(value).toHaveTextContent("On");
      expect(value).toHaveAccessibleDescription(
        "Set on the server by CEREBRUM_ACTIVITY_LOG. Your saved value (Off) applies if CEREBRUM_ACTIVITY_LOG is removed.",
      );
      // The other fields stay editable.
      expect(
        within(section).getByRole("checkbox", { name: "Keep forever" }),
      ).toBeEnabled();
    });

    it("clears the saved value under it, with no value sent for the field itself", async () => {
      mockGet.mockResolvedValue(settingsWith({ activity_log: locked }));
      mockUpdate.mockResolvedValue(
        settingsWith({ activity_log: { ...locked, shadowed: null } }),
      );
      const section = await renderSection();

      await userEvent.click(
        within(section).getByRole("button", { name: "Clear: Activity log" }),
      );

      expect(mockUpdate).toHaveBeenCalledWith({ activity_log: null });
      await waitFor(() =>
        expect(within(section).queryByRole("button", { name: /^Clear/ })).toBeNull(),
      );
      expect(await within(section).findByRole("status")).toHaveTextContent(
        "Cleared the saved value.",
      );
    });

    it("offers no Clear when nothing is saved under it", async () => {
      mockGet.mockResolvedValue(
        settingsWith({ activity_log: { ...locked, shadowed: null } }),
      );
      const section = await renderSection();

      expect(
        within(section).getByRole("group", { name: "Activity log" }),
      ).toHaveAccessibleDescription("Set on the server by CEREBRUM_ACTIVITY_LOG.");
      expect(within(section).queryByRole("button", { name: /^Clear/ })).toBeNull();
    });

    it("says nothing can be changed when every field is locked", async () => {
      const env = (var_: string, value: never) =>
        makeSettingField(value, { source: "env", env_var: var_, locked: true });
      mockGet.mockResolvedValue(
        settingsWith({
          activity_log: env("CEREBRUM_ACTIVITY_LOG", true as never),
          activity_retention_days: env("CEREBRUM_ACTIVITY_RETENTION_DAYS", 30 as never),
          timezone: env("CEREBRUM_TIMEZONE", "Europe/Rome" as never),
          token_max_days: env("CEREBRUM_TOKEN_MAX_DAYS", 90 as never),
        }),
      );
      const section = await renderSection();

      expect(within(section).queryByRole("button", { name: "Save" })).toBeNull();
      expect(section).toHaveTextContent("The server's environment sets all of these");
      expect(
        within(section).getByRole("group", { name: "Activity log retention" }),
      ).toHaveTextContent("30 days");
    });
  });

  describe("saving", () => {
    it("sets the longest token lifetime, and clears it when emptied", async () => {
      mockGet.mockResolvedValue(settingsWith({}));
      mockUpdate.mockResolvedValue(
        settingsWith({ token_max_days: makeSettingField(90) }),
      );
      const section = await renderSection();
      const days = within(section).getByRole("textbox", {
        name: "Longest token lifetime",
      });
      const save = within(section).getByRole("button", { name: "Save" });
      await userEvent.type(days, "9e");
      await userEvent.click(save);
      expect(mockUpdate).not.toHaveBeenCalled();
      expect(
        within(section).getByText(/^Enter a whole number of days up to/),
      ).toBeVisible();
      await userEvent.clear(days);
      await userEvent.type(days, "90");
      await userEvent.click(save);
      expect(mockUpdate).toHaveBeenLastCalledWith({ token_max_days: 90 });
      await waitFor(() => expect(save).toBeDisabled());
      await userEvent.clear(days);
      await userEvent.click(save);
      expect(mockUpdate).toHaveBeenLastCalledWith({ token_max_days: 0 });
    });

    it("sends only what changed, shows Saving..., then confirms with what the server says", async () => {
      let finish: (value: InstanceSettings) => void = () => {};
      mockUpdate.mockReturnValue(
        new Promise<InstanceSettings>((resolve) => {
          finish = resolve;
        }),
      );
      const section = await renderSection();

      await userEvent.click(
        within(section).getByRole("checkbox", { name: "Activity log" }),
      );
      await userEvent.click(within(section).getByRole("button", { name: "Save" }));

      expect(mockUpdate).toHaveBeenCalledWith({ activity_log: true });
      expect(
        await within(section).findByRole("button", { name: "Saving..." }),
      ).toBeDisabled();
      finish(settingsWith({ activity_log: stored(true, false) }));

      expect(await within(section).findByRole("status")).toHaveTextContent("Saved.");
      expect(
        within(section).getByRole("checkbox", { name: "Activity log" }),
      ).toBeChecked();
      expect(within(section).getByRole("button", { name: "Save" })).toBeDisabled();
      // Now a saved value, so it can be reset.
      expect(
        within(section).getByRole("button", {
          name: "Reset to default (Off): Activity log",
        }),
      ).toBeInTheDocument();
    });

    it("keeps the edits and shows the server's reason when saving fails", async () => {
      mockUpdate.mockRejectedValue(new ApiError("unknown time zone 'Mars/Base'", 422));
      const section = await renderSection();

      await userEvent.selectOptions(
        within(section).getByRole("combobox", { name: "Time zone" }),
        "Europe/Rome",
      );
      await userEvent.click(within(section).getByRole("button", { name: "Save" }));

      expect(await within(section).findByRole("alert")).toHaveTextContent(
        "unknown time zone",
      );
      expect(within(section).getByRole("combobox", { name: "Time zone" })).toHaveValue(
        "Europe/Rome",
      );
      expect(within(section).getByRole("button", { name: "Save" })).toBeEnabled();
      expect(within(section).queryByRole("status")).toBeNull();
    });

    it("shows the server's message and reloads when a variable locked the field since the page loaded", async () => {
      mockUpdate.mockRejectedValue(
        new ApiError(
          "activity_log is set on the server by CEREBRUM_ACTIVITY_LOG: remove that variable to change it here",
          409,
        ),
      );
      const section = await renderSection();
      mockGet.mockResolvedValue(
        settingsWith({
          activity_log: makeSettingField(false, {
            source: "env",
            env_var: "CEREBRUM_ACTIVITY_LOG",
            locked: true,
          }),
        }),
      );

      await userEvent.click(
        within(section).getByRole("checkbox", { name: "Activity log" }),
      );
      await userEvent.click(within(section).getByRole("button", { name: "Save" }));

      expect(await within(section).findByRole("alert")).toHaveTextContent(
        "set on the server by CEREBRUM_ACTIVITY_LOG",
      );
      expect(
        await within(section).findByRole("group", { name: "Activity log" }),
      ).toBeInTheDocument();
      expect(mockGet).toHaveBeenCalledTimes(2);
      expect(
        within(section).queryByRole("checkbox", { name: "Activity log" }),
      ).toBeNull();

      // The edit of the field now locked is not sent with a later save.
      mockUpdate.mockClear();
      await userEvent.selectOptions(
        within(section).getByRole("combobox", { name: "Time zone" }),
        "UTC",
      );
      await userEvent.click(within(section).getByRole("button", { name: "Save" }));
      expect(mockUpdate).toHaveBeenCalledWith({ timezone: "UTC" });
    });

    it("resets a saved field by sending null", async () => {
      mockGet.mockResolvedValue(
        settingsWith({ timezone: stored("Asia/Tokyo", "server") }),
      );
      mockUpdate.mockResolvedValue(makeInstanceSettings());
      const section = await renderSection();

      await userEvent.click(
        within(section).getByRole("button", {
          name: "Reset to default (Server's zone): Time zone",
        }),
      );

      expect(mockUpdate).toHaveBeenCalledWith({ timezone: null });
      expect(await within(section).findByRole("status")).toHaveTextContent(
        "Reset to default.",
      );
      expect(within(section).getByRole("combobox", { name: "Time zone" })).toHaveValue(
        "server",
      );
      expect(within(section).queryByRole("button", { name: /^Reset/ })).toBeNull();
    });

    it("keeps other edits while a field is reset", async () => {
      mockGet.mockResolvedValue(
        settingsWith({ timezone: stored("Asia/Tokyo", "server") }),
      );
      mockUpdate.mockResolvedValue(makeInstanceSettings());
      const section = await renderSection();

      await userEvent.click(
        within(section).getByRole("checkbox", { name: "Activity log" }),
      );
      await userEvent.click(
        within(section).getByRole("button", {
          name: "Reset to default (Server's zone): Time zone",
        }),
      );

      await within(section).findByRole("status");
      expect(
        within(section).getByRole("checkbox", { name: "Activity log" }),
      ).toBeChecked();
      expect(within(section).getByRole("button", { name: "Save" })).toBeEnabled();
    });
  });

  describe("retention", () => {
    it("keeps every entry with Keep forever, and a number otherwise", async () => {
      const section = await renderSection();
      const days = within(section).getByRole("spinbutton", {
        name: "Activity log retention",
      });
      const forever = within(section).getByRole("checkbox", { name: "Keep forever" });
      expect(forever).toBeChecked();
      expect(days).toBeDisabled();
      expect(section).toHaveTextContent("Entries are kept forever.");

      mockUpdate.mockResolvedValueOnce(
        settingsWith({ activity_retention_days: stored(90, 0) }),
      );
      await userEvent.click(forever);
      await userEvent.type(days, "90");
      expect(section).toHaveTextContent(
        "Entries older than 90 days are deleted at the next prune.",
      );
      // From keeping everything to 90 days deletes entries: confirmed first.
      await userEvent.click(within(section).getByRole("button", { name: "Save" }));
      await userEvent.click(
        within(await screen.findByRole("dialog")).getByRole("button", { name: "Save" }),
      );
      expect(mockUpdate).toHaveBeenLastCalledWith({ activity_retention_days: 90 });
      expect(await within(section).findByRole("status")).toHaveTextContent("Saved.");
      expect(days).toHaveValue(90);

      // Back to keeping everything deletes nothing: no question asked.
      mockUpdate.mockResolvedValueOnce(makeInstanceSettings());
      await userEvent.click(forever);
      await userEvent.click(within(section).getByRole("button", { name: "Save" }));
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(mockUpdate).toHaveBeenLastCalledWith({ activity_retention_days: 0 });
    });

    it("asks before saving a shorter retention, and saves nothing on cancel", async () => {
      mockGet.mockResolvedValue(
        settingsWith({ activity_retention_days: stored(90, 0) }),
      );
      const section = await renderSection();

      const days = within(section).getByRole("spinbutton", {
        name: "Activity log retention",
      });
      await userEvent.clear(days);
      await userEvent.type(days, "30");
      await userEvent.click(within(section).getByRole("button", { name: "Save" }));

      const dialog = await screen.findByRole("dialog", {
        name: "Shorten activity retention",
      });
      expect(dialog).toHaveTextContent(
        "Entries older than 30 days are deleted at the next prune",
      );
      await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
      expect(mockUpdate).not.toHaveBeenCalled();
      expect(days).toHaveValue(30);
    });

    it("saves a longer retention without asking", async () => {
      mockGet.mockResolvedValue(
        settingsWith({ activity_retention_days: stored(30, 0) }),
      );
      mockUpdate.mockResolvedValue(
        settingsWith({ activity_retention_days: stored(365, 0) }),
      );
      const section = await renderSection();

      const days = within(section).getByRole("spinbutton", {
        name: "Activity log retention",
      });
      await userEvent.clear(days);
      await userEvent.type(days, "365");
      await userEvent.click(within(section).getByRole("button", { name: "Save" }));

      expect(screen.queryByRole("dialog")).toBeNull();
      expect(mockUpdate).toHaveBeenCalledWith({ activity_retention_days: 365 });
    });

    it("caps the days at 36500 and says so for a larger number", async () => {
      const section = await renderSection();
      const days = within(section).getByRole("spinbutton", {
        name: "Activity log retention",
      });
      expect(days).toHaveAttribute("max", "36500");

      await userEvent.click(
        within(section).getByRole("checkbox", { name: "Keep forever" }),
      );
      await userEvent.type(days, "36501");
      await userEvent.click(within(section).getByRole("button", { name: "Save" }));

      expect(await within(section).findByRole("alert")).toHaveTextContent(
        "Enter a whole number of days from 1 to 36500, or keep entries forever.",
      );
      expect(mockUpdate).not.toHaveBeenCalled();
    });

    it("refuses a missing number without calling the server", async () => {
      const section = await renderSection();

      await userEvent.click(
        within(section).getByRole("checkbox", { name: "Keep forever" }),
      );
      await userEvent.click(within(section).getByRole("button", { name: "Save" }));

      expect(await within(section).findByRole("alert")).toHaveTextContent(
        "Enter a whole number of days",
      );
      expect(mockUpdate).not.toHaveBeenCalled();
    });
  });

  it("keeps a save's result when an older reload answers after it", async () => {
    mockUpdate
      .mockRejectedValueOnce(new ApiError("activity_log is set on the server", 409))
      .mockResolvedValueOnce(settingsWith({ activity_log: stored(true, false) }));
    const section = await renderSection();
    // The reload the 409 asks for is slow.
    let answerReload: (value: InstanceSettings) => void = () => {};
    mockGet.mockReturnValueOnce(
      new Promise<InstanceSettings>((resolve) => {
        answerReload = resolve;
      }),
    );

    await userEvent.click(
      within(section).getByRole("checkbox", { name: "Activity log" }),
    );
    await userEvent.click(within(section).getByRole("button", { name: "Save" }));
    await within(section).findByRole("alert");
    expect(mockGet).toHaveBeenCalledTimes(2);
    await userEvent.click(within(section).getByRole("button", { name: "Save" }));
    await within(section).findByRole("status");
    expect(
      within(section).getByRole("button", { name: /^Reset to default \(Off\)/ }),
    ).toBeInTheDocument();

    // The old answer, from before the save, lands now.
    await act(async () => {
      answerReload(makeInstanceSettings());
    });

    expect(
      within(section).getByRole("checkbox", { name: "Activity log" }),
    ).toBeChecked();
    expect(
      within(section).getByRole("button", { name: /^Reset to default \(Off\)/ }),
    ).toBeInTheDocument();
  });

  it("sends a change once when Save is pressed twice at once", async () => {
    let finish: (value: InstanceSettings) => void = () => {};
    mockUpdate.mockReturnValue(
      new Promise<InstanceSettings>((resolve) => {
        finish = resolve;
      }),
    );
    const section = await renderSection();
    await userEvent.click(
      within(section).getByRole("checkbox", { name: "Activity log" }),
    );
    const save = within(section).getByRole("button", { name: "Save" });

    // Two submits before React has re-rendered the button as disabled.
    await act(async () => {
      save.click();
      save.click();
    });

    expect(mockUpdate).toHaveBeenCalledTimes(1);
    await act(async () => {
      finish(settingsWith({ activity_log: stored(true, false) }));
    });
  });

  it("asks before switching the activity log off", async () => {
    mockGet.mockResolvedValue(settingsWith({ activity_log: stored(true, false) }));
    mockUpdate.mockResolvedValue(settingsWith({ activity_log: stored(false, false) }));
    const section = await renderSection();

    await userEvent.click(
      within(section).getByRole("checkbox", { name: "Activity log" }),
    );
    await userEvent.click(within(section).getByRole("button", { name: "Save" }));

    const dialog = await screen.findByRole("dialog", {
      name: "Switch the activity log off",
    });
    expect(mockUpdate).not.toHaveBeenCalled();
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(mockUpdate).toHaveBeenCalledWith({ activity_log: false });
  });

  it("asks before a Reset that switches the activity log off", async () => {
    mockGet.mockResolvedValue(settingsWith({ activity_log: stored(true, false) }));
    mockUpdate.mockResolvedValue(makeInstanceSettings());
    const section = await renderSection();

    await userEvent.click(
      within(section).getByRole("button", { name: /^Reset to default \(Off\)/ }),
    );

    const dialog = await screen.findByRole("dialog", {
      name: "Switch the activity log off",
    });
    expect(mockUpdate).not.toHaveBeenCalled();
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(mockUpdate).toHaveBeenCalledWith({ activity_log: null });
    expect(await within(section).findByRole("status")).toHaveTextContent(
      "Reset to default.",
    );
  });

  describe("what a Reset goes back to", () => {
    it("names the value from the server in the button, in the zone's short form", async () => {
      mockGet.mockResolvedValue(
        settingsWith(
          {
            activity_retention_days: stored(90, 0),
            timezone: stored("Asia/Tokyo", "server"),
          },
          { server_timezone: "Europe/London" },
        ),
      );
      const section = await renderSection();

      expect(
        within(section).getByRole("button", {
          name: "Reset to default (Kept forever): Activity log retention",
        }),
      ).toHaveTextContent("Reset to default (Kept forever)");
      expect(
        within(section).getByRole("button", {
          name: "Reset to default (Server's zone): Time zone",
        }),
      ).toBeInTheDocument();
    });

    it("follows the server's fallback, whatever it is", async () => {
      mockGet.mockResolvedValue(
        settingsWith({ activity_retention_days: stored(90, 30) }),
      );
      const section = await renderSection();

      expect(
        within(section).getByRole("button", {
          name: "Reset to default (30 days): Activity log retention",
        }),
      ).toBeInTheDocument();
    });
  });

  describe("time zone", () => {
    it("narrows the zones with the filter and accepts the server's zone", async () => {
      mockGet.mockResolvedValue(
        settingsWith(
          { timezone: stored("Asia/Tokyo", "server") },
          { server_timezone: "Europe/London" },
        ),
      );
      mockUpdate.mockResolvedValue(makeInstanceSettings());
      const section = await renderSection();
      const select = within(section).getByRole("combobox", { name: "Time zone" });

      await userEvent.type(within(section).getByLabelText("Filter time zones"), "euro");

      const offered = within(select)
        .getAllByRole("option")
        .map((o) => o.textContent);
      // The chosen zone and the server's stay, whatever the filter says.
      expect(offered).toEqual([
        "Server's zone (Europe/London)",
        "Asia/Tokyo",
        "Europe/Paris",
        "Europe/Rome",
      ]);

      await userEvent.selectOptions(select, "Server's zone (Europe/London)");
      await userEvent.click(within(section).getByRole("button", { name: "Save" }));
      expect(mockUpdate).toHaveBeenCalledWith({ timezone: "server" });
    });

    it("shows a locked zone by name, the server's own as such", async () => {
      mockGet.mockResolvedValue(
        settingsWith(
          {
            timezone: makeSettingField("server", {
              source: "env",
              env_var: "CEREBRUM_TIMEZONE",
              locked: true,
            }),
          },
          { server_timezone: "Europe/London" },
        ),
      );
      const section = await renderSection();

      expect(
        within(section).getByRole("group", { name: "Time zone" }),
      ).toHaveTextContent("Server's zone (Europe/London)");
      expect(within(section).queryByRole("combobox", { name: "Time zone" })).toBeNull();
    });
  });

  it("disables saving while offline, edits or not, and says why", async () => {
    mockUseOffline.mockReturnValue({ isOffline: true, lastSyncedAt: null });
    mockGet.mockResolvedValue(
      settingsWith({ timezone: stored("Asia/Tokyo", "server") }),
    );
    const section = await renderSection();

    await userEvent.click(
      within(section).getByRole("checkbox", { name: "Activity log" }),
    );

    expect(within(section).getByRole("button", { name: "Save" })).toBeDisabled();
    expect(
      within(section).getByRole("button", {
        name: "Reset to default (Server's zone): Time zone",
      }),
    ).toBeDisabled();
    expect(section).toHaveTextContent(
      "Reconnect to the server to change these settings.",
    );
  });
});
