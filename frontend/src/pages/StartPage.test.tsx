import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { makeNoteMeta } from "../test/factories";
import type { NoteMeta } from "../types/note";

const mockUseNotes =
  vi.fn<() => { notes: NoteMeta[]; error: string | null; loading: boolean }>();
vi.mock("../context/NotesContext", () => ({ useNotes: () => mockUseNotes() }));

const mockHomeNote = vi.fn<() => string>();
vi.mock("../hooks/useHomeNote", () => ({ useHomeNote: () => mockHomeNote() }));

const mockVault = vi.fn<() => string | null>();
vi.mock("../context/VaultContext", () => ({ useVault: () => mockVault() }));
vi.mock("./HomePage", () => ({ HomePage: () => <p>tag browser</p> }));

import { StartPage } from "./StartPage";

const NOTES = [
  makeNoteMeta("index.md", "Home"),
  makeNoteMeta("a.md", "A"),
  makeNoteMeta("moc/My Home.md", "My Home"),
];

function Address() {
  return <p data-testid="address">{useLocation().pathname}</p>;
}

function renderAtFront() {
  return render(
    <MemoryRouter initialEntries={["/"]}>
      <Routes>
        <Route path="/" element={<StartPage />} />
        <Route path="/notes/*" element={<Address />} />
        <Route path="/v/:vault/notes/*" element={<Address />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("StartPage", () => {
  beforeEach(() => {
    mockUseNotes.mockReturnValue({ notes: NOTES, error: null, loading: false });
    mockHomeNote.mockReturnValue("");
    mockVault.mockReturnValue(null);
  });

  it("shows the tag browser when the vault has no home note", () => {
    renderAtFront();
    expect(screen.getByText("tag browser")).toBeInTheDocument();
  });

  it("opens the home note when it exists", () => {
    mockHomeNote.mockReturnValue("index.md");
    renderAtFront();
    expect(screen.getByTestId("address")).toHaveTextContent("/notes/index.md");
  });

  it("opens a nested home note under the vault's own address", () => {
    mockVault.mockReturnValue("work");
    mockHomeNote.mockReturnValue("moc/My Home.md");
    renderAtFront();
    expect(screen.getByTestId("address")).toHaveTextContent(
      "/v/work/notes/moc/My%20Home.md",
    );
  });

  it("falls back to the tag browser when the home note is missing", () => {
    mockHomeNote.mockReturnValue("gone.md");
    renderAtFront();
    expect(screen.getByText("tag browser")).toBeInTheDocument();
  });

  it("waits for the note list before redirecting", () => {
    mockHomeNote.mockReturnValue("index.md");
    mockUseNotes.mockReturnValue({ notes: [], error: null, loading: true });
    renderAtFront();
    expect(screen.getByText("tag browser")).toBeInTheDocument();
  });
});
