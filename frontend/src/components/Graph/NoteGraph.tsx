import { useEffect, useMemo, useRef, useState } from "react";
import ForceGraph2D, {
  type ForceGraphMethods,
  type NodeObject,
} from "react-force-graph-2d";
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
    link: resolveColorToken("--border-strong"),
    // Of thousands of links, strong ones would hide the notes.
    faintLink: resolveColorToken("--border"),
    node: resolveColorToken("--accent"),
    ghostNode: resolveColorToken("--text-faint"),
    text: resolveColorToken("--text"),
  };
}

type GraphNode = NodeObject<{ path: string; title: string; exists: boolean }>;

const NODE_RADIUS = 4;
const LABEL_SIZE = 12;
const LABEL_LENGTH = 28;
/** Up to this many notes the layout is worked out before the first picture. */
const SETTLED_NODES = 300;
const MAX_FIRST_ZOOM = 2.5;

interface Box {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

function overlaps(a: Box, b: Box): boolean {
  return a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
}

export function NoteGraph() {
  const [graph, setGraph] = useState<GraphResponse>({ nodes: [], edges: [] });
  const navigate = useNavigate();
  const vault = useVault();
  // Read from the page's own tokens, as a canvas can't use CSS variables, and
  // in an effect, as the page takes a new theme's colours only after the
  // render that brings it (see ThemeProvider).
  const { themeId } = useTheme();
  const [colors, setColors] = useState(resolveColors);
  // biome-ignore lint/correctness/useExhaustiveDependencies: the theme decides what the tokens resolve to.
  useEffect(() => setColors(resolveColors()), [themeId]);

  useEffect(() => {
    getGraph(vault).then(setGraph).catch(console.error);
  }, [vault]);

  // Without a size the canvas is as large as the window, and its middle is not
  // where the page's is.
  const boxRef = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState<{ width: number; height: number } | null>(null);
  useEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    const measure = () => setSize({ width: box.clientWidth, height: box.clientHeight });
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(box);
    return () => observer.disconnect();
  }, []);

  // The same object until the notes change: a new one starts the layout again.
  // Those with the most links come first, and so get their name before others.
  const graphData = useMemo(() => {
    const links = new Map<string, number>();
    for (const { source, target } of graph.edges) {
      links.set(source, (links.get(source) ?? 0) + 1);
      links.set(target, (links.get(target) ?? 0) + 1);
    }
    const count = (path: string) => links.get(path) ?? 0;
    return {
      nodes: graph.nodes
        .map((node) => ({ id: node.path, ...node }))
        .sort((a, b) => count(b.path) - count(a.path)),
      links: graph.edges.map(({ source, target }) => ({ source, target })),
    };
  }, [graph]);

  const graphRef = useRef<ForceGraphMethods | undefined>(undefined);
  const isSmall = graphData.nodes.length <= SETTLED_NODES;
  const isShown = size !== null;
  useEffect(() => {
    if (!isShown) return;
    // Notes push each other away only when near, or those without a link would
    // drift so far off that the rest is a dot. A small graph has room for longer
    // links, and so for the names at both ends.
    graphRef.current?.d3Force("charge")?.distanceMax?.(isSmall ? 150 : 600);
    graphRef.current?.d3Force("link")?.distance?.(isSmall ? 60 : 30);
  }, [isShown, isSmall]);

  const isTouched = useRef(false);

  /** Keeps all of it in view while it takes its shape, without blowing up a
   * small graph, and until someone moves or zooms it. */
  function fit() {
    if (isTouched.current || graphData.nodes.length === 0) return;
    graphRef.current?.zoomToFit(0, 48);
    if ((graphRef.current?.zoom() ?? 0) > MAX_FIRST_ZOOM) {
      graphRef.current?.zoom(MAX_FIRST_ZOOM, 0);
    }
  }

  // Also once the layout has stopped, when nothing else would.
  // biome-ignore lint/correctness/useExhaustiveDependencies: another size needs another fit.
  useEffect(fit, [size]);

  const font = useMemo(() => getComputedStyle(document.body).fontFamily, []);

  /** The names, over everything else. One that would cover another is left out,
   * until zooming in makes room for it. */
  function drawNames(canvas: CanvasRenderingContext2D, scale: number) {
    const height = LABEL_SIZE / scale;
    canvas.font = `${height}px ${font}`;
    canvas.textAlign = "center";
    canvas.textBaseline = "top";
    // An edge of the background's colour, for a name that lies over a link.
    canvas.lineJoin = "round";
    canvas.lineWidth = 3 / scale;
    canvas.strokeStyle = colors.background;
    canvas.fillStyle = colors.text;
    const drawn: Box[] = [];
    for (const { x = 0, y = 0, title } of graphData.nodes as GraphNode[]) {
      const text =
        title.length > LABEL_LENGTH ? `${title.slice(0, LABEL_LENGTH - 1)}…` : title;
      const half = canvas.measureText(text).width / 2;
      const top = y + NODE_RADIUS + 3 / scale;
      const box = { left: x - half, right: x + half, top, bottom: top + height * 1.2 };
      if (drawn.some((other) => overlaps(box, other))) continue;
      drawn.push(box);
      canvas.strokeText(text, x, top);
      canvas.fillText(text, x, top);
    }
  }

  return (
    <div
      className="graph-canvas"
      ref={boxRef}
      onPointerDownCapture={() => {
        isTouched.current = true;
      }}
      onWheelCapture={() => {
        isTouched.current = true;
      }}
    >
      {size !== null && (
        <ForceGraph2D
          ref={graphRef}
          width={size.width}
          height={size.height}
          graphData={graphData}
          warmupTicks={isSmall ? 150 : 0}
          backgroundColor={colors.background}
          nodeRelSize={NODE_RADIUS}
          nodeLabel="title"
          nodeColor={(node) => (node.exists ? colors.node : colors.ghostNode)}
          onRenderFramePost={drawNames}
          // Large enough for a finger.
          nodePointerAreaPaint={(node, color, canvas, scale) => {
            canvas.fillStyle = color;
            canvas.beginPath();
            canvas.arc(
              node.x ?? 0,
              node.y ?? 0,
              Math.max(NODE_RADIUS, 14 / scale),
              0,
              2 * Math.PI,
            );
            canvas.fill();
          }}
          linkColor={() => (isSmall ? colors.link : colors.faintLink)}
          onEngineTick={fit}
          onEngineStop={fit}
          onNodeClick={(node) => {
            if (!node.exists) return;
            navigate(noteRoute(vault, String(node.id)));
          }}
        />
      )}
    </div>
  );
}
