// @vitest-environment node
import { describe, expect, it } from "vitest";
import {
  API_GRAPH_CACHE,
  API_NOTES_CACHE,
  API_TASKS_CACHE,
  API_VAULTS_CACHE,
  matchGraphRequest,
  matchNotesRequest,
  matchTasksRequest,
  matchVaultListRequest,
  VAULT_SCOPED_API_CACHES,
} from "./cacheRoutes";

type Matcher = typeof matchNotesRequest;

function get(path: string, method = "GET") {
  return { url: new URL(path, "https://cerebrum.test"), request: { method } };
}

describe("service worker cache matchers (KTD12)", () => {
  it("keep the v0.5.0 cache names for the vault-scoped caches", () => {
    expect([API_NOTES_CACHE, API_GRAPH_CACHE, API_TASKS_CACHE]).toEqual([
      "api-notes",
      "api-graph",
      "api-tasks",
    ]);
    expect(VAULT_SCOPED_API_CACHES).toEqual(["api-notes", "api-graph", "api-tasks"]);
    expect(API_VAULTS_CACHE).toBe("api-vaults");
  });

  it.each([
    "/api/notes",
    "/api/notes/a.md",
    "/api/notes/folder%2Fb.md",
    "/api/v/work/notes",
    "/api/v/work/notes/a.md",
    "/api/notes/a.md/history/b.md",
    "/api/notes/history",
  ])("the notes matcher accepts %s", (path) => {
    expect(matchNotesRequest(get(path))).toBe(true);
  });

  it.each([
    "/api/vaults/x",
    "/api/v/work/vaults",
    "/api/v/work",
    "/api/v/a/b/notes/a.md",
    "/api/notesx",
    "/api/notes/a.md/history",
    "/api/notes/a.md/version",
    "/api/v/work/notes/x/a.md/history/0123456789abcdef0123456789abcdef01234567",
    "/api/vault-settings",
  ])("the notes matcher rejects %s", (path) => {
    expect(matchNotesRequest(get(path))).toBe(false);
  });

  it("the notes matcher rejects writes", () => {
    expect(matchNotesRequest(get("/api/v/work/notes/a.md", "PUT"))).toBe(false);
  });

  it.each(["/api/graph", "/api/v/work/graph"])(
    "the graph matcher accepts %s",
    (path) => {
      expect(matchGraphRequest(get(path))).toBe(true);
    },
  );

  it.each([
    "/api/tasks",
    "/api/tasks/done",
    "/api/v/work/tasks",
    "/api/v/work/tasks/done",
  ])("the tasks matcher accepts %s", (path) => {
    expect(matchTasksRequest(get(path))).toBe(true);
  });

  it("the vault list matcher accepts only GET /api/vaults", () => {
    expect(matchVaultListRequest(get("/api/vaults"))).toBe(true);
    expect(matchVaultListRequest(get("/api/vaults/x"))).toBe(false);
    expect(matchVaultListRequest(get("/api/v/work/vaults"))).toBe(false);
    expect(matchVaultListRequest(get("/api/vaults", "POST"))).toBe(false);
  });

  it.each(["/api/vaults/x", "/api/v/work/vaults"])(
    "no vault-scoped matcher accepts %s",
    (path) => {
      for (const matcher of [matchNotesRequest, matchGraphRequest, matchTasksRequest]) {
        expect(matcher(get(path))).toBe(false);
      }
    },
  );

  // vite-plugin-pwa writes each `urlPattern` into the service worker as its
  // source text, so a matcher that leaned on anything outside its own body
  // would throw there. Rebuilding each from its text alone proves it doesn't.
  it.each([
    ["notes", matchNotesRequest, "/api/v/work/notes/a.md"],
    ["graph", matchGraphRequest, "/api/v/work/graph"],
    ["tasks", matchTasksRequest, "/api/v/work/tasks/done"],
    ["vaults", matchVaultListRequest, "/api/vaults"],
  ] as [string, Matcher, string][])(
    "the %s matcher works from its own source text",
    (_name, matcher, path) => {
      const rebuilt = new Function(`return (${matcher.toString()});`)() as Matcher;
      expect(rebuilt(get(path))).toBe(true);
    },
  );
});
