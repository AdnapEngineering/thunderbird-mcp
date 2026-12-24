"""Finds the conversation a message belongs to, by following its In-Reply-To and References headers.

Subjects are never compared: joining unrelated mail is worse than returning a short conversation.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict

from .store import MOZ_DELETED, Store, _fmt_ts, message_ids, not_read
from .text import short

# The most messages to list. It is also the most that may refer to one message before that stops counting as a
# link: some mailing lists and notification systems put the same made-up reference in thousands of messages.
MAX_MESSAGES = 100


def find(store: Store, msg_id: int) -> dict:
    """The conversation around a message, oldest first, and what is known to be missing from it."""
    rows, failed = _rows(store, msg_id)
    if not rows or rows[0]["id"] != msg_id:
        raise KeyError(f"No message with id {msg_id}; run a search again (the index may have been rebuilt)")
    # Messages are linked by Message-ID. Copies in several folders count as one, but a few senders use the same
    # Message-ID for different messages, so those are told apart by their headers.
    asked = _name(rows[0])
    listed: defaultdict[str, dict[tuple, sqlite3.Row]] = defaultdict(dict)
    parents: defaultdict[str, set[str]] = defaultdict(set)
    replies: defaultdict[str, set[str]] = defaultdict(set)
    for r in rows:
        deleted = r["status"] & MOZ_DELETED
        if deleted and r["id"] != msg_id:
            continue
        name = _name(r)
        if not deleted:
            listed[name].setdefault(_headers(r), r)
        for parent in f"{r['in_reply_to'] or ''} {r['refs'] or ''}".split():
            parents[name].add(parent)
            replies[parent].add(name)

    steps, crowded = _walk(asked, parents, replies)
    found = [r for name in steps if name in listed for r in listed[name].values()]
    missing = sum(name not in listed and name not in crowded for name in steps)
    unfollowed = len(set().union(*(replies[name] for name in crowded)) - steps.keys())
    shown = sorted(found, key=lambda r: (steps[_name(r)], abs(r["date_ts"] - rows[0]["date_ts"]), r["id"]))
    shown = shown[:MAX_MESSAGES]

    notes = []
    if _headers(rows[0]) not in listed.get(asked, {}):
        notes.append(f"Message {msg_id} itself has been deleted, so it is not listed.")
    if missing:
        notes.append(
            f"The conversation refers to {missing} message{'s' * (missing > 1)} not in the local mail: deleted, never"
            " downloaded, or an id the sender's system made up."
        )
    if len(shown) < len(found):
        notes.append(f"Only {len(shown)} of {len(found)} messages are listed, the closest to the one asked for.")
    if unfollowed:
        notes.append(
            f"{unfollowed} other messages share a reference with these. They are left out because that many usually"
            " come from a mailing list or notification system; use search_messages to look through them."
        )
    if failed:
        notes.append(not_read(failed))
    out = {
        "messages": [_summary(r, rows[0]) for r in sorted(shown, key=lambda r: (r["date_ts"], r["id"]))],
        "missing": missing,
        "truncated": len(shown) < len(found) or unfollowed > 0 or bool(failed),
    }
    return out | ({"note": " ".join(notes)} if notes else {})


def _walk(asked: str, parents: dict[str, set[str]], replies: dict[str, set[str]]) -> tuple[dict[str, int], set[str]]:
    """Follow the links both ways. Returns how many steps away each message is, and the ones with too many replies."""
    steps, crowded, queue = {asked: 0}, set(), [asked]
    for name in queue:  # grows as more turn up
        links = parents[name]
        if len(replies[name]) > MAX_MESSAGES and name != asked:
            crowded.add(name)
        else:
            links = links | replies[name]
        for other in links - steps.keys():
            steps[other] = steps[name] + 1
            queue.append(other)
    return steps, crowded


def _rows(store: Store, msg_id: int) -> tuple[list[sqlite3.Row], list[str]]:
    """Every indexed message: the one asked for first, then the copy to list when Gmail keeps several.

    Also the folders that could not be read."""
    targets = store.resolve(None, None)
    failed = store.refresh(targets)
    with store.lock:
        cur = store.db.cursor()
        cur.row_factory = sqlite3.Row
        rows = cur.execute(
            "SELECT id, date_ts, sender, recipients, subject, message_id, account, folder, status, in_reply_to, refs"
            f" FROM msgs WHERE path IN ({','.join('?' * len(targets))})"
            " ORDER BY id != ?, folder LIKE '%/All Mail', folder LIKE '%/Important', folder LIKE '%/Starred', id",
            [str(path) for _, _, path in targets] + [msg_id],
        ).fetchall()
    return rows, failed


def _headers(r: sqlite3.Row) -> tuple:
    """The same for copies of a message, and different for others that share its Message-ID."""
    return r["message_id"], r["date_ts"], r["sender"], r["recipients"], r["subject"]


def _name(r: sqlite3.Row) -> str:
    ids = message_ids(r["message_id"])
    return ids[0] if ids else r["message_id"] or f"row{r['id']}"


def _summary(r: sqlite3.Row, asked: sqlite3.Row) -> dict:
    """The same fields as in search_messages, except read, starred and tags, which the tool adds."""
    out = {
        "id": r["id"],
        "date": _fmt_ts(r["date_ts"]),
        "from": short(r["sender"]),
        "to": short(r["recipients"]),
        "subject": short(r["subject"]),
        "account": r["account"],
        "folder": r["folder"],
    }
    return out | ({"asked_for": True} if _headers(r) == _headers(asked) else {})
