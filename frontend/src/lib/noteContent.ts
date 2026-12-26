const EXTERNAL_PREFIXES = ["http://", "https://", "mailto:", "#"];

// Characters percent-encoded when the app writes a link target: the ones that
// would end or break a markdown link destination. Accented letters and the
// rest are written as they are. Mirrors `format_link_target` in
// backend/src/cerebrum/notes/parser.py; both run the cases in
// fixtures/markdown-link-targets.json.
const ENCODED_IN_TARGETS = new Set([...' #%()<>[]\\"']);

/** A path written as a markdown link target, e.g. `My Note.md` as
 * `My%20Note.md`, so the link still works when the name has spaces. */
export function formatLinkTarget(path: string): string {
  return [...path]
    .map((char) =>
      ENCODED_IN_TARGETS.has(char) || char.charCodeAt(0) < 0x20
        ? [...new TextEncoder().encode(char)]
            .map((byte) => `%${byte.toString(16).toUpperCase().padStart(2, "0")}`)
            .join("")
        : char,
    )
    .join("");
}

/** Decode the percent-escapes in a link target's path (`My%20Note.md`),
 * leaving a stray `%` that isn't one (`50%off.md`) as written. */
function decodeLinkPath(path: string): string {
  return path.replace(/(?:%[0-9A-Fa-f]{2})+/g, (escapes) => {
    try {
      return decodeURIComponent(escapes);
    } catch {
      return escapes;
    }
  });
}

/** A link target as written, without the angle brackets markdown allows
 * around one that holds spaces (`<My Note.md>`). */
function unwrapTarget(target: string): string {
  return target.startsWith("<") && target.endsWith(">")
    ? target.slice(1, -1).trim()
    : target;
}
/** The frontmatter block as the backend finds it (python-frontmatter): blank
 * lines may come before it, and its `---` lines may be longer or end in
 * spaces. A save keeps such lines as they were written. */
const FRONTMATTER_PATTERN = /^\s*-{3,}[^\S\n]*\n(?:[\s\S]*?\n)??-{3,}[^\S\n]*(?:\n|$)/;

/**
 * Normalize a relative path (`.`/`..`/segments) against the linking note's
 * directory, producing a vault-relative path. Shared by `resolveLinkTarget`
 * and `resolveAttachmentTarget` -- both resolve a relative reference the
 * same way, they just differ on which targets they're willing to resolve at
 * all (`.md` files only vs. anything non-external).
 */
function normalizeRelativePath(sourcePath: string, target: string): string | null {
  const sourceDir = sourcePath.split("/").slice(0, -1);
  const combined = [...sourceDir, ...target.split("/")];

  const parts: string[] = [];
  for (const part of combined) {
    if (part === "." || part === "") continue;
    if (part === "..") {
      if (parts.length > 0) parts.pop();
      continue;
    }
    parts.push(part);
  }

  return parts.length > 0 ? parts.join("/") : null;
}

/**
 * Resolve a markdown link target relative to the linking note's directory.
 * Mirrors backend/src/cerebrum/notes/parser.py's resolve_link_target --
 * keep the two in sync (see SPEC.md section 3, "Link resolution rule").
 *
 * Returns the normalized vault-relative path if it points at a `.md` file,
 * or null if it's external/non-markdown (not something to intercept for
 * in-app navigation).
 */
export function resolveLinkTarget(sourcePath: string, target: string): string | null {
  const written = unwrapTarget(target);
  if (EXTERNAL_PREFIXES.some((prefix) => written.startsWith(prefix))) {
    return null;
  }

  const path = decodeLinkPath(written.split("#")[0]);
  if (!path.endsWith(".md")) {
    return null;
  }

  return normalizeRelativePath(sourcePath, path);
}

/**
 * Resolve an embedded image's markdown `src` relative to the linking note's
 * directory, the same way `resolveLinkTarget` resolves `.md` links --
 * except attachments aren't `.md` files, so there's no extension
 * requirement. Still short-circuits `EXTERNAL_PREFIXES` so an absolute/
 * external image URL (e.g. `https://example.com/foo.png`) is correctly
 * identified as "don't try to fetch this through the attachments API" and
 * left for the caller to render as-is.
 */
