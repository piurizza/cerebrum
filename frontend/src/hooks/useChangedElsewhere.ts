import { useEffect, useState } from "react";
import { ApiError, getCurrentVersion } from "../api/client";
import type { VaultRef } from "../lib/vaultRef";

const CHECK_EVERY_MS = 30_000;

/** Whether the note's file differs from the `version` on screen: "changed",
 * "gone", or null for neither (or not known). Asks on coming back to the tab,
 * and now and then while it is in front. */
export function useChangedElsewhere(
  vault: VaultRef,
  path: string,
  version: string | undefined,
  isEnabled: boolean,
): "changed" | "gone" | null {
  // What was found, and about which note: old news once either differs.
  const [found, setFound] = useState<{
    about: string;
    is: "changed" | "gone" | null;
  } | null>(null);
  const about = `${version}\n${path}`;

  useEffect(() => {
    if (!isEnabled || version === undefined) return;
    let isAsking = false;
    let isOver = false;
    async function check() {
      if (isAsking || document.visibilityState !== "visible") return;
      isAsking = true;
      try {
        const now = await getCurrentVersion(vault, path);
        if (!isOver) setFound({ about, is: now === version ? null : "changed" });
      } catch (err) {
        // An older server doesn't know the question, and answers 400.
        const isGone = err instanceof ApiError && err.status === 404;
        if (!isOver && isGone) setFound({ about, is: "gone" });
      } finally {
        isAsking = false;
      }
    }
    const timer = window.setInterval(check, CHECK_EVERY_MS);
    window.addEventListener("focus", check);
    document.addEventListener("visibilitychange", check);
    return () => {
      isOver = true;
      window.clearInterval(timer);
      window.removeEventListener("focus", check);
      document.removeEventListener("visibilitychange", check);
    };
  }, [vault, path, version, about, isEnabled]);

  return found?.about === about ? found.is : null;
}
