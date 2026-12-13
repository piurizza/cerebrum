import { useMemo, useState } from "react";
import { supportedTimeZones } from "../../lib/timeZones";
import type { RowAria } from "./SettingRow";

/** The value that means "the server's own zone". */
export const SERVER_ZONE = "server";

/** How a time zone setting reads: the server's own zone (with its name,
 * when known), or a zone name. */
export function timeZoneLabel(value: string, serverZone?: string): string {
  if (value !== SERVER_ZONE) return value;
  return serverZone ? `Server's zone (${serverZone})` : "Server's zone";
}

/** Pick a time zone: a box narrows the list of zone names (there are
 * hundreds), and the select below it holds the choice. The server's own
 * zone stays on offer, and so does the zone already chosen, whatever the
 * filter says. Zones come from the browser; the server refuses one it does
 * not know. */
export function TimeZonePicker({
  value,
  serverZone,
  onChange,
  disabled,
  aria,
}: {
  value: string;
  /** The server's own zone, as an IANA name. */
  serverZone?: string;
  onChange: (zone: string) => void;
  disabled: boolean;
  aria: RowAria;
}) {
  const [filter, setFilter] = useState("");
  const zones = useMemo(() => supportedTimeZones(), []);
  const wanted = filter.trim().toLowerCase().replace(/\s+/g, "_");
  const shown = zones.filter((zone) => zone.toLowerCase().includes(wanted));
  // The chosen zone is always an option, or the select would show another.
  if (value !== SERVER_ZONE && !shown.includes(value)) shown.unshift(value);

  return (
    <span className="settings-row-field">
      <input
        type="search"
        aria-label="Filter time zones"
        placeholder="Filter zones"
        value={filter}
        disabled={disabled}
        onChange={(event) => setFilter(event.target.value)}
      />
      <select
        {...aria}
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
      >
        <option value={SERVER_ZONE}>{timeZoneLabel(SERVER_ZONE, serverZone)}</option>
        {shown.map((zone) => (
          <option key={zone} value={zone}>
            {zone}
          </option>
        ))}
      </select>
    </span>
  );
}
