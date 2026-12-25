import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { makeApiToken } from "../../test/factories";
import { limitsOf, NO_LIMITS, TokenLimitFields } from "./TokenLimitFields";
import { TokenList } from "./TokenList";

function Form({ vaults }: { vaults?: string[] }) {
  const [value, setValue] = useState(NO_LIMITS);
  return (
    <>
      <TokenLimitFields value={value} onChange={setValue} vaults={vaults} />
      <output>{JSON.stringify(limitsOf(value))}</output>
    </>
  );
}

describe("TokenLimitFields", () => {
  it("asks for an end and for some of the vaults", async () => {
    render(<Form vaults={["notes", "work"]} />);
    const result = screen.getByRole("status");
    expect(result).toHaveTextContent('{"expires_in_days":null,"vaults":null}');
    await userEvent.type(screen.getByRole("spinbutton"), "30");
    await userEvent.click(screen.getByRole("checkbox", { name: "work" }));
    expect(result).toHaveTextContent('{"expires_in_days":30,"vaults":["work"]}');
    await userEvent.click(screen.getByRole("checkbox", { name: "work" }));
    expect(result).toHaveTextContent('{"expires_in_days":30,"vaults":null}');
  });

  it("asks for no vault where there is one", () => {
    render(<Form vaults={["notes"]} />);
    expect(screen.queryByRole("checkbox")).toBeNull();
  });
});

describe("TokenList", () => {
  it("says when a token ends and what it is for", () => {
    const past = { expires_at: "2020-01-01T00:00:00Z", expired: true };
    const tokens = [
      makeApiToken(1, "old", past),
      makeApiToken(2, "scoped", { vaults: ["work", "home"] }),
      makeApiToken(3, "lost", { vaults: [] }),
    ];
    render(<TokenList tokens={tokens} onRevoke={async () => {}} />);
    expect(screen.getByText("Expired")).toBeVisible();
    expect(screen.getByText(/^Ended /)).toBeVisible();
    expect(screen.getByText("Only for work, home")).toBeVisible();
    expect(screen.getByText("Its vaults are gone")).toBeVisible();
  });
});
