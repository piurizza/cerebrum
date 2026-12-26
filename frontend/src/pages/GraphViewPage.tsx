import { NoteGraph } from "../components/Graph/NoteGraph";

export function GraphViewPage() {
  return (
    <div className="graph-view">
      <h1 className="visually-hidden">Graph of the notes and their links</h1>
      <NoteGraph />
    </div>
  );
}
