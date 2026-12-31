from __future__ import annotations

from dataclasses import replace
from itertools import zip_longest
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from starlette.datastructures import State

from cerebrum.api.deps import (
    get_auth_db,
    get_caller,
    get_scope,
    get_vault,
    refuse_unknown_query,
)
from cerebrum.api.errors import Refusal
from cerebrum.api.paging import (
    NEXT_CURSOR_DOC,
    CursorParam,
    set_next_cursor,
)
from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore
from cerebrum.index.db import has_search_words, parse_for, snippets
from cerebrum.index.paging import filtered_notes_page
from cerebrum.index.scope import EVERY_NOTE, NoteScope
from cerebrum.notes.models import SearchHit
from cerebrum.search import hybrid
from cerebrum.search.turns import taking_turns
from cerebrum.vaults import VaultNotFoundError, VaultRuntime, access_vault

router = APIRouter()
# Not vault-scoped: it checks the access to every vault it is given itself.
several_vaults_router = APIRouter()

# The most ranked hits a word search returns. Any-word matching means a
# common word can match most of a large vault; past this many, the rest are
# the weakest matches. A query of only filters is a listing, by path, and keeps
# every note unless the caller asks for a page.
SEARCH_LIMIT = 200


# How far into the ranked hits `offset` reaches.
MAX_OFFSET = 10_000

ModeParam = Annotated[
    hybrid.Mode | None,
    Query(
        description=(
            "`keyword`, `hybrid` (keyword and meaning together) or "
            "`meaning`. Without it, `hybrid` where search by meaning is "
            "set up."
        )
    ),
]

MODE_HEADER = "X-Search-Mode"
MEANING_SKIPPED_HEADER = "X-Search-Meaning-Skipped"
CORRECTED_HEADER = "X-Search-Corrected"

_HEADERS_DOC: dict[int | str, dict[str, Any]] = {
    200: {
        "headers": {
            **NEXT_CURSOR_DOC[200]["headers"],
            MODE_HEADER: {
                "description": "The mode used: `keyword`, `hybrid` or `meaning`.",
                "schema": {"type": "string"},
            },
            MEANING_SKIPPED_HEADER: {
                "description": (
                    "Why search by meaning, asked for or on by default, was "
                    "not used; the hits are then those of `keyword`."
                ),
                "schema": {"type": "string"},
            },
            CORRECTED_HEADER: {
                "description": (
                    "The query the hits are for, percent-encoded, when no note "
                    "matched yours: its words are the nearest the notes have."
                ),
                "schema": {"type": "string"},
            },
        }
    }
}


@router.get(
    "/search",
    response_model=list[SearchHit],
    responses=_HEADERS_DOC,
    dependencies=[Depends(refuse_unknown_query)],
)
# The arguments are the query, its filters and the page, each optional.
@taking_turns
def search(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    response: Response,
    q: str = "",
    mode: ModeParam = None,
    limit: Annotated[
        int | None,
        Query(
            ge=1,
            le=500,
            description=(
                "The most to return. Without it, everything for a search of "
                f"filters alone; a search with words never gives over {SEARCH_LIMIT}."
            ),
        ),
    ] = None,
    offset: Annotated[
        int,
        Query(
            ge=0,
            le=MAX_OFFSET,
            description=(
                "How many of the best hits to pass over. Only for a search with words."
            ),
        ),
    ] = 0,
    cursor: CursorParam = None,
    scope: NoteScope = Depends(get_scope),
    vault: VaultRuntime = Depends(get_vault),
) -> list[SearchHit]:
    if not has_search_words(vault.index, q):
        if offset:
            raise HTTPException(
                status_code=422,
                detail="A search of filters alone takes a cursor, not an offset",
            )
        hits, next_cursor = filtered_notes_page(
            vault.index, q, limit=limit, cursor=cursor, scope=scope
        )
        set_next_cursor(response, next_cursor)
        return hits
    if cursor is not None:
        # Ranked hits have no fixed place to go on from.
        raise HTTPException(
            status_code=422, detail="Only a search of filters alone takes a cursor"
        )
    most = min(limit or SEARCH_LIMIT, SEARCH_LIMIT)
    answer = hybrid.answer(vault.index, q, offset + most, mode=mode, scope=scope)
    response.headers[MODE_HEADER] = answer.mode or "keyword"
    if answer.skipped is not None:
        response.headers[MEANING_SKIPPED_HEADER] = answer.skipped
    if answer.corrected is not None:
        response.headers[CORRECTED_HEADER] = quote(answer.corrected)
    return _with_snippets(vault, answer.corrected or q, answer.hits[offset:])


def _with_snippets(
    vault: VaultRuntime,
    query: str,
    hits: list[SearchHit],
    scope: NoteScope = EVERY_NOTE,
) -> list[SearchHit]:
    around = snippets(vault.index, query, [hit.path for hit in hits], scope)
    for hit in hits:
        hit.snippet = around.get(hit.path)
    return hits


class VaultHit(SearchHit):
    # The name of the vault the note is in.
    vault: str


