import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { DEFAULT_THEME, findTheme, THEMES } from "./themes";

const css = readFileSync(resolve(__dirname, "../index.css"), "utf-8");

function tokens(id: string): Record<string, string> {
  const block = css.match(
    new RegExp(`:root\\[data-theme="${id}"\\]\\s*\\{([^}]*)\\}`),
  )?.[1];
  if (!block) throw new Error(`index.css has no block for theme "${id}"`);
  return Object.fromEntries(
    [...block.matchAll(/--([\w-]+):\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()]),
  );
}

function channels(hex: string): number[] {
  return [1, 3, 5].map((at) => Number.parseInt(hex.slice(at, at + 2), 16));
}

function mix(top: string, below: string, part: number): string {
  const under = channels(below);
  return `#${channels(top)
    .map((value, i) => Math.round(value * part + under[i] * (1 - part)))
    .map((value) => value.toString(16).padStart(2, "0"))
    .join("")}`;
}

/** WCAG 2.1's contrast ratio of two colours. */
function contrast(one: string, other: string): number {
  const [light, dark] = [one, other]
    .map((hex) => {
      const [r, g, b] = channels(hex).map((value) => {
        const part = value / 255;
        return part <= 0.03928 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4;
      });
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    })
    .sort((a, b) => b - a);
  return (light + 0.05) / (dark + 0.05);
}

describe("themes", () => {
  it("has unique ids and a default for each mode", () => {
    expect(new Set(THEMES.map((t) => t.id)).size).toBe(THEMES.length);
    expect(findTheme(DEFAULT_THEME.light)?.mode).toBe("light");
    expect(findTheme(DEFAULT_THEME.dark)?.mode).toBe("dark");
    expect(THEMES.filter((t) => t.mode === "light").length).toBeGreaterThan(1);
    expect(THEMES.filter((t) => t.mode === "dark").length).toBeGreaterThan(1);
  });

  it.each(THEMES.map((t) => [t.id, t] as const))(
    "%s: the swatch colours match its block in index.css",
    (id, theme) => {
      const css = tokens(id);
      expect(theme.preview.bg).toBe(css.bg);
      expect(theme.preview.text).toBe(css.text);
      expect(theme.preview.accent).toBe(css.accent);
    },
  );

  it.each(THEMES.map((t) => [t.id] as const))(
    "%s: sets every colour token the app reads",
    (id) => {
      const set = Object.keys(tokens(id));
      for (const token of [
        "bg",
        "bg-sidebar",
        "bg-subtle",
        "border",
        "text",
        "text-muted",
        "text-faint",
        "accent",
        "accent-fg",
        "danger",
        "danger-bg",
        "highlight-bg",
      ]) {
        expect(set, `${id} lacks --${token}`).toContain(token);
      }
    },
  );

  it.each(THEMES.map((t) => [t.id] as const))("%s: can be read", (id) => {
    const colors = tokens(id);
    const least = id.startsWith("hc-") ? 7 : 4.5;
    for (const text of ["text", "text-muted", "text-faint", "accent", "danger"]) {
      for (const ground of ["bg", "bg-sidebar", "bg-subtle"]) {
        expect(
          contrast(colors[text], colors[ground]),
          `${text} on ${ground}`,
        ).toBeGreaterThanOrEqual(least);
      }
    }
    for (const ground of ["accent", "danger"]) {
      expect(contrast(colors["accent-fg"], colors[ground])).toBeGreaterThanOrEqual(
        least,
      );
    }
    // An error's text on its own ground.
    expect(contrast(colors.danger, colors["danger-bg"])).toBeGreaterThanOrEqual(4.5);
    // The outline of a field, --text-faint thinned out over --bg.
    const part = css.match(
      /--border-strong: color-mix\(in srgb, var\(--text-faint\) (\d+)%, var\(--bg\)\)/,
    )?.[1];
    const outline = colors["border-strong"]
      ? colors.border
      : mix(colors["text-faint"], colors.bg, Number(part) / 100);
    for (const ground of ["bg", "bg-sidebar"]) {
      expect(
        contrast(outline, colors[ground]),
        `outline on ${ground}`,
      ).toBeGreaterThanOrEqual(3);
    }
  });
});
