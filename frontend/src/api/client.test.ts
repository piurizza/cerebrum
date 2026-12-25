import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MAIN_VAULT } from "../lib/vaultRef";

// Regression coverage for review finding #1 (2026-08-31 code review): every
// other test file that touches this module mocks it entirely, so the real
// fetchWithToken()/refreshSession() network-vs-explicit-rejection
// classification logic (the mechanism the offline-mode plan's stated
// intent calls out by name -- "must not weaken auth") had never actually
// run under test. These tests drive it directly by stubbing global fetch,
// not the module.

// jsdom does not implement the Web Locks API -- refreshAccessToken() calls
// navigator.locks.request() to serialize refresh attempts across tabs (see
// client.ts's own docstring on why). Stubbed to just invoke the callback
// directly: these tests exercise the network-classification logic inside
// the callback, not the cross-tab locking behavior itself.
beforeEach(() => {
  Object.defineProperty(window.navigator, "locks", {
    configurable: true,
    value: {
      request: (_name: string, callback: () => Promise<unknown>) => callback(),
    },
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

// Each test gets a fresh module instance -- lastRefreshFailureWasNetworkError,
// the onNetworkFailure/onNetworkRecovery callbacks, and accessToken are all
// module-scoped singletons, and tests need to start from a known state
// rather than accumulating side effects from whichever test ran first.
async function freshClient() {
  vi.resetModules();
  return import("./client");
}

function jsonResponse(
  body: unknown,
  init: { status?: number; headers?: Record<string, string> } = {},
) {
  return new Response(JSON.stringify(body), {
    status: init.status ?? 200,
    headers: { "Content-Type": "application/json", ...init.headers },
  });
}

describe("fetchWithToken() network classification", () => {
  it("fires onNetworkFailure and propagates the error when fetch() itself rejects", async () => {
    const client = await freshClient();
    const onFailure = vi.fn();
    const onRecovery = vi.fn();
    client.setOnNetworkStatusChange({ onFailure, onRecovery });
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));

    await expect(client.listNotes(MAIN_VAULT)).rejects.toThrow("Failed to fetch");

    expect(onFailure).toHaveBeenCalledTimes(1);
    expect(onRecovery).not.toHaveBeenCalled();
  });

  it("fires onNetworkRecovery for a 4xx response -- the server was reached and answered", async () => {
    const client = await freshClient();
    const onFailure = vi.fn();
    const onRecovery = vi.fn();
    client.setOnNetworkStatusChange({ onFailure, onRecovery });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({ detail: "Not found" }, { status: 404 })),
    );

    await expect(client.listNotes(MAIN_VAULT)).rejects.toThrow("Not found");

    expect(onRecovery).toHaveBeenCalledTimes(1);
    expect(onFailure).not.toHaveBeenCalled();
  });

  it("fires onNetworkFailure for a 5xx on a GET -- nginx up but backend unreachable", async () => {
    const client = await freshClient();
    const onFailure = vi.fn();
    const onRecovery = vi.fn();
    client.setOnNetworkStatusChange({ onFailure, onRecovery });
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(jsonResponse({ detail: "Bad gateway" }, { status: 502 })),
    );

    await expect(client.listNotes(MAIN_VAULT)).rejects.toThrow(/Bad gateway|502/);

    expect(onFailure).toHaveBeenCalledTimes(1);
    expect(onRecovery).not.toHaveBeenCalled();
  });

  it("fires onNetworkRecovery for a 5xx on a WRITE -- a one-off write error must not flip the whole app offline", async () => {
    const client = await freshClient();
    const onFailure = vi.fn();
    const onRecovery = vi.fn();
    client.setOnNetworkStatusChange({ onFailure, onRecovery });
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          jsonResponse({ detail: "Service unavailable" }, { status: 503 }),
        ),
    );

    // The call still surfaces the error to its caller...
    await expect(client.putNote(MAIN_VAULT, "note.md", "x")).rejects.toThrow(
      /unavailable|503/,
    );
    // ...but the offline signal is not tripped by a write 5xx.
    expect(onRecovery).toHaveBeenCalledTimes(1);
    expect(onFailure).not.toHaveBeenCalled();
  });

  it("fires onNetworkFailure for a cache-served response (X-SW-Cache-Fallback), even at status 200", async () => {
    const client = await freshClient();
    const onFailure = vi.fn();
    const onRecovery = vi.fn();
    client.setOnNetworkStatusChange({ onFailure, onRecovery });
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          jsonResponse([], { headers: { "X-SW-Cache-Fallback": "1" } }),
        ),
    );

    await client.listNotes(MAIN_VAULT);

    // The service worker served this from cache during an outage -- the app
    // must treat it as "still offline", not as evidence the server is back.
    expect(onFailure).toHaveBeenCalledTimes(1);
    expect(onRecovery).not.toHaveBeenCalled();
  });

  it("aborts and reports a network failure when the request exceeds the fetch timeout", async () => {
    vi.useFakeTimers();
    const client = await freshClient();
    const onFailure = vi.fn();
    const onRecovery = vi.fn();
    client.setOnNetworkStatusChange({ onFailure, onRecovery });
    // Mirrors real fetch() behavior on abort: never resolves on its own,
    // rejects with an AbortError once the passed signal fires.
    vi.stubGlobal(
      "fetch",
      vi.fn((_url: string, init?: RequestInit) => {
        return new Promise((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => {
            reject(new DOMException("The operation was aborted.", "AbortError"));
          });
        });
      }),
    );

    const pending = client.listNotes(MAIN_VAULT);
    // Suppress the unhandled-rejection warning race between this
    // assignment and the timer advance below -- the real assertion is the
    // `rejects.toThrow()` on the same promise further down.
    pending.catch(() => {});
    await vi.advanceTimersByTimeAsync(15_000);

    await expect(pending).rejects.toThrow(/abort/i);
    expect(onFailure).toHaveBeenCalledTimes(1);
    expect(onRecovery).not.toHaveBeenCalled();
  });

  it("waits for what changes many notes one after another", async () => {
    vi.useFakeTimers();
    const client = await freshClient();
    const signals: (AbortSignal | null | undefined)[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((_url: string, init?: RequestInit) => {
        signals.push(init?.signal);
        return new Promise(() => {});
      }),
    );
    void client.moveFolder(MAIN_VAULT, "a", "b", false);
    void client.renameTag(MAIN_VAULT, "a", "b");
    await vi.advanceTimersByTimeAsync(10 * 60_000);
    expect(signals.map((signal) => signal?.aborted)).toEqual([false, false]);
  });
});

