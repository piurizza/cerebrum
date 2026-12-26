// @vitest-environment node
// Pure functions, no DOM -- skip jsdom's window/document bootstrap cost.
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  formatLinkTarget,
  frontmatterLineCount,
  hasMainHeading,
  relativeLinkPath,
  resolveAttachmentTarget,
  resolveLinkTarget,
  stripFrontmatter,
  stripTemplateIdentityFields,
} from "./noteContent";

const blockCases = JSON.parse(
  readFileSync(
    new URL("../../../fixtures/frontmatter-blocks.json", import.meta.url),
    "utf-8",
  ),
) as { name: string; note: string; frontmatterLines: number }[];

describe("resolveLinkTarget", () => {
  it("returns null for an http:// link", () => {
    expect(resolveLinkTarget("notes/a.md", "http://example.com/b.md")).toBeNull();
  });

  it("returns null for an https:// link", () => {
    expect(resolveLinkTarget("notes/a.md", "https://example.com/b.md")).toBeNull();
  });

  it("returns null for a mailto: link", () => {
    expect(resolveLinkTarget("notes/a.md", "mailto:someone@example.com")).toBeNull();
  });

  it("returns null for a bare #fragment link", () => {
    expect(resolveLinkTarget("notes/a.md", "#heading")).toBeNull();
  });

  it("returns null for a target that does not end in .md", () => {
    expect(resolveLinkTarget("notes/a.md", "image.png")).toBeNull();
  });

  it("strips a #fragment before resolving", () => {
    expect(resolveLinkTarget("notes/a.md", "b.md#section-1")).toBe("notes/b.md");
  });

  it("normalizes . and .. segments relative to the source note's directory", () => {
    expect(resolveLinkTarget("notes/sub/a.md", "../b.md")).toBe("notes/b.md");
    expect(resolveLinkTarget("notes/sub/a.md", "./c.md")).toBe("notes/sub/c.md");
    expect(resolveLinkTarget("notes/sub/a.md", "../../d.md")).toBe("d.md");
  });
});

describe("resolveAttachmentTarget", () => {
  it("leaves out the page of a PDF", () => {
    expect(resolveAttachmentTarget("notes/a.md", "a.attachments/b.pdf#page=3")).toBe(
      "notes/a.attachments/b.pdf",
    );
  });

  it("returns null for external prefixes", () => {
    expect(
      resolveAttachmentTarget("notes/a.md", "http://example.com/x.png"),
    ).toBeNull();
    expect(
      resolveAttachmentTarget("notes/a.md", "https://example.com/x.png"),
    ).toBeNull();
    expect(
      resolveAttachmentTarget("notes/a.md", "mailto:someone@example.com"),
    ).toBeNull();
    expect(resolveAttachmentTarget("notes/a.md", "#fragment")).toBeNull();
  });

  it("resolves a relative non-.md target, unlike resolveLinkTarget", () => {
    expect(resolveAttachmentTarget("notes/sub/a.md", "../images/photo.png")).toBe(
      "notes/images/photo.png",
    );
  });
});

describe("stripFrontmatter", () => {
  it("removes a well-formed leading frontmatter block", () => {
    const raw = "---\ntitle: Hello\ntags: [a, b]\n---\n# Body\n\nContent here.";
    expect(stripFrontmatter(raw)).toBe("# Body\n\nContent here.");
  });

  it("leaves content unchanged when no frontmatter block is present", () => {
    const raw = "# Body\n\nContent here.";
    expect(stripFrontmatter(raw)).toBe(raw);
  });
});

describe("frontmatter blocks as the backend finds them", () => {
  it.each([
    ["a blank line first", "\n---\ntitle: X\n---\n", 4],
    ["spaces after the dashes", "---  \ntitle: X\n--- \n", 3],
    ["longer dashes", "-----\ntitle: X\n-----\n", 3],
    ["CRLF", "---\r\ntitle: X\r\n---\r\n", 3],
    ["nothing in it", "---\n---\n", 2],
    ["a comment first", "---\n# mine: x\ntitle: X\n---\n", 4],
    ["keys on one line", "---\n{title: X}\n---\n", 3],
  ])("strips and counts one with %s", (_, block, lines) => {
    const raw = `${block}# Body\n\n---\n\nMore`;
    expect(stripFrontmatter(raw)).toBe("# Body\n\n---\n\nMore");
    expect(frontmatterLineCount(raw)).toBe(lines);
  });

  it.each([
    "---\nno end\n",
    "text\n---\na\n---\n",
    "---\na: 1\n---b\n",
    "---\nA quote between rules\n---\n# Heading\n",
    "---\n- a: 1\n  b: 2\n---\nText\n",
    "---\n**bold**\n> a quote: really\n---\nText\n",
  ])("finds none in %j", (raw) => {
    expect(stripFrontmatter(raw)).toBe(raw);
    expect(frontmatterLineCount(raw)).toBe(0);
  });
});

describe("what counts as frontmatter, as in the backend", () => {
  it.each(blockCases)("$name", ({ note, frontmatterLines }) => {
    expect(frontmatterLineCount(note)).toBe(frontmatterLines);
    expect(stripFrontmatter(note)).toBe(
      note.split("\n").slice(frontmatterLines).join("\n"),
    );
  });
});

