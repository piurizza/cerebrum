/** The one-line summary of what a settings entry in the activity log
 * changed, such as `Time zone: not set → Europe/Rome`. */

const SETTINGS_ACTIONS = new Set(["settings.changed", "vault.preferences_changed"]);

const FIELD_LABELS: Record<string, string> = {
  activity_log: "Activity log",
  activity_retention_days: "Activity log retention",
  timezone: "Time zone",
  token_max_days: "Longest token lifetime",
  daily_note_folder: "Daily note folder",
  templates_folder: "Templates folder",
  link_format: "Link format",
  home_note: "Home note",
  daily_heading: "Daily note heading",
};

const VALUE_LABELS: Record<string, Record<string, string>> = {
  link_format: { markdown: "Markdown links", wikilink: "Wikilinks" },
  timezone: { server: "Server's zone" },
};

function valueLabel(field: string, value: unknown): string {
  if (value === null || value === undefined || value === "") return "not set";
  if (typeof value === "boolean") return value ? "On" : "Off";
  if (field === "activity_retention_days" && typeof value === "number") {
    return value === 0 ? "Kept forever" : `${value} days`;
  }
  if (field === "token_max_days" && typeof value === "number") {
    return value === 0 ? "No limit" : `${value} days`;
  }
  return VALUE_LABELS[field]?.[String(value)] ?? String(value);
}

/** What a settings entry changed, or `null` for any other action, or a
 * detail that is not a `{field, old, new}` change. Also what a `read` without a
 * path was. */
export function describeChange(
  action: string,
  detail: Record<string, unknown> | null,
): string | null {
  if (action === "read" && detail?.offline_copy) {
    return "Every note, kept for offline use";
  }
  if (!SETTINGS_ACTIONS.has(action) || detail === null) return null;
  const { field } = detail;
  if (typeof field !== "string") return null;
  const label = FIELD_LABELS[field] ?? field;
  return `${label}: ${valueLabel(field, detail.old)} → ${valueLabel(field, detail.new)}`;
}
