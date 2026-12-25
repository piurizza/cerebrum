// Re-export of the generated OpenAPI schema type (see types/auth.ts for the
// pattern and why the `_Pin*` type exists). Do not hand-edit; edit the
// backend model and regenerate instead.
import type { components } from "../api/generated/schema";
import type { EqualKeys, Expect } from "./pinSchema";

export type VaultSettings = components["schemas"]["VaultSettings"];
export type _PinVaultSettings = Expect<
  EqualKeys<
    VaultSettings,
    | "daily_note_folder"
    | "templates_folder"
    | "link_format"
    | "home_note"
    | "daily_heading"
    | "read_only"
  >
>;

export type VaultInfo = components["schemas"]["VaultInfo"];
export type _PinVaultInfo = Expect<
  EqualKeys<
    VaultInfo,
    | "name"
    | "is_default"
    | "read_only"
    | "role"
    | "manages"
    | "link_format"
    | "note_problems"
    | "open_proposals"
    | "history"
    | "logs_reads"
    | "ok"
    | "status"
    | "source"
    | "unavailable_reason"
  >
>;

export type RemovedVault = components["schemas"]["RemovedVault"];
export type _PinRemovedVault = Expect<EqualKeys<RemovedVault, "name" | "removed_at">>;

export type CreatedVault = components["schemas"]["CreatedVault"];
export type _PinCreatedVault = Expect<EqualKeys<CreatedVault, "vault" | "adopted">>;

/** What the caller may do in a vault: its level on the access ladder. */
export type VaultRole = VaultInfo["role"];
