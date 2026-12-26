import { useEffect, useState } from "react";
import ForceGraph2D from "react-force-graph-2d";
import { useNavigate } from "react-router-dom";
import { getGraph } from "../../api/client";
import { useTheme } from "../../context/ThemeContext";
import { useVault } from "../../context/VaultContext";
import { noteRoute } from "../../lib/routes";
import type { GraphResponse } from "../../types/note";

/** Resolves a CSS custom property (e.g. one of `index.css`'s `light-dark()`
 * tokens) to its actual rendered color. `getComputedStyle` on the custom
 * property itself would return the literal `light-dark(...)` text, not
 * the resolved value -- `light-dark()` only resolves when applied to a
 * real CSS property, so this applies it to a detached element's `color`
 * and reads that back instead. Needed because `react-force-graph-2d`
 * paints on a `<canvas>`, which can't read CSS variables directly. */
function resolveColorToken(varName: string): string {
  const probe = document.createElement("span");
  probe.style.color = `var(${varName})`;
  document.body.appendChild(probe);
  const resolved = getComputedStyle(probe).color;
  document.body.removeChild(probe);
  return resolved;
}

function resolveColors() {
  return {
    background: resolveColorToken("--bg"),
    link: resolveColorToken("--border"),
    node: resolveColorToken("--accent"),
    ghostNode: resolveColorToken("--text-faint"),
  };
}

export function NoteGraph() {
  const [graph, setGraph] = useState<GraphResponse>({ nodes: [], edges: [] });
  const navigate = useNavigate();
  const vault = useVault();
  // Re-derives the graph's canvas colors from the app's actual CSS custom
  // properties (U5's redesigned palette) instead of a second, independent
  // set of hardcoded hex values -- otherwise this view would keep
  // rendering the pre-redesign palette after every other surface moved
  // on. They are read in an effect, as the page takes a new theme's colours
  // only after the render that brings it (see ThemeProvider).
  const { themeId } = useTheme();
  const [colors, setColors] = useState(resolveColors);
  // biome-ignore lint/correctness/useExhaustiveDependencies: the theme decides what the tokens resolve to.
  useEffect(() => setColors(resolveColors()), [themeId]);

  useEffect(() => {
    getGraph(vault).then(setGraph).catch(console.error);
  }, [vault]);

  return (
    <ForceGraph2D
      graphData={{
        nodes: graph.nodes.map((node) => ({ id: node.path, ...node })),
        links: graph.edges.map((edge) => ({
          source: edge.source,
          target: edge.target,
        })),
      }}
      backgroundColor={colors.background}
      nodeLabel="title"
      nodeColor={(node) => (node.exists ? colors.node : colors.ghostNode)}
      linkColor={() => colors.link}
      onNodeClick={(node) => {
        if (!node.exists) return;
        navigate(noteRoute(vault, String(node.id)));
      }}
    />
  );
}