describe("refreshSession() offline-restore classification (KTD0)", () => {
  it("a genuine network-layer failure sets refreshFailureWasNetworkError() to true", async () => {
    const client = await freshClient();
    const onFailure = vi.fn();
    client.setOnNetworkStatusChange({ onFailure, onRecovery: vi.fn() });
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));

    const token = await client.refreshAccessToken();

    expect(token).toBeNull();
    expect(client.refreshFailureWasNetworkError()).toBe(true);
    expect(onFailure).toHaveBeenCalledTimes(1);
  });

  it("the refresh call's own timeout abort does NOT set refreshFailureWasNetworkError, even though it still signals the UI-facing offline banner (review finding #4)", async () => {
    vi.useFakeTimers();
    const client = await freshClient();
    const onFailure = vi.fn();
    client.setOnNetworkStatusChange({ onFailure, onRecovery: vi.fn() });
    vi.stubGlobal(
      "fetch",
      vi.fn((_url: string, init?: RequestInit) => {
        return new Promise((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => {
            reject(new DOMException("The operation was aborted.", "AbortError"));
          });
        });
      }),
    );

    const pending = client.refreshAccessToken();
    pending.catch(() => {});
    await vi.advanceTimersByTimeAsync(10_000);
    const token = await pending;

    expect(token).toBeNull();
    // The load-bearing assertion: a reachable-but-slow server (or a
    // network-path adversary who merely delays this one request past our
    // own timeout) must NOT be trusted for KTD0's offline-restore
    // concession -- only a genuine network-layer failure may.
    expect(client.refreshFailureWasNetworkError()).toBe(false);
    // Still surfaced as a UI-facing "can't reach it right now" signal --
    // a hang is real degradation worth reflecting in the offline banner,
    // just not trusted for the auth decision.
    expect(onFailure).toHaveBeenCalledTimes(1);
  });

  it("an explicit rejection from a reachable server resets refreshFailureWasNetworkError() to false, even from a prior true state", async () => {
    const client = await freshClient();
    const onFailure = vi.fn();
    const onRecovery = vi.fn();
    client.setOnNetworkStatusChange({ onFailure, onRecovery });
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    // First: a genuine network failure sets the flag true.
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await client.refreshAccessToken();
    expect(client.refreshFailureWasNetworkError()).toBe(true);

    // Then: a reachable server explicitly rejects the refresh (e.g. an
    // expired/revoked refresh-token cookie) -- a response DID come back,
    // so this must reset the flag, not leave the stale `true` from the
    // earlier failure in place.
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ detail: "unauthorized" }, { status: 401 }),
    );
    const token = await client.refreshAccessToken();

    expect(token).toBeNull();
    expect(client.refreshFailureWasNetworkError()).toBe(false);
    expect(onRecovery).toHaveBeenCalledTimes(1);
  });
});

