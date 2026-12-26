import { fireEvent, render, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { GraphResponse } from "../../types/note";

// `react-force-graph-2d` paints on a `<canvas>` via a third-party force
// layout -- irrelevant to what this component is responsible for (the
// API-to-graph-data transform and the callbacks it hands the library).
// Stubbing it as a prop-capturing component lets the tests assert on
// exactly what `NoteGraph` computed and passed down, without needing a
// real canvas or force simulation in jsdom (mirrors MarkdownEditor.test.tsx's
// stubbing of @uiw/react-codemirror). A plain module-level variable, not a
// shared helper: Vitest's `vi.mock` hoisting only recognizes variables it
// can statically move above the mock call (a `mock`-prefixed `vi.fn()`, or a
// value from `vi.hoisted`) -- a value built by calling an imported factory
// isn't eligible, so each mocked file owns its own capture variable.
// biome-ignore lint/suspicious/noExplicitAny: captured props mirror whatever shape NoteGraph passes; typing them narrowly would just re-describe the library's own (untyped-here) prop surface.
let capturedProps: any = null;
const mockGraphMethods = {
  d3Force: () => undefined,
  zoom: vi.fn(() => 1),
  zoomToFit: vi.fn(),
};
vi.mock("react-force-graph-2d", () => ({
  // biome-ignore lint/suspicious/noExplicitAny: see capturedProps above.
  default: (props: any) => {
    capturedProps = props;
    if (props.ref) props.ref.current = mockGraphMethods;
    return null;
  },
}));

const mockNavigate = vi.fn<() => void>();
vi.mock("react-router-dom", () => ({
  useNavigate: () => mockNavigate,
}));

const mockGetGraph = vi.fn<() => Promise<GraphResponse>>();
// `encodeNotePath` is real logic worth exercising as-is (matches
// MarkdownPreview.test.tsx's pattern) -- only `getGraph` touches the
// network and needs mocking.
vi.mock("../../api/client", async () => {
  const actual =
    await vi.importActual<typeof import("../../api/client")>("../../api/client");
  return { ...actual, getGraph: () => mockGetGraph() };
});

vi.mock("../../context/ThemeContext", () => ({
  useTheme: () => ({ theme: "light", toggleTheme: vi.fn() }),
}));

// Importing after the mocks above are registered, matching how vi.mock's
// hoisting requires them to be declared -- import placement doesn't matter
// for the hoisted calls themselves, but keeping the subject-under-test
// import last documents the dependency order for readers.
import { NoteGraph } from "./NoteGraph";

const graphResponse: GraphResponse = {
  nodes: [
    { path: "notes/a.md", title: "A", exists: true },
    { path: "notes/b.md", title: "B", exists: false },
  ],
  edges: [{ source: "notes/a.md", target: "notes/b.md" }],
};

beforeEach(() => {
  capturedProps = null;
  mockNavigate.mockClear();
  mockGetGraph.mockReset();
  mockGetGraph.mockResolvedValue(graphResponse);
});

// Mirrors NoteGraph.tsx's own (unexported) `resolveColorToken` exactly, so
// the nodeColor test above can assert the specific mapping rather than
// just distinctness -- see that test's comment.
function resolveColorTokenForTest(varName: string): string {
  const probe = document.createElement("span");
  probe.style.color = `var(${varName})`;
  document.body.appendChild(probe);
  const resolved = getComputedStyle(probe).color;
  document.body.removeChild(probe);
  return resolved;
}

async function renderGraph() {
  render(<NoteGraph />);
  await waitFor(() => expect(capturedProps?.graphData.nodes).toHaveLength(2));
  return capturedProps;
}

describe("NoteGraph", () => {
  it("maps each API node into graphData.nodes with an id equal to its path", async () => {
    const props = await renderGraph();

    expect(props.graphData.nodes).toEqual([
      { id: "notes/a.md", path: "notes/a.md", title: "A", exists: true },
      { id: "notes/b.md", path: "notes/b.md", title: "B", exists: false },
    ]);
  });

  it("maps each API edge into graphData.links with source/target", async () => {
    const props = await renderGraph();

    expect(props.graphData.links).toEqual([
      { source: "notes/a.md", target: "notes/b.md" },
    ]);
  });

  it("nodeColor maps exists:true to --accent and exists:false to --text-faint", async () => {
    const props = await renderGraph();

    // jsdom's getComputedStyle never resolves CSS custom properties -- it
    // echoes the literal `var(--name)` string regardless of what index.css
    // defines -- so two different variable names are trivially "different"
    // even if NoteGraph.tsx's exists ? ... : ... branches were swapped.
    // Resolving each token independently the same way NoteGraph.tsx's own
    // resolveColorToken does, and asserting the specific mapping (not just
    // distinctness), catches that swap.
    expect(props.nodeColor({ exists: true })).toBe(
      resolveColorTokenForTest("--accent"),
    );
    expect(props.nodeColor({ exists: false })).toBe(
      resolveColorTokenForTest("--text-faint"),
    );
  });

  it("onNodeClick navigates to the clicked node's encoded path when it exists", async () => {
    const props = await renderGraph();

    props.onNodeClick({ id: "notes/a.md", exists: true });

    expect(mockNavigate).toHaveBeenCalledWith("/notes/notes/a.md");
  });

  it("onNodeClick does not navigate when the clicked node does not exist", async () => {
    const props = await renderGraph();

    props.onNodeClick({ id: "notes/b.md", exists: false });

    expect(mockNavigate).not.toHaveBeenCalled();
  });

  it("names the notes, those with the most links first, and none over another", async () => {
    mockGetGraph.mockResolvedValue({
      nodes: [
        { path: "lone.md", title: "Lone", exists: true },
        { path: "hub.md", title: "Hub", exists: true },
        { path: "a.md", title: "A", exists: true },
      ],
      edges: [{ source: "a.md", target: "hub.md" }],
    });
    render(<NoteGraph />);
    await waitFor(() => expect(capturedProps?.graphData.nodes).toHaveLength(3));
    const { nodes } = capturedProps.graphData;
    expect(nodes[2].title).toBe("Lone");

    const drawn: string[] = [];
    const canvas = {
      measureText: (text: string) => ({ width: text.length * 6 }),
      strokeText: () => {},
      fillText: (text: string) => drawn.push(text),
    };
    function drawAll(places: number[]) {
      drawn.length = 0;
      // The layout writes the places onto the nodes.
      places.forEach((x, i) => {
        Object.assign(nodes[i], { x, y: 0 });
      });
      capturedProps.onRenderFramePost(canvas, 1);
      return drawn;
    }
    expect(drawAll([0, 200, 5])).toEqual([nodes[0].title, nodes[1].title]);
    expect(drawAll([0, 200, 400])).toHaveLength(3);
  });

  it("keeps the graph in view until someone moves it", async () => {
    const { container } = render(<NoteGraph />);
    await waitFor(() => expect(capturedProps?.graphData.nodes).toHaveLength(2));
    mockGraphMethods.zoomToFit.mockClear();

    capturedProps.onEngineTick();
    capturedProps.onEngineStop();
    expect(mockGraphMethods.zoomToFit).toHaveBeenCalledTimes(2);

    fireEvent.wheel(container.firstElementChild as Element);
    capturedProps.onEngineTick();
    capturedProps.onEngineStop();
    expect(mockGraphMethods.zoomToFit).toHaveBeenCalledTimes(2);
  });
});
