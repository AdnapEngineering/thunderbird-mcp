"""Read, starred and tagged as Thunderbird shows them now, asked from the add-on.

The local mail files hold no tags, and what they say about read state is often out of date. Reading mail has to work
without the add-on too, so when it can't answer, these fields are left out and a note says why.
"""

from __future__ import annotations

import json
import re

from . import bridge
from .store import Store, _day_ts, _read_prefs

TIMEOUT = 10  # looking up state must not hold up a search
FILTER_TIMEOUT = 60  # a tag or star filter has nothing to fall back on, so give it longer
MAX_SELECT = 5000
DAY = 86400


def select(
    store: Store, *, tag=None, starred=False, unread=False, account=None, folder=None, since=None, before=None
) -> tuple[list | None, str | None]:
    """Ask Thunderbird which messages have this tag, a star, or are unread. Returns (picked for Store.search, note).

    picked is None without any of the three filters, and when Thunderbird can't answer an unread filter. Then the note
    says so and the caller uses the local files. The other two aren't in the files, so for them it's an error.
    """
    if not (tag or starred or unread):
        return None, None
    in_scope = {a.key for a, _, _ in store.resolve(account, folder)}
    accounts = {id: key for id, key in _accounts(store).items() if key in in_scope}
    try:
        got = bridge.call(
            "select",
            timeout=FILTER_TIMEOUT if tag or starred else TIMEOUT,
            tag=tag,
            starred=starred,
            unread=unread,
            accounts=list(accounts),
            since=_day_ts(since) if since else None,
            before=_day_ts(before) if before else None,
            limit=MAX_SELECT,
        )
    except bridge.BridgeError as e:
        if tag or starred:
            raise bridge.BridgeError(f"Can't filter by tag or star. {_reason(e)}") from e
        return None, (
            "unread_only used the local mail files, which can be out of date, and read, starred and tags are left "
            f"out. {_reason(e)}"
        )
    picked = [(accounts[m["account"]], m["headerMessageId"]) for m in got["messages"]]
    notes = []
    if got["total"] > len(picked):
        notes.append(
            f"Only the newest {len(picked)} of {got['total']} messages with this tag, star or unread state were "
            "searched. Use since and before to reach older ones."
        )
    if missing := len(set(picked) - _in_files(store, account)):
        notes.append(
            f"Thunderbird has {missing} more with this tag, star or unread state that can't be searched here: not "
            "downloaded yet, or without a usable Message-ID. Look for them in Thunderbird."
        )
    return picked, " ".join(notes) or None


def _in_files(store: Store, account: str | None) -> set[tuple[str, str]]:
    """The (account, Message-ID without angle brackets) of every message in the local files."""
    targets = store.resolve(account, None)
    store.refresh(targets)
    with store.lock:
        return set(
            store.db.execute(
                f"SELECT account, trim(message_id, '<>') FROM msgs WHERE path IN ({','.join('?' * len(targets))})",
                [str(path) for _, _, path in targets],
            )
        )


def add_state(store: Store, messages: list[dict]) -> str | None:
    """Add read, starred and tags to search results. Returns a note if any are missing."""
    if not messages:
        return None
    with store.lock:
        rows = store.db.execute(
            "SELECT id, account, trim(message_id, '<>'), date_ts FROM msgs"
            " WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps([m["id"] for m in messages]),),
        ).fetchall()
    keys = {id: (account, mid) for id, account, mid, _ in rows}
    dates = [ts for *_, ts in rows]
    in_scope = {account for account, _ in keys.values()}
    accounts = {id: key for id, key in _accounts(store).items() if key in in_scope}
    try:
        got = bridge.call(
            "status",
            timeout=TIMEOUT,
            ids=[mid for _, mid in keys.values() if mid],
            accounts=list(accounts),
            # A day extra on both sides: Thunderbird can read an unusual Date header a little differently.
            since=min(dates, default=0) - DAY,
            before=max(dates, default=0) + DAY,
        )
    except bridge.BridgeError as e:
        return f"read, starred and tags are left out. {_reason(e)}"
    states = {(accounts[m["account"]], m["headerMessageId"]): m for m in got["messages"]}
    missing = 0
    for m in messages:
        if state := states.get(keys.get(m["id"])):
            m.update({k: state[k] for k in ("read", "starred", "tags")})
        else:
            missing += 1
    if missing:
        return (
            f"{missing} of these messages came back without read, starred and tags, because Thunderbird didn't find "
            "them. They may have been deleted since the local copy was made, or have an unusual Message-ID."
        )
    return None


def _accounts(store: Store) -> dict[str, str]:
    """Thunderbird's own account ids, and the names the index uses for them: {"account2": "imap.zoho.com"}."""
    prefs = _read_prefs(store.profile)
    out = {}
    for name, server in prefs.items():
        if m := re.fullmatch(r"mail\.account\.([^.]+)\.server", name):
            out[m[1]] = prefs.get(f"mail.server.{server}.directory-rel", "").rsplit("/", 1)[-1]
    return out


def _reason(e: bridge.BridgeError) -> str:
    if str(e).startswith("Unknown command"):
        return (
            "The add-on installed in Thunderbird is an older version that can't do this. Run `thunderbird-mcp "
            "install-addon`, then install the new add-on file in Thunderbird (setup: README.md)."
        )
    return str(e)