describe("refreshFailureWasAuthRejection() -- reachable 401/403 vs everything else", () => {
  it("is false after a genuine network-layer failure (still a network error, not an auth verdict)", async () => {
    const client = await freshClient();
    client.setOnNetworkStatusChange({ onFailure: vi.fn(), onRecovery: vi.fn() });
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));

    await client.refreshAccessToken();

    expect(client.refreshFailureWasAuthRejection()).toBe(false);
    expect(client.refreshFailureWasNetworkError()).toBe(true);
  });

  it("is false after the refresh call's own timeout abort", async () => {
    vi.useFakeTimers();
    const client = await freshClient();
    client.setOnNetworkStatusChange({ onFailure: vi.fn(), onRecovery: vi.fn() });
    vi.stubGlobal(
      "fetch",
      vi.fn((_url: string, init?: RequestInit) => {
        return new Promise((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => {
            reject(new DOMException("The operation was aborted.", "AbortError"));
          });
        });
      }),
    );

    const pending = client.refreshAccessToken();
    pending.catch(() => {});
    await vi.advanceTimersByTimeAsync(10_000);
    await pending;

    expect(client.refreshFailureWasAuthRejection()).toBe(false);
  });

  it("is true after a reachable server returns 401", async () => {
    const client = await freshClient();
    client.setOnNetworkStatusChange({ onFailure: vi.fn(), onRecovery: vi.fn() });
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(jsonResponse({ detail: "unauthorized" }, { status: 401 })),
    );

    const token = await client.refreshAccessToken();

    expect(token).toBeNull();
    expect(client.refreshFailureWasAuthRejection()).toBe(true);
  });

  it("is true after a reachable server returns 403", async () => {
    const client = await freshClient();
    client.setOnNetworkStatusChange({ onFailure: vi.fn(), onRecovery: vi.fn() });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({ detail: "forbidden" }, { status: 403 })),
    );

    await client.refreshAccessToken();

    expect(client.refreshFailureWasAuthRejection()).toBe(true);
  });

  it("is false after a 5xx on refresh, and that 5xx fires onNetworkFailure (the mount-time trigger)", async () => {
    const client = await freshClient();
    const onFailure = vi.fn();
    const onRecovery = vi.fn();
    client.setOnNetworkStatusChange({ onFailure, onRecovery });
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(jsonResponse({ detail: "bad gateway" }, { status: 502 })),
    );

    const token = await client.refreshAccessToken();

    expect(token).toBeNull();
    expect(client.refreshFailureWasAuthRejection()).toBe(false);
    // refreshSession() is the deliberate carve-out from the GET-only 5xx
    // rule: it is the reliable onNetworkFailure trigger on mount.
    expect(onFailure).toHaveBeenCalledTimes(1);
    expect(onRecovery).not.toHaveBeenCalled();
  });

  it("is false after a successful refresh", async () => {
    const client = await freshClient();
    client.setOnNetworkStatusChange({ onFailure: vi.fn(), onRecovery: vi.fn() });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({ access_token: "tok" })),
    );

    const token = await client.refreshAccessToken();

    expect(token).toBe("tok");
    expect(client.refreshFailureWasAuthRejection()).toBe(false);
  });

  it("resets to false when a later non-5xx response comes back, even from a prior true state", async () => {
    const client = await freshClient();
    client.setOnNetworkStatusChange({ onFailure: vi.fn(), onRecovery: vi.fn() });
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    fetchMock.mockResolvedValueOnce(jsonResponse({ detail: "no" }, { status: 401 }));
    await client.refreshAccessToken();
    expect(client.refreshFailureWasAuthRejection()).toBe(true);

    fetchMock.mockResolvedValueOnce(jsonResponse({ access_token: "tok" }));
    await client.refreshAccessToken();
    expect(client.refreshFailureWasAuthRejection()).toBe(false);
  });
});

