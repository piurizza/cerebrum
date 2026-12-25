import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { makeVaultInfo } from "../../test/renderWithVault";
import type { PropertyKey } from "../../types/note";

const mockGet = vi.fn<(vault: string | null) => Promise<PropertyKey[]>>();
vi.mock("../../api/client", async () => {
  const actual =
    await vi.importActual<typeof import("../../api/client")>("../../api/client");
  return { ...actual, getProperties: (vault: string | null) => mockGet(vault) };
});

import { ApiError } from "../../api/client";
import { PropertiesSection } from "./PropertiesSection";

const VAULTS = [makeVaultInfo("notes", { is_default: true }), makeVaultInfo("hr")];

beforeEach(() => {
  mockGet.mockReset().mockResolvedValue([]);
});

describe("PropertiesSection", () => {
  it("lists each vault's keys with their notes", async () => {
    mockGet.mockImplementation((vault) =>
      Promise.resolve(
        vault === "hr"
          ? [
              { key: "status", notes: 12 },
              { key: "stauts", notes: 1 },
            ]
          : [],
      ),
    );
    render(<PropertiesSection vaults={VAULTS} />);

    expect((await screen.findByText("stauts")).closest("li")).toHaveTextContent(
      "stauts 1 note",
    );
    expect(screen.getByText("status").closest("li")).toHaveTextContent(
      "status 12 notes",
    );
    expect(screen.getByText("No note has frontmatter.")).toBeInTheDocument();
  });

  it("says when a list failed and tries again", async () => {
    mockGet.mockRejectedValue(new ApiError("boom", 500));
    render(<PropertiesSection vaults={VAULTS.slice(0, 1)} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("boom");

    mockGet.mockResolvedValue([{ key: "status", notes: 1 }]);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("status")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });
});
