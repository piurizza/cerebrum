import type { DiffLine } from "../../lib/lineDiff";

const SIGNS: Record<DiffLine["kind"], string> = {
  same: " ",
  removed: "−",
  added: "+",
  gap: "…",
};

// The server dates every save, so this line always differs and says nothing.
export function withoutUpdated(content: string): string {
  return content.replace(/^(---\n(?:(?!---\n).*\n)*?)updated:.*\n/, "$1");
}

export function DiffView({ lines }: { lines: DiffLine[] }) {
  return (
    <pre className="diff">
      {lines.map((line, index) => (
        // The lines of one diff never change places.
        // biome-ignore lint/suspicious/noArrayIndexKey: see above
        <div key={index} className={`diff-line diff-${line.kind}`}>
          <span className="diff-sign">{SIGNS[line.kind]}</span>
          <span>{line.text}</span>
        </div>
      ))}
    </pre>
  );
}
