// @vitest-environment node
import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

// Every link and navigation to a page inside a vault goes through
// `vaultRoute`/`noteRoute` (lib/routes.ts), or an extra vault's links
// would lead back into the main vault. Global pages stay literal.
const SRC = join(import.meta.dirname, "..");
const GLOBAL_PAGES = "(?:settings|login|register)\\b";
const FORBIDDEN = [
  new RegExp(`to="/(?!${GLOBAL_PAGES})`),
  new RegExp(`navigate\\("/(?!${GLOBAL_PAGES})`),
  /\/notes\/\$\{/,
];
// Where these may appear: the route builders themselves, and the API
// client, whose `/notes/${...}` are server paths, not page addresses.
const ALLOWED = new Set(["lib/routes.ts", "api/client.ts"]);

function sourceFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return entry.name === "test" ? [] : sourceFiles(path);
    return /\.tsx?$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name)
      ? [path]
      : [];
  });
}

describe("page links", () => {
  it("build every vault page address through lib/routes.ts", () => {
    const offenders: string[] = [];
    for (const file of sourceFiles(SRC)) {
      const name = relative(SRC, file);
      if (ALLOWED.has(name)) continue;
      readFileSync(file, "utf8")
        .split("\n")
        .forEach((line, index) => {
          if (FORBIDDEN.some((pattern) => pattern.test(line))) {
            offenders.push(`${name}:${index + 1}: ${line.trim()}`);
          }
        });
    }
    expect(offenders).toEqual([]);
  });
});