describe("OIDC sign-in helpers", () => {
  function lastCall(fetchMock: ReturnType<typeof vi.fn>): [string, RequestInit] {
    const call = fetchMock.mock.calls.at(-1);
    if (!call) throw new Error("fetch was not called");
    return call as [string, RequestInit];
  }

  it("getAuthMethods() GETs /api/auth/methods and returns the body", async () => {
    const client = await freshClient();
    const fetchMock = vi
      .fn()
      .mockResolvedValue(
        jsonResponse({ password_login: true, oidc: { provider_name: "Keycloak" } }),
      );
    vi.stubGlobal("fetch", fetchMock);

    const methods = await client.getAuthMethods();

    expect(methods).toEqual({
      password_login: true,
      oidc: { provider_name: "Keycloak" },
    });
    const [url, init] = lastCall(fetchMock);
    expect(url).toBe("/api/auth/methods");
    expect(init.method ?? "GET").toBe("GET");
  });

  it("startOidc() POSTs the intent and fields as JSON and returns the authorization URL", async () => {
    const client = await freshClient();
    const fetchMock = vi
      .fn()
      .mockResolvedValue(
        jsonResponse({ authorization_url: "https://idp.example/authorize?x=1" }),
      );
    vi.stubGlobal("fetch", fetchMock);

    const result = await client.startOidc({
      intent: "register",
      username: "ana",
      invite_token: "invite-123",
    });

    expect(result.authorization_url).toBe("https://idp.example/authorize?x=1");
    const [url, init] = lastCall(fetchMock);
    expect(url).toBe("/api/auth/oidc/start");
    expect(init.method).toBe("POST");
    expect(new Headers(init.headers).get("Content-Type")).toBe("application/json");
    expect(JSON.parse(String(init.body))).toEqual({
      intent: "register",
      username: "ana",
      invite_token: "invite-123",
    });
  });

  it("startOidc() surfaces the server's detail as an ApiError (409 username taken)", async () => {
    const client = await freshClient();
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          jsonResponse({ detail: "Username already taken" }, { status: 409 }),
        ),
    );

    const failure = client.startOidc({ intent: "register", username: "ana" });

    await expect(failure).rejects.toBeInstanceOf(client.ApiError);
    await expect(failure).rejects.toMatchObject({
      status: 409,
      message: "Username already taken",
    });
  });

  it("startOidc() for link sends the bearer token and does not refresh on a wrong-password 403", async () => {
    const client = await freshClient();
    client.setAccessToken("access-token");
    const fetchMock = vi
      .fn()
      .mockResolvedValue(
        jsonResponse({ detail: "Current password is incorrect" }, { status: 403 }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      client.startOidc({ intent: "link", current_password: "wrong" }),
    ).rejects.toThrow("Current password is incorrect");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [, init] = lastCall(fetchMock);
    expect(new Headers(init.headers).get("Authorization")).toBe("Bearer access-token");
  });

  it("getLinkedIdentity() GETs /api/account/identity", async () => {
    const client = await freshClient();
    const identity = {
      linked: true,
      provider_name: "Keycloak",
      display_name: "ana@example.com",
      has_password: true,
      password_usable: true,
      group_access_ends: null,
    };
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(identity));
    vi.stubGlobal("fetch", fetchMock);

    await expect(client.getLinkedIdentity()).resolves.toEqual(identity);
    expect(lastCall(fetchMock)[0]).toBe("/api/account/identity");
  });

  it("unlinkIdentity() DELETEs /api/account/identity and resolves on 204", async () => {
    const client = await freshClient();
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(client.unlinkIdentity()).resolves.toBeUndefined();
    const [url, init] = lastCall(fetchMock);
    expect(url).toBe("/api/account/identity");
    expect(init.method).toBe("DELETE");
  });

  it("unlinkIdentity() surfaces the 409 lock-out refusal", async () => {
    const client = await freshClient();
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          jsonResponse(
            { detail: "You need a password you can sign in with before unlinking" },
            { status: 409 },
          ),
        ),
    );

    await expect(client.unlinkIdentity()).rejects.toThrow(
      "You need a password you can sign in with before unlinking",
    );
  });
});

