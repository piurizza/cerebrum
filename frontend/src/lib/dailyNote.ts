import { formatDate } from "./dateFormat";
import type { VaultRef } from "./vaultRef";
import { vaultDailyHeading, vaultFolders } from "./vaultSettings";

const headingFormatter = new Intl.DateTimeFormat(undefined, {
  dateStyle: "full",
});

/** The vault-relative folder daily notes live in, set on the server
 * (`CEREBRUM_DAILY_NOTE_FOLDER`, or per vault) and read through
 * `vaultSettings.ts`. */
function dailyNoteFolder(vault: VaultRef): string {
  return vaultFolders(vault).dailyNoteFolder;
}

/** Today's daily-note path in `vault`, e.g. "daily/2026-08-11.md" -- computed from
 * the browser's *local* calendar day, never UTC. `toISOString()` would
 * convert to UTC first, silently shifting the date near midnight for any
 * timezone not aligned to UTC; the local getters read the wall-clock date
 * the user is actually looking at. Accepts an optional `date` so tests
 * can inject a fixed value instead of depending on wall-clock time. */
export function getTodayNotePath(vault: VaultRef, date: Date = new Date()): string {
  return `${dailyNoteFolder(vault)}/${localIsoDate(date)}.md`;
}

/** The browser's local calendar day as YYYY-MM-DD, never the UTC one (see
 * `getTodayNotePath`): the day a task ticked now is recorded as done. */
export function localIsoDate(date: Date = new Date()): string {
  const yyyy = date.getFullYear();
  const mm = String(date.getMonth() + 1).padStart(2, "0");
  const dd = String(date.getDate()).padStart(2, "0");
  return `${yyyy}-${mm}-${dd}`;
}

/** The start of the local calendar day `isoDay` (YYYY-MM-DD) names: the
 * inverse of `localIsoDate`, never parsed as UTC as `new Date(isoDay)`
 * would be. */
export function localDateFromIso(isoDay: string): Date {
  const [year, month, day] = isoDay.split("-").map(Number);
  return new Date(year, month - 1, day);
}

/** Default body for a newly-created daily note: just a date heading, not
 * an empty file. Daily notes don't go through the templates
 * (`lib/templates.ts`). */
export function getDailyNoteDefaultBody(
  vault: VaultRef,
  date: Date = new Date(),
): string {
  return `# ${getDailyNoteHeading(vault, date)}\n\n`;
}

/** The text of a new daily note's heading, without the `# `: the date as
 * `vault`'s setting says, or the long local date. A task added from the Tasks
 * page sends it, so a daily note the server creates for the task reads like
 * one the Today button made. */
export function getDailyNoteHeading(vault: VaultRef, date: Date = new Date()): string {
  const format = vaultDailyHeading(vault);
  return format ? formatDate(format, date) : headingFormatter.format(date);
}
