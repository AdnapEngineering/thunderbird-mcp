"""Finds how to unsubscribe from a sender, from the List-Unsubscribe header of stored mail.

It only reports. Nothing here opens a link, sends mail or writes a link anywhere: each link was chosen by the
sender and identifies the user, so the user decides what to do with it.
"""

from __future__ import annotations

import re
from email.header import decode_header
from email.parser import BytesHeaderParser
from urllib.parse import parse_qsl, unquote, urlsplit

from .store import MOZ_DELETED, Store, _fmt_ts, not_read
from .text import short

NEWEST = 20  # messages to look at per sender and account
MAX_LINKS = 5
MAX_HEADER = 10_000
MAX_TARGET = 2_000
NOTE = (
    "Only the user opens these. Each link identifies them, so don't save it or share it. Check that the host fits "
    "the sender. Don't unsubscribe from real spam: that confirms the address is in use."
)
FOLD = re.compile(r"\r?\n[ \t]+")
# A named host only, so no IP addresses or bare names, which could point into the home network.
HOST = re.compile(r"([a-z0-9_-]+\.)+[a-z][a-z0-9-]*", re.I)
MAILBOX = re.compile(r"[\w.!#$%&'*+/=?^`{|}~-]+", re.ASCII)


def address_of(sender: str) -> str:
    """The address in a From header, found the same way as addressOf in the add-on."""
    m = re.search(r"<([^<>]+)>\s*$", sender)
    return (m[1] if m else sender).strip().lower()


def find(store: Store, senders: list[str], account: str | None = None) -> dict:
    """The newest usable unsubscribe links of each exact sender address, for each account it writes to."""
    senders = [s.strip().lower() for s in senders if s.strip()]
    bad = [s for s in senders if "@" not in s.strip("@") or any(c in s for c in " <>,;")]
    if not senders or bad:
        raise ValueError(f"senders must be full email addresses like news@example.com (got {bad or senders})")
    targets = store.resolve(account, None)
    if account and not targets:
        raise ValueError(f"No account matches {account!r}")
    failed = store.refresh(targets)
    logins = {str(path): acct.label for acct, _, path in targets}
    mail: dict[str, dict[str, dict]] = {s: {} for s in senders}  # sender -> account -> newest messages
    with store.lock:
        rows = store.db.execute(
            "SELECT id, path, folder, date_ts, sender, subject, message_id FROM msgs"
            f" WHERE path IN ({','.join('?' * len(logins))}) AND (status & ?) = 0 ORDER BY date_ts DESC",
            [*logins, MOZ_DELETED],
        )
        for id, path, folder, ts, sender, subject, mid in rows:
            address = address_of(sender)
            if address in mail:
                newest = mail[address].setdefault(logins[path], {})
                if len(newest) < NEWEST:  # counts copies once, because Gmail keeps them in several folders
                    about = {"id": id, "date": _fmt_ts(ts), "subject": short(subject), "folder": folder}
                    newest.setdefault((mid, ts, subject) if mid else id, about)
    out = []
    for sender, accounts in mail.items():
        if not accounts:
            out.append({"sender": sender, "links": [], "note": "No mail from this address in the local mail files."})
        for login, newest in accounts.items():
            out.append({"sender": sender, "account": login, **_newest_links(store, list(newest.values()))})
    return {"senders": out, "note": f"{NOTE} {not_read(failed)}" if failed else NOTE}


def _newest_links(store: Store, messages: list[dict]) -> dict:
    read = skipped = 0
    for about in messages:
        try:
            raw, _ = store.raw(about["id"])
        except (KeyError, OSError):  # moved or removed since the index was read
            continue
        links, one_click, left_out = parse(raw)
        read += 1
        skipped += left_out
        if links:
            note = {"note": _left_out(left_out)} if left_out else {}
            return {"links": links, "one_click": one_click, "message": about, **note}
    if skipped:
        note = _left_out(skipped)
    elif read:
        note = f"No unsubscribe header in the newest {read} message{'s' if read > 1 else ''}."
    else:
        note = "The messages could not be read; try again."
    return {"links": [], "note": note}


def _left_out(n: int) -> str:
    return f"{n} target{'s were' if n > 1 else ' was'} left out: not a plain https or mailto link."


def parse(raw: bytes) -> tuple[list[dict], bool, int]:
    """Read one message: its usable links, whether it offers one-click unsubscribe, and how many it left out."""
    msg = BytesHeaderParser().parsebytes(raw)
    value = ", ".join(str(v) for v in msg.get_all("List-Unsubscribe", []))
    if len(value) > MAX_HEADER:
        return [], False, 1
    value = _decode(value)
    # RFC 2369 puts each target in < >, but some senders leave the brackets out.
    found = re.findall(r"<([^<>]*)>", value) or [
        t.strip(" \t,<>") for t in re.split(r"[,\s](?=(?:https?|mailto):)", value, flags=re.I)
    ]
    found = list(dict.fromkeys(t.strip(" \t") for t in found if t.strip(" \t")))
    links = [link for link in map(_link, found) if link][:MAX_LINKS]
    # RFC 8058: one-click is an https target plus exactly this value.
    post = ["".join(str(v).split()).lower() for v in msg.get_all("List-Unsubscribe-Post", [])]
    one_click = post == ["list-unsubscribe=one-click"] and any(k["url"][:6].lower() == "https:" for k in links)
    return links, one_click, len(found) - len(links)


def _decode(value: str) -> str:
    """A header as one line, with encoded words decoded."""
    # A long target can be wrapped inside its brackets; RFC 2369 says to ignore that space.
    value = re.sub(r"<[^<>]*>", lambda m: FOLD.sub("", m[0]), value)
    value = FOLD.sub(" ", value)
    try:
        parts = decode_header(value)
        return "".join(p if isinstance(p, str) else p.decode(charset or "ascii", "replace") for p, charset in parts)
    except Exception:  # unknown charset or broken encoding
        return value


def _link(target: str) -> dict | None:
    """The target and the host it leads to, or None if it isn't a plain https or mailto link."""
    # Visible ASCII only: no spaces, control or invisible characters, or letters that look like others.
    if len(target) > MAX_TARGET or not re.fullmatch(r"[!-~]+", target):
        return None
    try:
        url = urlsplit(target)
        url.port  # raises if it isn't a number
    except ValueError:
        return None
    if url.scheme == "https" and "@" not in url.netloc:  # an @ means a username or password
        host = url.hostname or ""
    elif url.scheme == "mailto":
        # Other fields, such as cc and bcc, would send the user's mail to people the host doesn't show.
        fields = {k.lower() for k, _ in parse_qsl(url.query, keep_blank_values=True)}
        mailbox, _, host = unquote(url.path).rpartition("@")
        if not MAILBOX.fullmatch(mailbox) or fields - {"subject", "body"} or not unquote(url.query).isprintable():
            return None
    else:
        return None
    return {"url": target, "host": host.lower()} if HOST.fullmatch(host) else None
