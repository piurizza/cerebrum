/** The IANA zone names this browser knows, sorted, for the time zone
 * picker. `UTC` is always offered (some browsers leave it out of the list).
 * The server checks the name against its own zone database, so a zone this
 * browser lists that the server lacks is refused there, not here. An
 * environment without `Intl.supportedValuesOf` gives just `UTC`. */
export function supportedTimeZones(): string[] {
  let zones: string[] = [];
  try {
    zones = Intl.supportedValuesOf("timeZone");
  } catch {
    // Older browser: the field still takes the server's zone and `UTC`.
  }
  return [...new Set([...zones, "UTC"])].sort((a, b) => a.localeCompare(b));
}