describe("frontmatterLineCount", () => {
  it("counts the lines stripFrontmatter removes, so body line N is file line N + count", () => {
    const raw = "---\ntitle: Hello\ntags: [a, b]\n---\n# Body\n- [ ] Task";
    expect(frontmatterLineCount(raw)).toBe(4);
    expect(raw.split("\n")[1 + 4]).toBe(stripFrontmatter(raw).split("\n")[1]);
  });

  it("counts CRLF frontmatter lines once each", () => {
    expect(frontmatterLineCount("---\r\ntitle: Hello\r\n---\r\nBody")).toBe(3);
  });

  it("is 0 without frontmatter, or with an opening boundary that never closes", () => {
    expect(frontmatterLineCount("# Body\n---\n")).toBe(0);
    expect(frontmatterLineCount("---\n- [ ] Not frontmatter after all\n")).toBe(0);
  });
});

describe("stripTemplateIdentityFields", () => {
  it("removes title and created lines, preserving other frontmatter and the body", () => {
    const raw =
      "---\ntitle: Meeting\ntags: [work]\ncreated: '2026-01-01T00:00:00+00:00'\n---\n# Agenda\n\nItems.";
    expect(stripTemplateIdentityFields(raw)).toBe(
      "---\ntags: [work]\n---\n# Agenda\n\nItems.",
    );
  });

  it("returns content unchanged when frontmatter has no title/created keys", () => {
    const raw = "---\ntags: [work]\n---\n# Agenda\n\nItems.";
    expect(stripTemplateIdentityFields(raw)).toBe(raw);
  });

  it("returns content unchanged when there is no frontmatter block", () => {
    const raw = "# Agenda\n\nItems.";
    expect(stripTemplateIdentityFields(raw)).toBe(raw);
  });

  it("leaves an empty-but-valid frontmatter block when title/created were the only keys", () => {
    const raw = "---\ntitle: Meeting\ncreated: '2026-01-01T00:00:00+00:00'\n---\nBody.";
    expect(stripTemplateIdentityFields(raw)).toBe("---\n---\nBody.");
  });

  it("strips a single-line quoted value normally", () => {
    const raw = "---\ntitle: 'Meeting'\ntags: [work]\n---\nBody.";
    expect(stripTemplateIdentityFields(raw)).toBe("---\ntags: [work]\n---\nBody.");
  });

  it.each([
    ["a trailing comment", 'title: "Mine"  # shown in the picker'],
    ["a comment and no value", "title:  # to fill in"],
    ["a quoted value over lines", "title: 'Line one\n\n  Line two'"],
    ["a folded value", "title: >-\n  Weekly\n\n  meeting"],
    ["a plain value over lines", "title: Weekly\n  meeting"],
    ["a quoted key", '"title": Weekly'],
  ])("strips a title with %s and nothing after it", (_, title) => {
    const kept = "project: shed\n";
    const after = "\n# about the tags\ntags:\n  - work\n";
    const raw = `---\n${kept}${title}\n${after}---\nBody.`;
    expect(stripTemplateIdentityFields(raw)).toBe(`---\n${kept}${after}---\nBody.`);
  });

  it("keeps keys that only start alike or sit inside another", () => {
    const raw = "---\ntitles: a\ncreated-by: b\nmeta:\n  title: c\n---\nBody.";
    expect(stripTemplateIdentityFields(raw)).toBe(raw);
  });
});

describe("relativeLinkPath", () => {
  it("produces a bare filename for two notes in the same directory", () => {
    expect(relativeLinkPath("notes/a.md", "notes/b.md")).toBe("b.md");
  });

  it("produces ../ segments for a nested-to-root link", () => {
    expect(relativeLinkPath("notes/sub/a.md", "root.md")).toBe("../../root.md");
  });

  it("produces down segments for a root-to-nested link", () => {
    expect(relativeLinkPath("root.md", "notes/sub/b.md")).toBe("notes/sub/b.md");
  });

  it("finds the common ancestor for two nested notes in different branches", () => {
    expect(relativeLinkPath("notes/a/x.md", "notes/b/y.md")).toBe("../b/y.md");
  });
});

interface LinkTargetCases {
  resolve: { name: string; source: string; target: string; expected: string | null }[];
  format: { name: string; path: string; expected: string }[];
}

const linkCases = JSON.parse(
  readFileSync(
    new URL("../../../fixtures/markdown-link-targets.json", import.meta.url),
    "utf-8",
  ),
) as LinkTargetCases;

describe("shared markdown link target cases", () => {
  it.each(linkCases.resolve.map((c) => [c.name, c] as const))("resolves %s", (_, c) => {
    expect(resolveLinkTarget(c.source, c.target)).toBe(c.expected);
  });

  it.each(linkCases.format.map((c) => [c.name, c] as const))("writes %s", (_, c) => {
    expect(formatLinkTarget(c.path)).toBe(c.expected);
  });
});

describe("resolveAttachmentTarget with special characters", () => {
  it("decodes an image path with spaces", () => {
    expect(
      resolveAttachmentTarget("notes/My Note.md", "My%20Note.attachments/a.png"),
    ).toBe("notes/My Note.attachments/a.png");
  });

  it("reads an image path in angle brackets", () => {
    expect(resolveAttachmentTarget("My Note.md", "<My Note.attachments/a b.png>")).toBe(
      "My Note.attachments/a b.png",
    );
  });
});

describe("hasMainHeading", () => {
  it.each([
    ["# Title\n\nText", true],
    ["---\ntags: [a]\n---\nText\n\n# Later", true],
    ["```sh\n# a comment\n```\n\n# Title", true],
    ["## Only a part", false],
    ["```sh\n# a comment\n```\n\nText", false],
    ["~~~\n# never closed\n", false],
  ])("%j: %s", (content, expected) => {
    expect(hasMainHeading(content)).toBe(expected);
  });
});