describe("putNote() conditional saves", () => {
  const savedNote = {
    path: "note.md",
    title: "note",
    tags: [],
    created: null,
    updated: null,
    content: "body",
    version: "new-version",
  };

  function sentHeaders(fetchMock: ReturnType<typeof vi.fn>): Headers {
    const call = fetchMock.mock.calls.at(-1);
    if (!call) throw new Error("fetch was not called");
    return new Headers((call[1] as RequestInit).headers);
  }

  it("sends no precondition headers by default, so the save stays unconditional", async () => {
    const client = await freshClient();
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(savedNote));
    vi.stubGlobal("fetch", fetchMock);

    await expect(client.putNote(MAIN_VAULT, "note.md", "body")).resolves.toEqual(
      savedNote,
    );

    const headers = sentHeaders(fetchMock);
    expect(headers.get("Content-Type")).toBe("text/markdown");
    expect(headers.has("X-Base-Version")).toBe(false);
    expect(headers.has("X-Create-Only")).toBe(false);
  });

  it("sends the loaded version as X-Base-Version", async () => {
    const client = await freshClient();
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(savedNote));
    vi.stubGlobal("fetch", fetchMock);

    await client.putNote(MAIN_VAULT, "note.md", "body", {
      baseVersion: "loaded-version",
    });

    expect(sentHeaders(fetchMock).get("X-Base-Version")).toBe("loaded-version");
  });

  it("sends X-Create-Only: 1 for a create-only save", async () => {
    const client = await freshClient();
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(savedNote));
    vi.stubGlobal("fetch", fetchMock);

    await client.putNote(MAIN_VAULT, "note.md", "body", { createOnly: true });

    expect(sentHeaders(fetchMock).get("X-Create-Only")).toBe("1");
  });

  it("rejects a 412 with a NoteConflictError that is still an ApiError", async () => {
    const client = await freshClient();
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          jsonResponse(
            { detail: "The note changed since it was loaded" },
            { status: 412 },
          ),
        ),
    );

    const failure = client.putNote(MAIN_VAULT, "note.md", "body", {
      baseVersion: "stale",
    });

    await expect(failure).rejects.toBeInstanceOf(client.NoteConflictError);
    await expect(failure).rejects.toBeInstanceOf(client.ApiError);
    await expect(failure).rejects.toMatchObject({
      status: 412,
      message: "The note changed since it was loaded",
    });
  });

  it("leaves other failures as a plain ApiError", async () => {
    const client = await freshClient();
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          jsonResponse({ detail: "Invalid note path" }, { status: 400 }),
        ),
    );

    const failure = client.putNote(MAIN_VAULT, "note.txt", "body", {
      baseVersion: "v",
    });

    await expect(failure).rejects.toBeInstanceOf(client.ApiError);
    await expect(failure).rejects.not.toBeInstanceOf(client.NoteConflictError);
  });
});

describe("getLiveNote()", () => {
  const note = {
    path: "note.md",
    title: "note",
    tags: [],
    created: null,
    updated: null,
    content: "body",
    version: "server-version",
  };

  it("returns the note the server sent", async () => {
    const client = await freshClient();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse(note)));

    await expect(client.getLiveNote(MAIN_VAULT, "note.md")).resolves.toEqual(note);
  });

  it("refuses the service worker's cached copy, which may be older than the file", async () => {
    const client = await freshClient();
    const onFailure = vi.fn();
    client.setOnNetworkStatusChange({ onFailure, onRecovery: vi.fn() });
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          jsonResponse(note, { headers: { "X-SW-Cache-Fallback": "1" } }),
        ),
    );

    await expect(client.getLiveNote(MAIN_VAULT, "note.md")).rejects.toBeInstanceOf(
      client.CachedNoteError,
    );
    // Still reported as offline, like every other cache-served answer.
    expect(onFailure).toHaveBeenCalledTimes(1);
  });

  it("passes a server error through as an ApiError", async () => {
    const client = await freshClient();
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(jsonResponse({ detail: "Note not found" }, { status: 404 })),
    );

    await expect(client.getLiveNote(MAIN_VAULT, "note.md")).rejects.toMatchObject({
      status: 404,
      message: "Note not found",
    });
  });
});

describe("setTaskDone()", () => {
  it("posts the task's path, file line, text and change as JSON", async () => {
    const client = await freshClient();
    const written = { note: { path: "a.md" }, task: { path: "a.md", line: 3 } };
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(written));
    vi.stubGlobal("fetch", fetchMock);
    const body = {
      path: "a.md",
      line: 3,
      text: "Water the herbs",
      done: true,
      date: "2026-10-26",
    };

    await expect(client.setTaskDone(MAIN_VAULT, body)).resolves.toEqual(written);

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toMatch(/\/api\/tasks\/done$/);
    expect(init.method).toBe("POST");
    expect(new Headers(init.headers).get("Content-Type")).toBe("application/json");
    expect(JSON.parse(init.body as string)).toEqual(body);
  });

  it("rejects a 409 as an ApiError with that status", async () => {
    const client = await freshClient();
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          jsonResponse(
            { detail: "The note changed since the task was loaded" },
            { status: 409 },
          ),
        ),
    );

    await expect(
      client.setTaskDone(MAIN_VAULT, { path: "a.md", line: 1, text: "x", done: false }),
    ).rejects.toMatchObject({ status: 409 });
  });
});

