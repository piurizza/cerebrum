"""Changes to notes that wait for someone to accept them: what the create,
edit and delete of an account with propose access become. They are kept in the
accounts database, not in the vault, so nothing that reads the vault sees one.

An account has at most one open proposal for a note: a further change replaces
it. Every step after the first names the `revision` it is about, so nobody
accepts a text other than the one they read."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from cerebrum.accounts.vault_access import rule_key
from cerebrum.accounts.vault_identity import VAULT_ID_OF_KEY, require_vault_id
from cerebrum.activity import Channel
from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore, Connection, one
from cerebrum.history import recorder as history
from cerebrum.notes.file_lock import named_lock
from cerebrum.notes.models import Note
from cerebrum.notes.parser import parse_note
from cerebrum.notes.service import (
    NoteAlreadyExistsError,
    NoteNotFoundError,
    NoteVersionConflictError,
    decode_note,
    note_version,
    resolve_written_note_path,
    write_note,
)
from cerebrum.notes.trash import discard_note
from cerebrum.settings import VaultConfig

ProposalKind = Literal["create", "edit", "delete"]
ProposalState = Literal["open", "accepted", "rejected", "withdrawn"]

# What one account may leave open in one vault, and the longest text of one.
MOST_OPEN = 200
MOST_CHARACTERS = 1_000_000
# How long a decided proposal can still be looked up.
DECIDED_KEPT_DAYS = 90


def _deciding(config: VaultConfig) -> AbstractContextManager[None]:
    """Held from the look at a proposal to the end of what is done with it, so of
    two people deciding at once one finds it decided. Taken before a note's lock."""
    return named_lock(f"proposals {rule_key(config)}")


class ProposalError(Exception):
    """A proposal can't be made or decided; the text says why."""


class ProposalNotFoundError(ProposalError):
    pass


class ProposalExistsError(ProposalError):
    """The caller already proposed a note where it wants to make a new one."""


class ProposalChangedError(ProposalError):
    """It is no longer what the caller last read, or already decided."""


class Proposal(BaseModel):
    id: int
    path: str
    kind: ProposalKind
    state: ProposalState
    author_id: int
    author: str
    # Goes up with every change to an open proposal.
    revision: int
    created_at: datetime
    updated_at: datetime
    # Of a decided one: who accepted or rejected it, when and why.
    decided_by: str | None
    decided_at: datetime | None
    reason: str | None


class ProposalText(Proposal):
    # The proposed text; null for a delete, and once accepted or withdrawn.
    text: str | None
    # The note it was made from: null for a new one.
    base_version: str | None
    base_text: str | None


@dataclass(frozen=True)
class _Base:
    """A note as it is now; both None when there is none."""

    version: str | None = None
    text: str | None = None


def _base(root: Path, path: str) -> _Base:
    try:
        raw = resolve_written_note_path(root, path).read_bytes()
    except FileNotFoundError:
        return _Base()
    return _Base(note_version(raw), decode_note(raw))


def _kind(text: str | None, base: _Base) -> ProposalKind:
    if text is None:
        return "delete"
    return "create" if base.version is None else "edit"


_COLUMNS = (
    "p.id, p.path, p.kind, p.state, p.user_id AS author_id, u.username AS author,"
    " p.revision, p.created_at, p.updated_at, r.username AS decided_by,"
    " p.decided_at, p.reason"
)
_FROM = (
    " FROM proposals p JOIN users u ON u.id = p.user_id"
    " LEFT JOIN users r ON r.id = p.decided_by"
)


