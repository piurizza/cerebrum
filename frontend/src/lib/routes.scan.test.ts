// @vitest-environment node
import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

// Every link and navigation to a page inside a vault goes through
// `vaultRoute`/`noteRoute` (lib/routes.ts), or an extra vault's links
// would lead back into the main vault. Global pages stay literal.
const SRC = join(import.meta.dirname, "..");
const GLOBAL_PAGES = "(?:settings|login|register)\\b";
// An address literal in any quotes, naming no global page.
const VAULT_PAGE = `["'\`]/(?!${GLOBAL_PAGES})`;
const FORBIDDEN = [
  // to="/tasks", to={"/tasks"}, to={`/tasks`}
  new RegExp(`\\bto=(?:\\{\\s*)?${VAULT_PAGE}`),
  // navigate("/graph"), navigate(`/graph`)
  new RegExp(`\\bnavigate\\(\\s*${VAULT_PAGE}`),
  // navigate({ pathname: "/graph" }), to={{ pathname: `/notes/...` }},
  // on one line or split over several
  new RegExp(`\\bpathname:\\s*${VAULT_PAGE}`),
  /\/notes\/\$\{/,
];
// Where these may appear: the route builders themselves, and the API
// client, whose `/notes/${...}` are server paths, not page addresses.
const ALLOWED = new Set(["lib/routes.ts", "api/client.ts"]);

function isForbidden(line: string): boolean {
  return FORBIDDEN.some((pattern) => pattern.test(line));
}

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
  it("flags a literal vault page address in every navigation form", () => {
    const flagged = [
      '<Link to="/tasks">',
      '<Navigate to="/" replace />',
      '<Link to={"/graph"}>',
      "<Link to={`/tasks`}>",
      // biome-ignore lint/suspicious/noTemplateCurlyInString: source text to scan, not a template
      "<NavLink to={ `/notes/${path}` }>",
      'navigate("/graph")',
      "navigate(`/graph`)",
      'navigate({ pathname: "/graph" })',
      "navigate({ pathname: `/notes/a.md`, search })",
      '<Link to={{ pathname: "/notes/a.md" }}>',
      'pathname: "/notes/a.md",',
    ];
    const allowed = [
      '<Link to="/settings">',
      // biome-ignore lint/suspicious/noTemplateCurlyInString: source text to scan, not a template
      "<Link to={`/login?next=${next}`}>",
      'navigate("/register")',
      'navigate({ pathname: "/settings" })',
      "navigate(vaultRoute(vault, `/graph`))",
      "<Link to={noteRoute(vault, path)}>",
      // biome-ignore lint/suspicious/noTemplateCurlyInString: source text to scan, not a template
      "`${window.location.pathname}${query}`",
    ];

    expect(flagged.filter((line) => !isForbidden(line))).toEqual([]);
    expect(allowed.filter(isForbidden)).toEqual([]);
  });

  it("build every vault page address through lib/routes.ts", () => {
    const offenders: string[] = [];
    for (const file of sourceFiles(SRC)) {
      const name = relative(SRC, file);
      if (ALLOWED.has(name)) continue;
      readFileSync(file, "utf8")
        .split("\n")
        .forEach((line, index) => {
          if (isForbidden(line)) {
            offenders.push(`${name}:${index + 1}: ${line.trim()}`);
          }
        });
    }
    expect(offenders).toEqual([]);
  });
});
