"""Stored provider keys: add-or-replace, list masked, read for a fetch, remove, and lock the file.

One table (``provider_key``, schema version 3), one row per provider, and four operations. The
module is deliberately small because its job is to be the *only* place a stored key is a string:

* :func:`add_or_replace` validates, persists and returns the **masked record** — never the key, so a
  route cannot leak what it was never handed.
* :func:`masked_records` returns masked records for a settings screen.
* :func:`read` is the one unmasked read, and it exists for exactly one caller: a fetch that needs
  the key to put in a query string (plan D5). It also registers the value with
  :mod:`app.redaction`, so the belt is armed the moment the key leaves the table.
* :func:`remove` deletes a row and reports whether there was one.

Four decisions shape the rest:

1. **The mask shows the last four characters of a key of twelve or more, and nothing below that.**
   That is plan §9 open question 2's recommendation: the point of a mask is to let a person tell two
   keys apart, and four characters do that without disclosing anything an attacker could use. The
   two thresholds are separate numbers on purpose — :data:`MIN_KEY_LENGTH` is what may be *stored*,
   :data:`MASK_MIN_KEY_LENGTH` is what may be *partly shown* — so neither can be relaxed by editing
   the other.

2. **Validation happens here, not in the route.** :func:`validate_key` refuses an empty value, a
   value shorter than :data:`MIN_KEY_LENGTH`, and any value carrying a control character, raising
   ``ValueError`` — which is the app's existing 422 refusal, raised by the same handler that answers
   every other refused input. The control-character rule is not decoration: a newline in a key would
   split a log line in two and defeat a line-oriented redaction. Refusing at the store means both
   write paths (this phase's route and any later CLI) refuse the same things with the same words.

3. **The database file is chmod'ed 0600, and its WAL sidecars are chmod'ed too.** Plan §6 V8 asks
   for ``chmod 0600`` on the file, and the probe behind :func:`restrict_permissions` shows that is
   not sufficient on its own: ``connect`` sets ``PRAGMA journal_mode = WAL``, so a keyed write lands
   in ``market.db-wal``, a **separate** ``0644`` file from which the secret was readable even after
   the main file was locked down. SQLite deletes the sidecars when the last connection closes, so
   the window is real but bounded, and V8's own words call this a reduction rather than an
   elimination — it is documented in the README rather than papered over. The file mode is also why
   :func:`restrict_permissions` never raises: a filesystem that refuses ``chmod`` (a FAT mount, a
   network share) must not turn a key-add into a 500, so a refused chmod is reported by return value
   and the caller decides.

4. **``added_at`` is stored as an ISO-8601 UTC timestamp and read back typed.** The column is TEXT
   (STRICT keeps it honest), the value carries an explicit offset so a naive timestamp can never be
   read as local time, and a malformed stored value raises rather than being guessed at — a
   timestamp the app cannot parse is a fact worth surfacing, not a row worth hiding.

Nothing here imports a route module or the source vocabulary: :func:`masked_records` takes the
"which market uses this provider" answer as a mapping, so the registry walk stays where the registry
is known (the route) and this module keeps knowing only about keys.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from app.db import transaction
from app.redaction import register_secret, unregister_secret

__all__ = [
    "MASK_MIN_KEY_LENGTH",
    "MASK_VISIBLE_CHARS",
    "MIN_KEY_LENGTH",
    "KeyRecord",
    "add_or_replace",
    "mask_key",
    "masked_records",
    "read",
    "remove",
    "restrict_permissions",
    "validate_key",
]

# A provider key shorter than this is not a key: a real one is far longer, and a two-character value
# would collide with ordinary log text. This is the storage floor.
MIN_KEY_LENGTH = 8

# A mask keeps the last four characters only for a key this long; a shorter stored value — which a
# build before MIN_KEY_LENGTH could have written — is rendered as bullets alone, disclosing nothing.
# The two numbers are separate so relaxing one never relaxes the other (module docstring, clause 1).
MASK_MIN_KEY_LENGTH = 12

# How many trailing characters a mask keeps. Four tells two keys apart and discloses too little to
# be useful to anyone else (plan §9 open question 2).
MASK_VISIBLE_CHARS = 4

# The mask itself, spelled once: the same bullet string :data:`app.redaction.REDACTED` uses, so a
# person sees one vocabulary whether a value was masked for display or rewritten out of a log line.
_MASK_BULLETS = "••••"

# A key must be printable and single-line: a control character would split a log record or a
# terminal line, which is exactly the redaction this phase is trying to make hold. Space is allowed
# (it is a legal character in a provider token); everything below it, and DEL, is not.
_CONTROL_CHARS = frozenset(chr(code) for code in range(0x20)) | {"\x7f"}


@dataclass(frozen=True)
class KeyRecord:
    """One stored key as it may be shown: a provider, a mask, when it was added, who uses it.

    There is **no** field holding the key and there will not be one (plan §6 V1): a caller wanting
    the key calls :func:`read`, which is the only function that returns it. The class is frozen so a
    handler cannot edit a record on the way out, and its default ``repr`` renders only these four
    fields — which is the property plan §6 V5 asks for on the request model, applied to the record
    that leaves the store.

    ``used_by`` is the registry entries whose priority list names this provider, sorted, and it is
    passed in rather than computed here (see the module docstring). It is empty for a provider no
    entry lists, which is the honest answer for ``fred`` today (plan D13, R11).
    """

    provider: str
    mask: str
    added_at: dt.datetime
    used_by: tuple[str, ...] = field(default=())

    @classmethod
    def from_row(
        cls,
        row: sqlite3.Row,
        *,
        used_by: Iterable[str] = (),
    ) -> KeyRecord:
        """Map one stored row onto its masked record, dropping the key at this boundary.

        The key is a local string for the length of this call and is never stored on the result, so
        a row cannot become a record with a key attached by a later edit.
        """
        return cls(
            provider=str(row["provider"]),
            mask=mask_key(str(row["key"])),
            added_at=_parse_stamp(str(row["added_at"])),
            used_by=tuple(used_by),
        )


def validate_key(key: str) -> str:
    """Return ``key`` when it is storable, and raise ``ValueError`` naming the problem if not.

    Three refusals, and **no message carries any part of the key** — a refusal is a response body,
    and a response body is exactly what plan §2.2 proves must never carry one:

    * empty, or whitespace only (which is what a pasted key with a stray newline becomes);
    * shorter than :data:`MIN_KEY_LENGTH`;
    * carrying any control character, including the newline a paste can add.

    The value is not trimmed and returned: a key with a leading space is a key the provider will
    reject, and silently trimming it would hide that from the person who pasted it.
    """
    if not key or not key.strip():
        raise ValueError("the key must not be empty")
    if len(key) < MIN_KEY_LENGTH:
        raise ValueError(f"the key must be at least {MIN_KEY_LENGTH} characters, got {len(key)}")
    for position, char in enumerate(key):
        if char in _CONTROL_CHARS:
            raise ValueError(
                "the key must not contain control characters; "
                f"character {position} is {ord(char):#04x}"
            )
    return key


def mask_key(key: str) -> str:
    """Return the mask for ``key``: its last :data:`MASK_VISIBLE_CHARS` characters, or bullets.

    The short branch is reachable only for a value stored before :data:`MIN_KEY_LENGTH` existed —
    :func:`validate_key` refuses anything shorter — but returning a bare mask for such a row is the
    safe answer rather than an error, because a settings screen must be able to render a row it did
    not write.
    """
    if len(key) < MASK_MIN_KEY_LENGTH:
        return _MASK_BULLETS
    return f"{_MASK_BULLETS}{key[-MASK_VISIBLE_CHARS:]}"


def add_or_replace(
    conn: sqlite3.Connection,
    *,
    provider: str,
    key: str,
    added_at: dt.datetime | None = None,
    used_by: Iterable[str] = (),
) -> KeyRecord:
    """Store ``key`` for ``provider``, replacing any existing one, and return the masked record.

    One statement, because ``provider`` is the primary key: ``ON CONFLICT (provider) DO UPDATE``
    makes "a second add replaces rather than duplicates" a property of the schema rather than of a
    read-then-write here. ``added_at`` stamps the key now in force, so a replacement refreshes it.

    The value is validated **before** the write, and it is registered with
    :func:`app.redaction.register_secret` **after** it lands, so a refused add arms nothing.
    """
    validated = validate_key(key)
    stamp = dt.datetime.now(dt.UTC) if added_at is None else added_at
    if stamp.tzinfo is None:
        raise ValueError(f"added_at must be timezone-aware, got {stamp.isoformat()}")
    with transaction(conn):
        conn.execute(
            "INSERT INTO provider_key (provider, key, added_at) VALUES (?, ?, ?)"
            " ON CONFLICT (provider) DO UPDATE SET"
            " key = excluded.key, added_at = excluded.added_at",
            (provider, validated, stamp.isoformat()),
        )
    register_secret(validated)
    return KeyRecord(
        provider=provider,
        mask=mask_key(validated),
        added_at=stamp,
        used_by=tuple(used_by),
    )


def read(conn: sqlite3.Connection, provider: str) -> str | None:
    """Return ``provider``'s key, or ``None`` when none is stored — the one unmasked read.

    For a fetch and nothing else: plan D5 keeps the key out of every response, and the only caller
    that may hold it is the one building a provider request. Reading it registers it with
    :func:`app.redaction.register_secret`, which is what arms the belt for a key stored by a
    previous process — the belt is process-global and starts empty, so without this a restart
    would leave an existing key unredacted.

    A database from before schema version 3 has no ``provider_key`` table; that answers "no key
    stored" rather than an error, because "nothing is stored yet" is the truthful answer and the
    write path is what owns migration.
    """
    row = _select_row(conn, provider)
    if row is None:
        return None
    key = str(row["key"])
    register_secret(key)
    return key


def remove(conn: sqlite3.Connection, provider: str) -> bool:
    """Delete ``provider``'s key and return whether a row was there.

    A removed value is unregistered from the redaction belt: it is no longer a secret this process
    holds, and keeping it registered would mask an unrelated line that happened to contain it. The
    copies already written — a ``-wal`` sidecar, a log line from earlier — are outside this process'
    reach, which is why plan §6 V8 is documented as a reduction.
    """
    row = _select_row(conn, provider)
    if row is None:
        return False
    with transaction(conn):
        cursor = conn.execute("DELETE FROM provider_key WHERE provider = ?", (provider,))
    if cursor.rowcount == 0:  # pragma: no cover - the row was selected above, under no lock
        return False
    unregister_secret(str(row["key"]))
    return True


def masked_records(
    conn: sqlite3.Connection,
    *,
    used_by: Mapping[str, Iterable[str]] | None = None,
) -> list[KeyRecord]:
    """Return every stored key as a masked record, ordered by provider.

    ``used_by`` maps a provider to the registry ids whose priority list names it, and the route
    builds it from the registry it was given (plan D13). A provider missing from the mapping is
    reported as used by nothing, which is the truthful answer for a source no entry lists rather
    than an omission a screen would have to guess at.

    Masking happens **inside the loop**, so a row's key is a local string for the length of one
    iteration and never a value a caller can hold. A database without the table answers an empty
    list: nothing is stored, which is the honest read before the first migration.
    """
    if not _has_table(conn):
        return []
    usage = {} if used_by is None else used_by
    rows = conn.execute(
        "SELECT provider, key, added_at FROM provider_key ORDER BY provider"
    ).fetchall()
    return [KeyRecord.from_row(row, used_by=usage.get(str(row["provider"]), ())) for row in rows]


def restrict_permissions(db_path: Path) -> tuple[Path, ...]:
    """Chmod the database file and its WAL sidecars to ``0600``; return the paths that were locked.

    Returning the locked paths rather than ``None`` lets a test assert what happened without this
    function raising. A missing file is skipped silently — there is nothing to lock yet, and the
    next ``connect`` creates it — and a refused ``chmod`` (a filesystem with no POSIX modes, a file
    owned by someone else) is skipped too, because a key stored on a share that ignores modes is
    still a key that works, while a 500 would lose the write for a cosmetic reason.

    The sidecars are the reason the name is plural. ``connect`` puts every database in WAL mode, so
    a keyed write lands in ``<db>-wal``, a **separate** file SQLite creates with the process umask's
    permissions and deletes when the last connection closes. Locking only ``market.db`` therefore
    leaves the key readable from the sidecar even though the main file is ``0600`` (plan §6 V8, and
    the module docstring's clause 3).
    """
    locked: list[Path] = []
    for candidate in _files_holding_the_database(db_path):
        try:
            candidate.chmod(0o600)
        except OSError:  # pragma: no cover - depends on the host's filesystem
            continue
        locked.append(candidate)
    return tuple(locked)


def _files_holding_the_database(db_path: Path) -> tuple[Path, ...]:
    """Return the main file and whichever SQLite sidecars exist right now.

    The sidecars are named from the path rather than discovered by a directory listing: SQLite's
    spelling is fixed (``-wal``, ``-shm``, and ``-journal`` for a rollback journal), and a listing
    could chmod an unrelated neighbour's file.
    """
    return tuple(
        path for path in (db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")) if path.is_file()
    )


def _select_row(conn: sqlite3.Connection, provider: str) -> sqlite3.Row | None:
    """Return ``provider``'s row, or ``None`` when the table or the row is absent."""
    if not _has_table(conn):
        return None
    row = conn.execute(
        "SELECT provider, key, added_at FROM provider_key WHERE provider = ?", (provider,)
    ).fetchone()
    return row if isinstance(row, sqlite3.Row) else None


def _has_table(conn: sqlite3.Connection) -> bool:
    """Return whether this database has ``provider_key``, which a pre-v3 file does not.

    A catalog probe rather than a ``try/except OperationalError`` around the query: a failed
    statement is an error the connection has to be told about, and this is the same idiom
    :func:`app.ingest.store.has_rule_threshold_table` uses for the v2 table.
    """
    row = conn.execute(
        "SELECT count(*) AS n FROM sqlite_master WHERE type = 'table' AND name = 'provider_key'"
    ).fetchone()
    return row is not None and int(row["n"]) == 1


def _parse_stamp(raw: str) -> dt.datetime:
    """Parse a stored ISO-8601 ``added_at``, refusing a naive or malformed one.

    A stored timestamp is written by this module as aware UTC, so an unparseable or naive value
    means the row was written by something else. Raising is right: a settings screen showing a
    guessed "when" is worse than a route reporting a corrupt row.
    """
    try:
        stamp = dt.datetime.fromisoformat(raw)
    except ValueError:
        raise ValueError(f"stored added_at is not an ISO-8601 timestamp: {raw!r}") from None
    if stamp.tzinfo is None:
        raise ValueError(f"stored added_at has no UTC offset: {raw!r}")
    return stamp