describe("getDoneTasks()", () => {
  it("asks for the tasks done since the given day", async () => {
    const client = await freshClient();
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse([]));
    vi.stubGlobal("fetch", fetchMock);

    await expect(client.getDoneTasks(MAIN_VAULT, "2026-10-13")).resolves.toEqual([]);

    const [url] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toMatch(/\/api\/tasks\/done\?since=2026-10-13$/);
  });
});

describe("getLiveTasks() and getLiveDoneTasks()", () => {
  const listed = [{ path: "a.md", line: 1, text: "Rake the leaves" }];

  it("return the lists the server sent", async () => {
    const client = await freshClient();
    const fetchMock = vi.fn().mockImplementation(async () => jsonResponse(listed));
    vi.stubGlobal("fetch", fetchMock);

    await expect(client.getLiveTasks(MAIN_VAULT)).resolves.toEqual(listed);
    await expect(client.getLiveDoneTasks(MAIN_VAULT, "2026-10-13")).resolves.toEqual(
      listed,
    );

    const urls = fetchMock.mock.calls.map(([url]) => url as string);
    expect(urls[0]).toMatch(/\/api\/tasks$/);
    expect(urls[1]).toMatch(/\/api\/tasks\/done\?since=2026-10-13$/);
  });

  it("refuse the service worker's cached lists, which may predate a write", async () => {
    const client = await freshClient();
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockImplementation(async () =>
          jsonResponse(listed, { headers: { "X-SW-Cache-Fallback": "1" } }),
        ),
    );

    await expect(client.getLiveTasks(MAIN_VAULT)).rejects.toBeInstanceOf(
      client.CachedNoteError,
    );
    await expect(
      client.getLiveDoneTasks(MAIN_VAULT, "2026-10-13"),
    ).rejects.toBeInstanceOf(client.CachedNoteError);
  });
});

describe("addTask()", () => {
  it("posts the text, the local day and the daily note heading as JSON", async () => {
    const client = await freshClient();
    const written = { note: { path: "daily/2026-10-26.md" }, task: { line: 3 } };
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(written, { status: 201 }));
    vi.stubGlobal("fetch", fetchMock);
    const body = {
      text: "Order timber for the shed",
      date: "2026-10-26",
      heading: "Monday, October 26, 2026",
    };

    await expect(client.addTask(MAIN_VAULT, body)).resolves.toEqual(written);

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toMatch(/\/api\/tasks$/);
    expect(init.method).toBe("POST");
    expect(new Headers(init.headers).get("Content-Type")).toBe("application/json");
    expect(JSON.parse(init.body as string)).toEqual(body);
  });
});

