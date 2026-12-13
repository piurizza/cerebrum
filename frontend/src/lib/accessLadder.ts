import type { AccessRole } from "../types/auth";

/** What an account may do in a vault, lowest first. Each level includes
 * the ones below it: read, propose (changes become requests), write,
 * maintainer, owner. Mirrors the backend's `ROLE_LADDER`. */
export const ACCESS_LADDER: readonly AccessRole[] = [
  "none",
  "read",
  "propose",
  "write",
  "maintainer",
  "owner",
];

/** Whether `level` is `required` or higher. No level at all (the vault
 * list hasn't loaded) is never enough: callers decide what unknown means. */
export function atLeast(level: AccessRole | undefined, required: AccessRole): boolean {
  if (level === undefined) return false;
  return ACCESS_LADDER.indexOf(level) >= ACCESS_LADDER.indexOf(required);
}
