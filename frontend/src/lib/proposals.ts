import type { Proposal } from "../types/note";

const KINDS: Record<Proposal["kind"], string> = {
  create: "New note",
  edit: "Change",
  delete: "Deletion",
};

const STATES: Record<Proposal["state"], string> = {
  open: "Waiting",
  accepted: "Accepted",
  rejected: "Rejected",
  withdrawn: "Withdrawn",
};

export function describeKind(proposal: Proposal): string {
  return KINDS[proposal.kind];
}

export function describeState(proposal: Proposal): string {
  const by = proposal.decided_by === null ? "" : ` by ${proposal.decided_by}`;
  return STATES[proposal.state] + by;
}