class VaultProposals:
    """The proposals of one vault."""

    def __init__(self, auth_db: AccountsStore, config: VaultConfig) -> None:
        self._db = auth_db
        self._config = config
        with auth_db.reading() as conn:
            self._vault_id = require_vault_id(conn, rule_key(config))

    def save(  # pylint: disable=too-many-arguments
        self,
        caller: Caller,
        channel: Channel,
        path: str,
        text: str,
        *,
        must_not_exist: bool = False,
        must_exist: bool = False,
        expected_version: str | None = None,
    ) -> Proposal:
        """Propose `text` for the note at `path`, new or not, under the
        conditions a save has (`write_note`), and refused as one is."""
        with _deciding(self._config):
            base = _base(self._config.root, path)
            mine = self.open_for(int(caller.user_id), path)
            if must_not_exist:
                if base.version is not None:
                    raise NoteAlreadyExistsError(path)
                if mine is not None:
                    raise ProposalExistsError(
                        f"You already proposed this note (proposal {mine.id})"
                    )
            if must_exist and base.version is None:
                if mine is not None:
                    raise ProposalExistsError(
                        f"There is no note at '{path}' yet, only your proposal "
                        f"{mine.id} to make it: change that one's text, or "
                        "withdraw it"
                    )
                raise NoteNotFoundError(path)
            if expected_version is not None and base.version != expected_version:
                raise NoteVersionConflictError(path)
            return self._put(caller, channel, path, text, base)

    def modify(
        self, caller: Caller, channel: Channel, path: str, change: Callable[[str], str]
    ) -> Proposal:
        """Propose what `change` makes of the text the caller already proposed for
        the note, or of the note: a second change adds to the first."""
        with _deciding(self._config):
            mine = self.open_for(int(caller.user_id), path)
            if mine is not None and mine.text is not None:
                text = change(mine.text)
                _check_text(path, text)
                self._replace(mine, text, _Base(mine.base_version, mine.base_text))
                return self.get(mine.id)
            base = _base(self._config.root, path)
            if base.text is None:
                raise NoteNotFoundError(path)
            return self._put(caller, channel, path, change(base.text), base)

    def delete(
        self,
        caller: Caller,
        channel: Channel,
        path: str,
        *,
        expected_version: str | None = None,
    ) -> Proposal:
        with _deciding(self._config):
            base = _base(self._config.root, path)
            if base.version is None:
                raise NoteNotFoundError(path)
            if expected_version is not None and base.version != expected_version:
                raise NoteVersionConflictError(path)
            return self._put(caller, channel, path, None, base)

    def _put(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        caller: Caller,
        channel: Channel,
        path: str,
        text: str | None,
        base: _Base,
    ) -> Proposal:
        """`text` is None to delete the note. The caller holds `_deciding`."""
        if text is not None:
            _check_text(path, text)
        _refuse_nul(text, base)
        now = datetime.now(UTC)
        user_id = int(caller.user_id)
        with self._db.writing() as conn:
            self._forget_decided(conn)
            mine = one(
                conn.execute(
                    "SELECT COUNT(*) AS every,"
                    " COUNT(*) FILTER (WHERE path = %s) AS same FROM proposals"
                    " WHERE vault_id = %s AND user_id = %s AND state = 'open'",
                    (path, self._vault_id, user_id),
                )
            )
            if mine["every"] >= MOST_OPEN and not mine["same"]:
                raise ProposalError(
                    f"You have {MOST_OPEN} open proposals here, the most there can "
                    "be: withdraw some, or wait until they are decided"
                )
            saved = conn.execute(
                "INSERT INTO proposals (vault_id, path, kind, user_id, channel, text,"
                " base_version, base_text, created_at, updated_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (vault_id, user_id, hashtextextended(path, 0))"
                " WHERE state = 'open'"
                " DO UPDATE SET kind = excluded.kind, channel = excluded.channel,"
                " text = excluded.text, base_version = excluded.base_version,"
                " base_text = excluded.base_text, updated_at = excluded.updated_at,"
                " revision = proposals.revision + 1 RETURNING id",
                (
                    self._vault_id,
                    path,
                    _kind(text, base),
                    user_id,
                    channel,
                    text,
                    base.version,
                    base.text,
                    now,
                    now,
                ),
            )
            proposal_id = one(saved)["id"]
        return self.get(proposal_id)

    def _forget_decided(self, conn: Connection) -> None:
        since = datetime.now(UTC) - timedelta(days=DECIDED_KEPT_DAYS)
        conn.execute(
            "DELETE FROM proposals WHERE state != 'open' AND decided_at < %s",
            (since,),
        )

    def listed(
        self, *, author: int | None, is_open: bool, limit: int, path: str | None = None
    ) -> tuple[list[Proposal], int]:
        """The newest `limit`, of everyone or of `author`, for any note or the
        one at `path`, and how many there are."""
        where = (
            " WHERE p.vault_id = %s AND (p.state = 'open') = %s"
            " AND (%s::bigint IS NULL OR p.user_id = %s)"
            " AND (%s::text IS NULL OR p.path = %s)"
        )
        values = (self._vault_id, is_open, author, author, path, path)
        with self._db.reading() as conn:
            total = conn.execute(f"SELECT COUNT(*) AS n{_FROM}{where}", values)
            count = int(one(total)["n"])
            rows = conn.execute(
                f"SELECT {_COLUMNS}{_FROM}{where}"
                " ORDER BY COALESCE(p.decided_at, p.updated_at) DESC, p.id DESC"
                " LIMIT %s",
                (*values, limit),
            ).fetchall()
        return [Proposal(**row) for row in rows], count

    def get(self, proposal_id: int) -> ProposalText:
        with self._db.reading() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS}, p.text, p.base_version, p.base_text{_FROM}"
                " WHERE p.vault_id = %s AND p.id = %s",
                (self._vault_id, proposal_id),
            ).fetchone()
        if row is None:
            raise ProposalNotFoundError("There is no such proposal")
        return ProposalText(**row)

    def open_for(self, user_id: int, path: str) -> ProposalText | None:
        """What `user_id` has open for the note at `path`."""
        with self._db.reading() as conn:
            row = conn.execute(
                "SELECT id FROM proposals WHERE vault_id = %s AND user_id = %s"
                " AND path = %s AND state = 'open'",
                (self._vault_id, user_id, path),
            ).fetchone()
        return None if row is None else self.get(row["id"])

    def _open(self, proposal_id: int, revision: int) -> ProposalText:
        found = self.get(proposal_id)
        if found.state != "open":
            raise ProposalChangedError(f"This proposal is already {found.state}")
        if found.revision != revision:
            raise ProposalChangedError(
                "This proposal was changed since you read it: read it again"
            )
        return found

    def revise(
        self, proposal_id: int, revision: int, text: str, *, version: str | None
    ) -> Proposal:
        """Put `text` in place of the proposed one. Its author wrote it looking at
        the note at `version` (None for no note), so that is the note it is made
        from now; `NoteVersionConflictError` when the note is not there."""
        with _deciding(self._config):
            found = self._open(proposal_id, revision)
            if found.kind == "delete":
                raise ProposalError(
                    "This proposal deletes the note: withdraw it to propose a text"
                )
            _check_text(found.path, text)
            base = _base(self._config.root, found.path)
            if base.version != version:
                raise NoteVersionConflictError(found.path)
            self._replace(found, text, base)
        return self.get(proposal_id)

    def _replace(self, found: Proposal, text: str, base: _Base) -> None:
        _refuse_nul(text, base)
        with self._db.writing() as conn:
            conn.execute(
                "UPDATE proposals SET text = %s, kind = %s, base_version = %s,"
                " base_text = %s, revision = revision + 1, updated_at = %s"
                " WHERE id = %s",
                (
                    text,
                    _kind(text, base),
                    base.version,
                    base.text,
                    datetime.now(UTC),
                    found.id,
                ),
            )

    def withdraw(self, proposal_id: int) -> Proposal:
        with _deciding(self._config):
            self._open(proposal_id, self.get(proposal_id).revision)
            self._decide(proposal_id, "withdrawn", None, None)
        return self.get(proposal_id)

    def reject(
        self, reviewer: Caller, proposal_id: int, revision: int, reason: str
    ) -> Proposal:
        """The text stays for its author, who may propose it again changed."""
        with _deciding(self._config):
            self._open(proposal_id, revision)
            self._decide(proposal_id, "rejected", int(reviewer.user_id), reason)
        return self.get(proposal_id)

    def accept(  # pylint: disable=too-many-arguments
        self,
        reviewer: Caller,
        proposal_id: int,
        revision: int,
        *,
        version: str | None,
        text: str | None,
        trash_days: int,
    ) -> tuple[Proposal, Note | None, str | None]:
        """Do what was proposed: save `text`, or the proposed one when it is
        None, or delete the note. Refused as a save is, with
        `NoteVersionConflictError`, unless the note is still at `version`, the
        one the reviewer compared with (None for no note). Returns the note as
        saved, or where a deleted one is in the trash.

        The note is written before the proposal is marked, so a server killed
        in between leaves one that can only be found out of date."""
        with _deciding(self._config):
            found = self._open(proposal_id, revision)
            root = self._config.root
            note = trashed = None
            with history.change(root, found.kind, str(found.author_id), "proposal"):
                if found.kind == "delete":
                    if version is None:
                        raise NoteNotFoundError(found.path)
                    trashed = discard_note(
                        root,
                        found.path,
                        retention_days=trash_days,
                        expected_version=version,
                    )
                else:
                    try:
                        note = write_note(
                            root,
                            found.path,
                            found.text or "" if text is None else text,
                            must_not_exist=version is None,
                            expected_version=version,
                        )
                    except NoteAlreadyExistsError as exc:
                        raise NoteVersionConflictError(found.path) from exc
            self._decide(proposal_id, "accepted", int(reviewer.user_id), None)
        return self.get(proposal_id), note, trashed

    def _decide(
        self, proposal_id: int, state: str, by: int | None, reason: str | None
    ) -> None:
        kept = state == "rejected"
        with self._db.writing() as conn:
            conn.execute(
                "UPDATE proposals SET state = %s, decided_by = %s, decided_at = %s,"
                " reason = %s, text = CASE WHEN %s THEN text END,"
                " base_text = CASE WHEN %s THEN base_text END WHERE id = %s",
                (
                    state,
                    by,
                    datetime.now(UTC),
                    reason,
                    kept,
                    kept,
                    proposal_id,
                ),
            )


