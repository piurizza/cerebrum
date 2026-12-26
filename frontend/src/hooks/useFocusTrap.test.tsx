import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRef, useState } from "react";
import { expect, it } from "vitest";
import { useFocusTrap } from "./useFocusTrap";

function Trap({ name, onClose }: { name: string; onClose: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  const [isDialogOpen, setIsDialogOpen] = useState(false);
  useFocusTrap(ref, true, () =>
    ref.current ? ref.current.querySelector<HTMLElement>(".start") : null,
  );
  return (
    <>
      <div ref={ref}>
        <button type="button" onClick={onClose}>
          {`Close ${name}`}
        </button>
        <button type="button" className="start" onClick={() => setIsDialogOpen(true)}>
          {`Open from ${name}`}
        </button>
      </div>
      {isDialogOpen && <Trap name="dialog" onClose={() => setIsDialogOpen(false)} />}
    </>
  );
}

function Page() {
  const [isOpen, setIsOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setIsOpen(true)}>
        Menu
      </button>
      {isOpen && <Trap name="drawer" onClose={() => setIsOpen(false)} />}
    </>
  );
}

it("gives the focus back one layer at a time", async () => {
  render(<Page />);
  const button = (name: string) => screen.getByRole("button", { name });
  await userEvent.click(button("Menu"));
  expect(button("Open from drawer")).toHaveFocus();
  await userEvent.click(button("Open from drawer"));
  expect(button("Open from dialog")).toHaveFocus();
  await userEvent.click(button("Close dialog"));
  expect(button("Open from drawer")).toHaveFocus();
  await userEvent.click(button("Close drawer"));
  expect(button("Menu")).toHaveFocus();
});