export function resolveAttachmentTarget(
  sourcePath: string,
  target: string,
): string | null {
  const written = unwrapTarget(target);
  if (EXTERNAL_PREFIXES.some((prefix) => written.startsWith(prefix))) {
    return null;
  }

  // `#page=3` opens a PDF there in other apps; it is no part of the name.
  const file = written.replace(/#page=\d+$/, "");
  return normalizeRelativePath(sourcePath, decodeLinkPath(file));
}

/** A line that looks like `key: value`: not a comment, a list item or a
 * quotation. */
const KEY_LINE = /^\s*[^\s#>*-].*?:(?:\s|$)/;

/** Keys on one line: `{title: X}`. */
const ONE_LINE_KEYS = /^\s*\{.*\}\s*(?:#.*)?$/;

/** A first line that makes the block a list or a quoted text, even with a
 * `key: value` in it: `- a: 1`, `[a: 1]`, `"Life: a journey"`. */
const NOT_KEYS = /^\s*(?:-\s|\[|"[^"]*"\s*$|'[^']*'\s*$)/;

/** The frontmatter block with its `---` lines, or null. As in the backend, a
 * block that holds text or a list is the start of the note's text: only one
 * with keys, or nothing but comments, counts. */
export function frontmatterOf(rawContent: string): string | null {
  const block = rawContent.match(FRONTMATTER_PATTERN)?.[0];
  if (block === undefined) return null;
  const inside = block.trim().split("\n").slice(1, -1);
  const lines = inside.filter((line) => /^\s*[^\s#]/.test(line));
  if (lines.length === 0) return block;
  if (ONE_LINE_KEYS.test(lines[0])) return block;
  if (NOT_KEYS.test(lines[0])) return null;
  return lines.some((line) => KEY_LINE.test(line)) ? block : null;
}

/** Strip the leading YAML frontmatter block, leaving just the note body. */
export function stripFrontmatter(rawContent: string): string {
  return rawContent.slice(frontmatterOf(rawContent)?.length ?? 0);
}

/** How many lines `stripFrontmatter` removes from the top of
 * `rawContent`, so that line N of the body is line N + this of the file.
 * The block it removes always ends with a line break, so counting `\n`
 * counts its lines, a CRLF once. */
export function frontmatterLineCount(rawContent: string): number {
  return (frontmatterOf(rawContent)?.split("\n").length ?? 1) - 1;
}

/** A `title` or `created` key with its whole value: the rest of its line, and
 * every indented line after it, with the blank lines between them. A value
 * over several lines must go as one, or what is left of it would be read as
 * part of the key before it. */
const IDENTITY_FIELD =
  /^(["']?)(?:title|created)\1[ \t]*:(?:[^\S\n].*)?\n(?:(?:[^\S\n]*\n)*[^\S\n]+\S.*\n)*/gm;

/** Remove the `title` and `created` frontmatter keys from a note's raw
 * content, leaving everything else (body, other frontmatter such as
 * `tags`) unchanged. Used when applying a note template: the backend stamps
 * a fresh `created` only when the field is absent, and a template, saved
 * like any note, has one. Without this, a note created from it would
 * inherit the *template's* creation date and title. */
export function stripTemplateIdentityFields(rawContent: string): string {
  const frontmatter = frontmatterOf(rawContent);
  if (frontmatter === null) return rawContent;

  const body = rawContent.slice(frontmatter.length);
  return frontmatter.replace(IDENTITY_FIELD, "") + body;
}

/**
 * Compute the relative link text to write in `sourcePath` so it resolves
 * to `targetPath` under the link-resolution rule (relative to the linking
 * file's own directory) -- the insertion-side inverse of
 * `resolveLinkTarget`. Mirrors backend/src/cerebrum/notes/parser.py's
 * `_relative_link_text` (via `posixpath.relpath`).
 */
export function relativeLinkPath(sourcePath: string, targetPath: string): string {
  const sourceDir = sourcePath.split("/").slice(0, -1);
  const targetParts = targetPath.split("/");
  const targetDir = targetParts.slice(0, -1);
  const targetFilename = targetParts.at(-1) as string;

  let commonLen = 0;
  while (
    commonLen < sourceDir.length &&
    commonLen < targetDir.length &&
    sourceDir[commonLen] === targetDir[commonLen]
  ) {
    commonLen++;
  }

  const upSegments = Array(sourceDir.length - commonLen).fill("..");
  const downSegments = [...targetDir.slice(commonLen), targetFilename];
  return [...upSegments, ...downSegments].join("/");
}

/** Whether a note's text has a `# Heading`, not counting a comment in a code
 * block. */
export function hasMainHeading(content: string): boolean {
  const prose = stripFrontmatter(content).replace(
    /^ {0,3}(`{3,}|~{3,})[\s\S]*?(?:^ {0,3}\1|$(?![\s\S]))/gm,
    "",
  );
  return /^# \S/m.test(prose);
}