describe("vault-scoped URLs (KTD8)", () => {
  const file = new File(["x"], "cat.png", { type: "image/png" });

  // Every vault-scoped function, called for `vault`, and the path it must
  // reach under that vault's API base.
  const calls: [
    string,
    (client: typeof import("./client"), vault: string | null) => Promise<unknown>,
    string,
  ][] = [
    ["listNotes", (c, v) => c.listNotes(v), "/notes"],
    ["getVaultSettings", (c, v) => c.getVaultSettings(v), "/vault-settings"],
    ["getNoteProblems", (c, v) => c.getNoteProblems(v), "/note-problems"],
    ["getNote", (c, v) => c.getNote(v, "a b/c.md"), "/notes/a%20b/c.md"],
    ["getLiveNote", (c, v) => c.getLiveNote(v, "a.md"), "/notes/a.md"],
    ["putNote", (c, v) => c.putNote(v, "a.md", "x"), "/notes/a.md"],
    ["deleteNote", (c, v) => c.deleteNote(v, "a.md"), "/notes/a.md"],
    ["getTrash", (c, v) => c.getTrash(v, 5), "/trash?limit=5"],
    ["restoreNote", (c, v) => c.restoreNote(v, ".trash/T/a.md"), "/trash/restore"],
    [
      "purgeNote",
      (c, v) => c.purgeNote(v, ".trash/T/a b.md"),
      "/trash/.trash/T/a%20b.md",
    ],
    ["moveNote", (c, v) => c.moveNote(v, "a.md", "b.md"), "/notes/a.md/move"],
    ["getGraph", (c, v) => c.getGraph(v), "/graph"],
    ["getTasks", (c, v) => c.getTasks(v), "/tasks"],
    [
      "getDoneTasks",
      (c, v) => c.getDoneTasks(v, "2026-12-01"),
      "/tasks/done?since=2026-12-01",
    ],
    ["getLiveTasks", (c, v) => c.getLiveTasks(v), "/tasks"],
    [
      "getLiveDoneTasks",
      (c, v) => c.getLiveDoneTasks(v, "2026-12-01"),
      "/tasks/done?since=2026-12-01",
    ],
    [
      "addTask",
      (c, v) => c.addTask(v, { text: "t", date: "2026-12-01", heading: "h" }),
      "/tasks",
    ],
    [
      "setTaskDone",
      (c, v) =>
        c.setTaskDone(v, { path: "a.md", line: 1, text: "t", done: true, date: null }),
      "/tasks/done",
    ],
    ["getBacklinks", (c, v) => c.getBacklinks(v, "a.md"), "/notes/a.md/backlinks"],
    ["searchNotes", (c, v) => c.searchNotes(v, "q"), "/search?q=q"],
    [
      "uploadAttachment",
      (c, v) => c.uploadAttachment(v, "a.md", file, "image/png"),
      "/attachments?note_path=a.md",
    ],
    [
      "findAttachment",
      (c, v) => c.findAttachment(v, "cat.png", "a.md"),
      "/attachments/find?name=cat.png&from=a.md",
    ],
    [
      "fetchAttachmentBlobUrl",
      (c, v) => c.fetchAttachmentBlobUrl(v, "img/cat.png"),
      "/attachments/img/cat.png",
    ],
  ];

  it("reads the words a search used in place of yours", async () => {
    const headers = { "X-Search-Corrected": "M%C3%BCnchen%20a" };
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("[]", { headers })));
    const client = await freshClient();
    expect(await client.searchNotes(null, "x")).toEqual({
      hits: [],
      corrected: "München a",
    });
  });

  async function requestedUrl(
    call: (client: typeof import("./client"), vault: string | null) => Promise<unknown>,
    vault: string | null,
  ): Promise<string> {
    const client = await freshClient();
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({}));
    vi.stubGlobal("fetch", fetchMock);
    await call(client, vault).catch(() => {});
    expect(fetchMock).toHaveBeenCalledTimes(1);
    return fetchMock.mock.calls[0][0] as string;
  }

  it("covers all 23 vault-scoped functions", () => {
    expect(calls).toHaveLength(23);
  });

  it.each(calls)(
    "%s keeps the bare /api path for the main vault",
    async (_n, call, path) => {
      expect(await requestedUrl(call, null)).toBe(`/api${path}`);
    },
  );

  it.each(calls)(
    "%s goes under /api/v/<name> for an extra vault",
    async (_n, call, path) => {
      expect(await requestedUrl(call, "work")).toBe(`/api/v/work${path}`);
    },
  );

  it("encodes the vault name in the prefix", async () => {
    expect(await requestedUrl((c, v) => c.listNotes(v), "a b")).toBe(
      "/api/v/a%20b/notes",
    );
  });

  it("listVaults() GETs /api/vaults", async () => {
    const client = await freshClient();
    const vaults = [
      {
        name: "default",
        is_default: true,
        read_only: false,
        role: "write",
        link_format: "markdown",
        ok: true,
      },
    ];
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(vaults));
    vi.stubGlobal("fetch", fetchMock);

    await expect(client.listVaults()).resolves.toEqual(vaults);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/vaults");
  });
});

