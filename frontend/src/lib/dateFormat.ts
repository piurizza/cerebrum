// Longest first: `MMMM` must not be read as two `MM`.
const TOKENS = "YYYY|YY|MMMM|MMM|MM|M|DD|D|dddd|ddd|HH|mm";
const TOKEN = new RegExp(TOKENS, "g");
// Text in square brackets, or a run of letters.
const PART = /\[([^\][]*)\]|\p{L}+/gu;

const two = (value: number) => String(value).padStart(2, "0");

/** `format` with its tokens filled in from `date`, in local time and, for the
 * names of months and days, in the browser's language. A word made of more
 * than tokens is text ("Daily" is not a day and "aily"), and so is everything
 * in square brackets, which are dropped. The server writes dates by the same
 * rules (`notes/date_format.py`), checked against `fixtures/date-format.json`. */
export function formatDate(format: string, date: Date, locale?: string): string {
  // The month as it is written next to a day: some languages change it.
  // Where it is only a number there, as in Japanese, the month by itself.
  const month = (length: "long" | "short") => {
    const options = { calendar: "gregory", month: length } as const;
    const name = new Intl.DateTimeFormat(locale, { ...options, day: "numeric" })
      .formatToParts(date)
      .find((part) => part.type === "month")?.value;
    if (name && /\p{L}/u.test(name)) return name;
    return new Intl.DateTimeFormat(locale, options).format(date);
  };
  const weekday = (length: "long" | "short") =>
    new Intl.DateTimeFormat(locale, { weekday: length }).format(date);
  const values: Record<string, () => string> = {
    YYYY: () => String(date.getFullYear()).padStart(4, "0"),
    YY: () => two(date.getFullYear() % 100),
    MMMM: () => month("long"),
    MMM: () => month("short"),
    MM: () => two(date.getMonth() + 1),
    M: () => String(date.getMonth() + 1),
    DD: () => two(date.getDate()),
    D: () => String(date.getDate()),
    dddd: () => weekday("long"),
    ddd: () => weekday("short"),
    HH: () => two(date.getHours()),
    mm: () => two(date.getMinutes()),
  };
  return format.replace(PART, (part, literal: string | undefined) => {
    if (literal !== undefined) return literal;
    // In one go: `(?:…)+` could take forever.
    if (part.replace(TOKEN, "") !== "") return part;
    return part.replace(TOKEN, (token) => values[token]());
  });
}