class SearchedVault(BaseModel):
    name: str
    # How it was searched, None for a search of filters alone.
    mode: hybrid.Mode | None
    # Why meaning, asked for or on by default, had no part in it.
    meaning_skipped: str | None
    # The query its hits are for, when no note of any vault matched yours: the
    # words are the nearest its notes have.
    corrected: str | None


class VaultsAnswer(BaseModel):
    hits: list[VaultHit]
    vaults: list[SearchedVault]


@several_vaults_router.get(
    "/search-vaults",
    response_model=VaultsAnswer,
    dependencies=[Depends(refuse_unknown_query)],
)
# The arguments are the query, the vaults and the filters.
@taking_turns
def search_vaults(  # pylint: disable=too-many-arguments,too-many-positional-arguments,too-many-locals
    request: Request,
    vault: Annotated[
        list[Annotated[str, Field(min_length=1)]],
        Query(
            min_length=1,
            description="The vaults to search, by name: `vault=notes&vault=work`.",
        ),
    ],
    q: str = "",
    mode: ModeParam = None,
    limit: Annotated[
        int, Query(ge=1, le=SEARCH_LIMIT, description="The most to return, in all.")
    ] = 50,
    scope: NoteScope = Depends(get_scope),
    caller: Caller = Depends(get_caller),
    auth_db: AccountsStore = Depends(get_auth_db),
) -> VaultsAnswer:
    """Searches several vaults at once, as `/v/{vault}/search` searches one.
    The hits are the best of each vault, then the second best of each, and so
    on, in the order the vaults are given: a `score` says nothing about the
    hits of another vault; replaced notes come last. 404 when any of them is
    missing or not readable by the caller, and 503 when one can't be searched
    now, rather than an answer that leaves a vault out."""
    runtimes = searchable_vaults(request.app.state, auth_db, caller, vault)
    # A filter where one of the vaults has the key is one in all of them.
    keys = {
        wanted.key
        for runtime in runtimes
        for wanted in parse_for(runtime.index, q).filters
    }
    scope = replace(scope, keys=frozenset(keys))
    searched: list[SearchedVault] = []
    ranked: list[list[tuple[VaultRuntime, SearchHit]]] = []
    answers = _answers(runtimes, q, limit, mode, scope)
    for runtime, answer in zip(runtimes, answers, strict=True):
        searched.append(
            SearchedVault(
                name=runtime.config.name,
                mode=answer.mode,
                meaning_skipped=answer.skipped,
                corrected=answer.corrected,
            )
        )
        ranked.append([(runtime, hit) for hit in answer.hits])
    # A replaced note is last here too, whichever vault it is in.
    kept = sorted(in_turn(ranked), key=lambda found: found[1].superseded_by is not None)
    kept = kept[:limit]
    for runtime, answer in zip(runtimes, answers, strict=True):
        own = [hit for owner, hit in kept if owner is runtime]
        _with_snippets(runtime, answer.corrected or q, own, scope)
    return VaultsAnswer(
        hits=[in_vault(owner, hit) for owner, hit in kept], vaults=searched
    )


def _answers(
    runtimes: list[VaultRuntime],
    query: str,
    limit: int,
    mode: hybrid.Mode | None,
    scope: NoteScope,
) -> list[hybrid.Answer]:
    """The answer of each vault. Other spellings are only tried when no vault
    has the words: they are not wrong where one has them."""
    answers: list[hybrid.Answer] = []
    for correct in (False, True):
        answers = [
            hybrid.answer(
                runtime.index, query, limit, mode=mode, scope=scope, correct=correct
            )
            for runtime in runtimes
        ]
        if any(answer.hits for answer in answers):
            break
    return answers


def in_turn[Hit](ranked: list[list[Hit]]) -> list[Hit]:
    """The first of each list, then the second of each, and so on."""
    return [hit for rank in zip_longest(*ranked) for hit in rank if hit is not None]


def in_vault(vault: VaultRuntime, hit: SearchHit) -> VaultHit:
    return VaultHit(vault=vault.config.name, **hit.model_dump())


def searchable_vaults(
    state: State,
    auth_db: AccountsStore,
    caller: Caller,
    names: list[str] | None,
) -> list[VaultRuntime]:
    """The vaults `names`, each once, or without any the main vault. Refuses the
    first that is not there for `caller`, and only then the first that can't be
    searched now: trying again doesn't help against the former."""
    runtimes = []
    for name in dict.fromkeys(names or [state.default_vault]):
        try:
            runtimes.append(access_vault(state, auth_db, caller, name, "read").runtime)
        except VaultNotFoundError as exc:
            # The same for a vault that doesn't exist and one the caller may
            # not use, so that no names are learned: the main vault's neither.
            detail = f"Vault not found: {name}" if names else "Vault not found"
            raise Refusal(404, detail, "vault_not_found") from exc
    for runtime in runtimes:
        if runtime.status == "indexing":
            detail = "is still being indexed; try again soon"
        elif runtime.status == "unavailable":
            detail = "can't be read right now"
        else:
            continue
        raise HTTPException(
            status_code=503, detail=f"The vault {runtime.config.name} {detail}"
        )
    return runtimes