describe("settings calls", () => {
  it("sends a partial instance settings change as a PUT, and null as is", async () => {
    const client = await freshClient();
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({}));
    vi.stubGlobal("fetch", fetchMock);

    await client.updateInstanceSettings({ activity_retention_days: 0, timezone: null });

    expect(fetchMock.mock.calls[0][0]).toBe("/api/instance-settings");
    const init = fetchMock.mock.calls[0][1] as RequestInit;
    expect(init.method).toBe("PUT");
    expect(JSON.parse(init.body as string)).toEqual({
      activity_retention_days: 0,
      timezone: null,
    });
  });

  it("reads and changes a vault's preferences under its name", async () => {
    const client = await freshClient();
    const fetchMock = vi.fn().mockImplementation(async () => jsonResponse({}));
    vi.stubGlobal("fetch", fetchMock);

    await client.getVaultPreferences("my vault");
    await client.updateVaultPreferences("my vault", { home_note: "" });

    expect(fetchMock.mock.calls[0][0]).toBe("/api/vaults/my%20vault/preferences");
    expect(fetchMock.mock.calls[1][0]).toBe("/api/vaults/my%20vault/preferences");
    const init = fetchMock.mock.calls[1][1] as RequestInit;
    expect(init.method).toBe("PUT");
    expect(JSON.parse(init.body as string)).toEqual({ home_note: "" });
  });

  it("raises the server's reason on a refused change", async () => {
    const client = await freshClient();
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(jsonResponse({ detail: "locked by X" }, { status: 409 })),
    );

    await expect(
      client.updateVaultPreferences("hr", { home_note: "a" }),
    ).rejects.toMatchObject({ message: "locked by X", status: 409 });
  });
});

describe("downloadActivityCsv", () => {
  it("requests the CSV with the session's bearer token and the filters", async () => {
    const client = await freshClient();
    client.setAccessToken("session-token");
    const fetchMock = vi
      .fn()
      .mockResolvedValue(
        new Response("time,account\n", { headers: { "Content-Type": "text/csv" } }),
      );
    vi.stubGlobal("fetch", fetchMock);

    const blob = await client.downloadActivityCsv({
      vault: "alpha",
      userId: 2,
      since: "2026-03-01T00:00:00.000Z",
    });

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(
      "/api/activity.csv?vault=alpha&user_id=2&since=2026-03-01T00%3A00%3A00.000Z",
    );
    expect(new Headers(init.headers).get("Authorization")).toBe("Bearer session-token");
    expect(await blob.text()).toBe("time,account\n");
  });

  it("throws the server's message when the download is refused", async () => {
    const client = await freshClient();
    client.setAccessToken("session-token");
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          jsonResponse({ detail: "Admin privileges required" }, { status: 403 }),
        ),
    );

    await expect(client.downloadActivityCsv({})).rejects.toMatchObject({
      status: 403,
      message: "Admin privileges required",
    });
  });
});

describe("endSession()", () => {
  it("POSTs under the cookie's path and says whether the server confirmed", async () => {
    const client = await freshClient();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(new Response(null, { status: 502 }))
      .mockRejectedValueOnce(new TypeError("Failed to fetch"));
    vi.stubGlobal("fetch", fetchMock);

    expect(await client.endSession()).toBe(true);
    expect(await client.endSession()).toBe(false);
    expect(await client.endSession()).toBe(false);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/auth/refresh/logout");
    expect(fetchMock.mock.calls[0][1]).toMatchObject({
      method: "POST",
      credentials: "include",
      keepalive: true,
    });
  });

  it("is sent on a plain HTTP address too, where there are no locks", async () => {
    Object.defineProperty(window.navigator, "locks", {
      configurable: true,
      value: undefined,
    });
    const client = await freshClient();
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);

    expect(await client.endSession()).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it.each(["login", "startOidc"] as const)(
    "is tried again before %s when it failed, and doesn't stop it",
    async (signIn) => {
      const client = await freshClient();
      const urls: string[] = [];
      vi.stubGlobal("fetch", (url: string) => {
        urls.push(url);
        return url.endsWith("/logout")
          ? Promise.reject(new TypeError("Failed to fetch"))
          : Promise.resolve(jsonResponse({}));
      });
      await client.endSession();

      if (signIn === "login") await client.login("ann", "pw");
      else await client.startOidc({ intent: "login" });

      expect(urls.slice(0, 2)).toEqual([
        "/api/auth/refresh/logout",
        "/api/auth/refresh/logout",
      ]);
      expect(urls).toHaveLength(3);
    },
  );

  it("holds a login back until its answer is in, which clears the cookie", async () => {
    const client = await freshClient();
    let answer!: (response: Response) => void;
    const fetchMock = vi
      .fn()
      .mockReturnValueOnce(
        new Promise<Response>((resolve) => {
          answer = resolve;
        }),
      )
      .mockResolvedValueOnce(jsonResponse({ access_token: "t" }));
    vi.stubGlobal("fetch", fetchMock);

    const ending = client.endSession();
    const loggingIn = client.login("ann", "pw");
    await Promise.resolve();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    answer(new Response(null, { status: 204 }));
    await Promise.all([ending, loggingIn]);
    expect(fetchMock.mock.calls[1][0]).toBe("/api/auth/login");
  });
});
