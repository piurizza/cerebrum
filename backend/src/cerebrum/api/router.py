from __future__ import annotations

from fastapi import APIRouter, Depends

from cerebrum.api import (
    account,
    activity,
    admin,
    attachments,
    board,
    folders,
    graph,
    history,
    instance_settings,
    notes,
    proposals,
    recall,
    reviews,
    search,
    status,
    tags,
    tasks,
    tokens,
    trash,
    vault_access_owner,
    vault_preferences,
    vault_settings,
    vaults,
    version,
)
from cerebrum.api.deps import (
    get_caller,
    get_vault_access,
    refuse_read_only_writes,
    vault_path_parameter,
)

# `Depends(get_caller)` makes every route included below protected by
# default -- new routes must opt out explicitly rather than opt in, which
# is what closes the "someone forgets to add auth" failure mode this unit
# exists to retire. `health.router` is deliberately NOT included here (see
# main.py): it's mounted directly on `app` instead, since it must stay
# reachable with no `Authorization` header at all (Docker healthcheck).
# `refuse_read_only_writes` likewise refuses a read-only token on every
# method but GET, on every route below and any added later (KTD4), but for the
# reads it names itself.
api_router = APIRouter(
    dependencies=[Depends(get_caller), Depends(refuse_read_only_writes)]
)

# The routes that read or write one vault. Each resolves the vault it
# serves through `deps.get_vault` (which also applies the access rule), so
# none may read the main vault's folder or settings from `get_settings()`.
# The router-level `get_vault_access` checks access for every route even
# so, a route added later that forgets to ask for its vault included;
# FastAPI runs it once per request however many dependencies ask for it.
vault_router = APIRouter(dependencies=[Depends(get_vault_access)])
vault_router.include_router(search.router)
# graph.router registers `/notes/{path:path}/backlinks` — it must be
# included before notes.router's catch-all `/notes/{path:path}`, or the
# generic route swallows the request first (Starlette matches in order).
vault_router.include_router(graph.router)
# The same goes for `/notes/{path:path}/history`.
vault_router.include_router(history.router)
vault_router.include_router(notes.router)
# `/attachments`, `/tasks`, `/trash` and `/vault-settings` share no path prefix with
# anything above, so their inclusion order doesn't matter.
vault_router.include_router(attachments.router)
vault_router.include_router(tasks.router)
vault_router.include_router(tags.router)
vault_router.include_router(folders.router)
vault_router.include_router(reviews.router)
vault_router.include_router(board.router)
vault_router.include_router(proposals.router)
vault_router.include_router(trash.router)
vault_router.include_router(vault_settings.router)

# Included twice (KTD6): under `/v/{vault}` for any vault by name, and
# bare as the permanent alias for the main vault. Only the first is in the
# OpenAPI schema, where `vault_path_parameter` declares its `{vault}`
# segment; the bare copy takes no vault name at all (`get_vault_access`
# reads it from the path only). Neither copy can shadow the other: every
# bare path starts with one of the prefixes above, never `/v/`.
api_router.include_router(
    vault_router,
    prefix="/v/{vault}",
    dependencies=[Depends(vault_path_parameter)],
)
api_router.include_router(vault_router, include_in_schema=False)

# `/vaults`, `/tokens`, `/admin`..., `/instance-settings`, `/account`
# share no path prefix with each other or with the vault routes above
# (`{vault}` never spans a slash, so `/vaults` can't reach
# `/v/{vault}/...`), so inclusion order doesn't matter.
api_router.include_router(vaults.router)
api_router.include_router(search.several_vaults_router)
api_router.include_router(recall.router)
api_router.include_router(tokens.router)
# `admin.router`'s own routes each additionally depend on `require_admin`
# (see admin.py) -- this router-level `get_caller` still runs first as
# `api_router`'s default, `require_admin` layers the `is_admin` check, and
# the refusal of a read-only token, on top.
api_router.include_router(admin.router)
# Each route of `vault_access_owner.router` checks the caller's own level in
# the vault it names (owner, or maintainer for the review period), admins
# counting as owners of all.
api_router.include_router(vault_access_owner.router)
# Readable by anyone who may use the vault, changed by its maintainers, owners
# and admins; the routes check each themselves.
api_router.include_router(vault_preferences.router)
api_router.include_router(instance_settings.router)
api_router.include_router(activity.router)
api_router.include_router(account.router)
api_router.include_router(version.router)
api_router.include_router(status.router)