def follow_move(
    auth_db: AccountsStore, config: VaultConfig, old: str, new: str
) -> None:
    """The note at `old` is now at `new`, and so are the proposals for it. One
    whose author has another for `new` stays."""
    with _deciding(config), auth_db.writing() as conn:
        conn.execute(
            "UPDATE proposals AS p SET path = %s, revision = revision + 1"
            f" WHERE vault_id = {VAULT_ID_OF_KEY} AND path = %s AND state = 'open'"
            " AND NOT EXISTS (SELECT 1 FROM proposals AS o WHERE o.state = 'open'"
            " AND o.vault_id = p.vault_id AND o.user_id = p.user_id AND o.path = %s)",
            (new, rule_key(config), old, new),
        )


def count_open(auth_db: AccountsStore, user_id: int) -> dict[str, tuple[int, int]]:
    """Of each vault's key: how many proposals are open, and how many of them
    are `user_id`'s."""
    with auth_db.reading() as conn:
        rows = conn.execute(
            "SELECT v.key, COUNT(*) AS every,"
            " COUNT(*) FILTER (WHERE p.user_id = %s) AS own"
            " FROM proposals p JOIN vaults v ON v.id = p.vault_id"
            " WHERE p.state = 'open' AND v.removed_at IS NULL GROUP BY v.id",
            (user_id,),
        ).fetchall()
    return {row["key"]: (row["every"], row["own"]) for row in rows}


def _refuse_nul(text: str | None, base: _Base) -> None:
    if "\0" in f"{text or ''}{base.text or ''}":
        raise ProposalError(
            "This note has a NUL character in it, which a proposal can't hold"
        )


def _check_text(path: str, text: str) -> None:
    """Refuse now what accepting it would refuse."""
    if len(text) > MOST_CHARACTERS:
        raise ProposalError(
            f"A proposal holds at most {MOST_CHARACTERS:,} characters; this has "
            f"{len(text):,}"
        )
    parse_note(path, text)
