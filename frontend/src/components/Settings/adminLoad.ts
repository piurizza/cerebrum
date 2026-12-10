import { ApiError, errorMessage } from "../../api/client";

/** What an admin-only load came to. `hidden` is a member's 403, the signal
 * the admin sections hide themselves on (see `AuthContext`'s docstring for
 * why there is no client-known `isAdmin` flag), and also a request that
 * never reached the server: offline, nothing says this account is an
 * admin, so a member must not see an admin section's error. Any other
 * answer from the server is an `error` the section shows with a retry. */
export type AdminLoad<T> =
  | { status: "loading" }
  | { status: "hidden" }
  | { status: "error"; message: string }
  | { status: "ready"; value: T };

export function adminLoadFailure<T>(err: unknown): AdminLoad<T> {
  if (!(err instanceof ApiError) || err.status === 403) return { status: "hidden" };
  return { status: "error", message: errorMessage(err) };
}
