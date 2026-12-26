import { localDateFromIso, localIsoDate } from "./dailyNote";

const dayFormatter = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });

// "due 2027-01-15" at the end of a task, or the calendar sign that Obsidian's
// Tasks plugin writes.
const DUE_AT_END = /(?:^|\s)(?:due:?|📅)\s*(\d{4}-\d{2}-\d{2})\s*$/iu;

function isDay(text: string): boolean {
  const date = localDateFromIso(text);
  return !Number.isNaN(date.getTime()) && localIsoDate(date) === text;
}

/** A task's text without the day it is due at its end, and that day. */
export function splitDue(text: string): { text: string; due: string | null } {
  const match = DUE_AT_END.exec(text);
  const rest = match ? text.slice(0, match.index).trimEnd() : "";
  if (!match || rest === "" || !isDay(match[1])) return { text, due: null };
  return { text: rest, due: match[1] };
}

/** How a due date reads today. One that isn't a date is shown as it is. */
export function describeDue(
  due: string,
  isDone: boolean,
): { text: string; isLate: boolean } {
  const day = /^\d{4}-\d{2}-\d{2}/.exec(due)?.[0];
  if (day === undefined || !isDay(day)) return { text: `Due ${due}`, isLate: false };
  const today = localIsoDate(new Date());
  if (day === today) return { text: "Due today", isLate: false };
  const shown = dayFormatter.format(localDateFromIso(day));
  return day < today && !isDone
    ? { text: `Overdue: ${shown}`, isLate: true }
    : { text: `Due ${shown}`, isLate: false };
}
