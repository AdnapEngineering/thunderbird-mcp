"""Read-only access to a Thunderbird profile's local mbox mail stores.

Thunderbird keeps an offline copy of each IMAP folder (and every Local Folder) as an
mbox file in the profile. This module finds the profile, lists accounts and folders,
and keeps a header index in SQLite (~/.cache/thunderbird-mcp) so searches are fast.
Nothing in the Thunderbird profile is ever written.
"""

from __future__ import annotations

import email
import email.header
import email.policy
import json
import mmap
import os
import re
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from pathlib import Path

from .text import body_text, clean, short, without_targets

HOME = Path.home()
PROFILE_ROOTS = [
    HOME / ".var/app/org.mozilla.thunderbird_esr/.thunderbird",
    HOME / ".var/app/org.mozilla.Thunderbird/.thunderbird",
    HOME / ".var/app/net.thunderbird.Thunderbird/.thunderbird",
    HOME / "snap/thunderbird/common/.thunderbird",
    HOME / ".thunderbird",
    HOME / "Library/Thunderbird/Profiles",  # macOS
]
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", HOME / ".cache")) / "thunderbird-mcp"
SKIP_SUFFIXES = {".msf", ".dat", ".json", ".html", ".sqlite", ".mozmsgs", ".tmp"}
SEP = b"From - "  # starts every message in an mbox file, at the beginning of a line
NEXT_SEP = re.compile(rb"\nFrom - ")
HEADER_END = re.compile(rb"\r?\n\r?\n")
MESSAGE_ID = re.compile(r"<([^<>]+)>")
STATUS = re.compile(rb"\nX-Mozilla-Status: ([0-9a-fA-F]{4})\r?\n")  # Thunderbird writes it at the top
MOZ_DELETED = 0x0008
MOZ_READ = 0x0001
MAX_DATE = 250_000_000_000  # in the year 9892; Python stops at 9999
MAX_PARSED = 2_000  # Python takes minutes over very long headers
BODY_SECONDS = 20  # how long one search may spend reading messages for `body`

_HEADER_PARSER = email.parser.BytesHeaderParser(policy=email.policy.default)
_FULL_PARSER = email.parser.BytesParser(policy=email.policy.default)


# ---------------------------------------------------------------- profile


def find_profile() -> Path:
    env = os.environ.get("THUNDERBIRD_PROFILE")
    if env:
        p = Path(env).expanduser()
        if not (p / "prefs.js").exists():
            raise RuntimeError(f"THUNDERBIRD_PROFILE={p} has no prefs.js")
        return p
    candidates = []
    for root in PROFILE_ROOTS:
        if not root.is_dir():
            continue
        for d in root.iterdir():
            prefs = d / "prefs.js"
            if prefs.exists() and ((d / "ImapMail").is_dir() or (d / "Mail").is_dir()):
                candidates.append((prefs.stat().st_mtime, d))
    if not candidates:
        raise RuntimeError("No Thunderbird profile found; set THUNDERBIRD_PROFILE")
    return max(candidates)[1]


def _read_prefs(profile: Path) -> dict[str, str]:
    prefs = {}
    pat = re.compile(r'user_pref\("([^"]+)",\s*(.+)\);')
    for line in (profile / "prefs.js").read_text(errors="replace").splitlines():
        m = pat.match(line)
        if m:
            prefs[m.group(1)] = m.group(2).strip().strip('"')
    return prefs


@dataclass
class Account:
    key: str  # directory name, e.g. imap.zoho.com or "Local Folders"
    label: str  # login / account name, e.g. someone@zoho.com
    hostname: str
    type: str
    path: Path


def list_accounts(profile: Path) -> list[Account]:
    prefs = _read_prefs(profile)
    accounts = []
    for k, v in prefs.items():
        m = re.fullmatch(r"mail\.server\.(server\d+)\.directory-rel", k)
        if not m:
            continue
        s = m.group(1)
        rel = v.replace("[ProfD]", "")
        path = profile / rel
        if not path.is_dir():
            continue
        accounts.append(
            Account(
                key=path.name,
                label=prefs.get(f"mail.server.{s}.name") or prefs.get(f"mail.server.{s}.userName", path.name),
                hostname=prefs.get(f"mail.server.{s}.hostname", ""),
                type=prefs.get(f"mail.server.{s}.type", ""),
                path=path,
            )
        )
    accounts.sort(key=lambda a: a.key)
    return accounts


def list_folders(account: Account) -> list[tuple[str, Path]]:
    """Return (folder name like "[Gmail]/All Mail", mbox path) pairs."""
    out = []

    def walk(d: Path, prefix: str):
        for p in sorted(d.iterdir()):
            if p.is_file() and p.suffix.lower() not in SKIP_SUFFIXES and not p.name.startswith("."):
                if p.stat().st_size == 0 or _looks_like_mbox(p):
                    out.append((prefix + p.name, p))
            elif p.is_dir() and p.name.endswith(".sbd"):
                walk(p, prefix + p.name[:-4] + "/")

    walk(account.path, "")
    return out


def _looks_like_mbox(p: Path) -> bool:
    try:
        with open(p, "rb") as f:
            return f.read(5) == b"From "
    except OSError:
        return False


# ---------------------------------------------------------------- index

# Scripts outside this repo read msgs directly, so add columns but don't rename or drop them.
# AUTOINCREMENT: the id of a deleted message is never given to another one.
# files.version: the version that read the folder. Older sessions leave it NULL, and in_reply_to and refs too.
# Version 3 has the columns of version 2, but reads headers differently, so every folder is read again.
SCHEMA_VERSION = 3
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, size INTEGER, mtime REAL, last_start INTEGER,"
    " version INTEGER)",
    """CREATE TABLE IF NOT EXISTS msgs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT, account TEXT, folder TEXT,
  offset INTEGER, length INTEGER, date_ts INTEGER,
  sender TEXT, recipients TEXT, subject TEXT, message_id TEXT, status INTEGER,
  in_reply_to TEXT, refs TEXT)""",
    "CREATE INDEX IF NOT EXISTS msgs_path ON msgs(path, offset)",
    "CREATE INDEX IF NOT EXISTS msgs_date ON msgs(date_ts)",
)


def _prepare(db: sqlite3.Connection) -> None:
    """Create the index, or upgrade one made by an older version. Other sessions may be doing the same."""
    if db.execute("PRAGMA user_version").fetchone()[0] >= SCHEMA_VERSION:
        return
    db.execute("BEGIN IMMEDIATE")
    with db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        old = version < 1 and db.execute("SELECT 1 FROM sqlite_master WHERE name='msgs'").fetchone()
        if old:
            db.execute("ALTER TABLE msgs RENAME TO msgs_v0")
            db.execute("DROP INDEX IF EXISTS msgs_path")
            db.execute("DROP INDEX IF EXISTS msgs_date")
        elif version == 1:
            db.execute("ALTER TABLE msgs ADD COLUMN in_reply_to TEXT")
            db.execute("ALTER TABLE msgs ADD COLUMN refs TEXT")
        # Start with no folder marked as read, so each is read again once. That fills the new columns, and brings
        # back the messages that sessions older than version 1 lost each time a folder grew.
        db.execute("DROP TABLE IF EXISTS files")
        for statement in SCHEMA:
            db.execute(statement)
        if old:
            db.execute("INSERT INTO msgs SELECT *, NULL, NULL FROM msgs_v0")
            db.execute("DROP TABLE msgs_v0")
        db.execute(f"PRAGMA user_version = {max(version, SCHEMA_VERSION)}")


class Store:
    def __init__(self, profile: Path | None = None):
        self.profile = profile or find_profile()
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(CACHE_DIR / "index.sqlite", check_same_thread=False, timeout=30)
        _prepare(self.db)
        self.db.create_function("shows", 2, lambda text, needle: needle in clean(text or "").lower())
        self.lock = threading.Lock()

    def accounts(self) -> list[Account]:
        return list_accounts(self.profile)

    def resolve(self, account: str | None, folder: str | None) -> list[tuple[Account, str, Path]]:
        """Folders matching the (case-insensitive substring) account and exact-or-substring folder filters."""
        res = []
        for a in self.accounts():
            if account and account.lower() not in a.key.lower() and account.lower() not in a.label.lower():
                continue
            folders = list_folders(a)
            if folder:
                exact = [f for f in folders if f[0].lower() == folder.lower()]
                folders = exact or [f for f in folders if folder.lower() in f[0].lower()]
            res += [(a, name, path) for name, path in folders]
        return res

    # -- indexing

    def refresh(self, targets: list[tuple[Account, str, Path]]) -> list[str]:
        """Bring these folders up to date. Returns the ones that could not be read, for not_read()."""
        failed = []
        with self.lock:
            for acct, folder, path in targets:
                try:
                    with self.db:  # saves each folder on its own, or undoes it, so other sessions never wait long
                        self._refresh_file(acct, folder, path)
                except sqlite3.Error:  # a busy or damaged index: the other folders would fail too
                    raise
                except Exception:
                    failed.append(f"{acct.label}/{folder}")
        return failed

    def _refresh_file(self, acct: Account, folder: str, path: Path) -> None:
        st = path.stat()
        key = str(path)
        seen = self.db.execute(
            "SELECT size, mtime, last_start FROM files WHERE path=? AND version>=?", (key, SCHEMA_VERSION)
        ).fetchone()
        if seen and seen[0] == st.st_size and seen[1] == st.st_mtime:
            return
        rows, flags, start, last_start = [], [], 0, 0
        if st.st_size:
            with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                if seen and st.st_size > seen[0] and self._is_unmoved(mm, key, seen[2]):
                    # Grew: Thunderbird appended. Re-scan from the last known message start.
                    start = last_start = seen[2]
                    flags = self._changed_flags(mm, key, start)
                # The scan can begin at a message, so look there as well as after each line break.
                starts = [start] if mm[start : start + len(SEP)] == SEP else []
                starts += [m.start() + 1 for m in NEXT_SEP.finditer(mm, start)]
                for i, s in enumerate(starts):
                    e = starts[i + 1] if i + 1 < len(starts) else len(mm)
                    rows.append(_header_row(mm, s, e, key, acct.key, folder))
                    last_start = s
        # A message keeps its id when its folder is indexed again, if its size and headers are the same. The
        # Message-ID alone isn't enough, because some senders use one for different messages. Without a Message-ID,
        # it must also be in the same place.
        known: dict[tuple, list[int]] = {}
        gone = self.db.execute(
            "DELETE FROM msgs WHERE path=? AND offset>=?"
            " RETURNING id, offset, length, date_ts, sender, recipients, subject, message_id",
            (key, start),
        )
        for old_id, *rest in sorted(gone.fetchall(), key=lambda r: r[0]):
            known.setdefault(_same_as(*rest), []).append(old_id)
        rows = [r for r in rows if r]
        ids = [same.pop(0) if (same := known.get(_same_as(*r[3:10]))) else None for r in rows]
        self.db.executemany(
            "INSERT INTO msgs(id, path, account, folder, offset, length, date_ts, sender, recipients,"
            " subject, message_id, status, in_reply_to, refs) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(i, *r) for i, r in zip(ids, rows)],
        )
        self.db.executemany("UPDATE msgs SET status=? WHERE id=?", flags)
        self.db.execute(
            "INSERT OR REPLACE INTO files(path, size, mtime, last_start, version) VALUES (?,?,?,?,?)",
            (key, st.st_size, st.st_mtime, last_start, SCHEMA_VERSION),
        )

    def _is_unmoved(self, mm, key: str, offset: int) -> bool:
        """Whether the message indexed at this place is still there. If not, the folder was compacted first."""
        row = self.db.execute(
            "SELECT date_ts, sender, recipients, subject, message_id FROM msgs WHERE path=? AND offset=?", (key, offset)
        ).fetchone()
        return row is not None and mm[offset : offset + len(SEP)] == SEP and _identity(mm, offset, len(mm)) == row

    def _changed_flags(self, mm, key: str, before: int) -> list[tuple[int, int]]:
        """(status, id) of earlier messages marked read or deleted since. Thunderbird changes those in place."""
        out = []
        for id, offset, status in self.db.execute(
            "SELECT id, offset, status FROM msgs WHERE path=? AND offset<?", (key, before)
        ):
            m = STATUS.search(mm, offset, offset + 300)
            if m and int(m[1], 16) != status:
                out.append((int(m[1], 16), id))
        return out

    # -- queries

    def search(
        self,
        *,
        account=None,
        folder=None,
        text=None,
        sender=None,
        recipient=None,
        subject=None,
        since=None,
        before=None,
        unread_only=False,
        picked=None,
        body=None,
        limit=25,
    ) -> dict:
        """Newest matches first: {"messages": [...], "has_more": bool, "truncated": bool}, plus "note" if incomplete.

        has_more: more messages matched than limit. truncated: a body search ran out of time before checking
        everything, so a message that isn't listed may still match.
        """
        targets = self.resolve(account, folder)
        if not targets:
            note = "No account or folder matches, so nothing was searched. See list_accounts for the names."
            return {"messages": [], "has_more": False, "truncated": False, "note": note}
        failed = self.refresh(targets)
        where = [f"path IN ({','.join('?' * len(targets))})", "(status & ?) = 0"]
        args: list = [str(t[2]) for t in targets] + [MOZ_DELETED]
        for col, val in (("sender", sender), ("recipients", recipient), ("subject", subject)):
            if val:
                where.append(f"shows({col}, ?)")  # as the results show it, and with % and _ as plain characters
                args.append(clean(val).lower())
        if text:
            cols = ("sender", "recipients", "subject")
            where.append(f"({' OR '.join(f'shows({c}, ?)' for c in cols)})")
            args += [clean(text).lower()] * 3
        if since:
            where.append("date_ts >= ?")
            args.append(_day_ts(since))
        if before:
            where.append("date_ts < ?")
            args.append(_day_ts(before))
        if unread_only:
            where.append("(status & ?) = 0")
            args.append(MOZ_READ)
        if picked is not None:  # (account, Message-ID without angle brackets) pairs, from live.select
            where.append(
                "(account, trim(message_id, '<>')) IN"
                " (SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]') FROM json_each(?))"
            )
            args.append(json.dumps(picked))
        sql = (
            "SELECT id, path, offset, length, date_ts, sender, recipients, subject, message_id, account, folder, status"
            f" FROM msgs WHERE {' AND '.join(where)} ORDER BY date_ts DESC"
        )
        with self.lock:
            cur = self.db.execute(sql, args)
            if body:  # reading takes a while, so don't keep the index locked for other sessions
                cur = cur.fetchall()
            out, seen, misses = [], set(), set()
            has_more, truncated, unreadable, checked = False, False, 0, None
            deadline = time.monotonic() + BODY_SECONDS
            for r in cur:
                # Gmail keeps copies in All Mail, Important, etc. Some senders use one Message-ID for different
                # messages, so a copy must have the same date, sender and subject too. To skip a message without
                # reading it, its length and indexed headers must equal those of a miss.
                copy = r[4:9] if r[8] else r[0]
                if copy in seen or r[3:9] in misses:
                    continue
                if body and time.monotonic() > deadline:
                    truncated = True
                    break
                checked = r[4]
                try:
                    if body and not _body_matches(_load(*r[1:4], r[4:9]), body):
                        misses.add(r[3:9])
                        continue
                except Exception:
                    unreadable += 1
                    continue
                if len(out) >= limit:
                    has_more = True
                    break
                seen.add(copy)
                out.append(
                    {
                        "id": r[0],
                        "date": _fmt_ts(r[4]),
                        "from": short(r[5]),
                        "to": short(r[6]),
                        "subject": short(r[7]),
                        "account": r[9],
                        "folder": r[10],
                    }
                )
                if body and len(out) == limit:
                    # The list is full: look only briefly for one more match, to know if there are more.
                    deadline = min(deadline, time.monotonic() + 2)
        found = {"messages": out, "has_more": has_more, "truncated": truncated or bool(failed)}
        notes = [not_read(failed)] if failed else []
        if has_more or truncated:
            # Includes the second of the last message checked, as others may share it.
            resume = datetime.fromtimestamp(checked + 1).astimezone().isoformat()
            onward = f'search again with before="{resume}", or narrow by sender, folder or date.'
        if has_more:
            notes.append(f"More messages match than the limit of {limit}. Raise limit (at most 200), {onward}")
        if truncated:
            notes.append(
                f"Time ran out after checking back to {_fmt_ts(checked)}. Older messages were not checked, so they "
                f"may match too. To check them, {onward}"
            )
        if unreadable:
            notes.append(f"{unreadable} message(s) could not be read, so their text was not checked.")
        if notes:
            found["note"] = " ".join(notes)
        return found

    def raw(self, msg_id: int) -> tuple[bytes, dict]:
        with self.lock:
            r = self.db.execute(
                "SELECT path, offset, length, account, folder, date_ts, sender, recipients, subject, message_id"
                " FROM msgs WHERE id=?",
                (msg_id,),
            ).fetchone()
        if not r:
            raise KeyError(f"No message with id {msg_id}; run a search again (the index may have been rebuilt)")
        try:
            return _load(*r[:3], r[5:]), {"account": r[3], "folder": r[4]}
        except LookupError as e:
            raise KeyError(f"Message {msg_id} moved (folder was compacted); run the search again") from e

    def message(self, msg_id: int) -> tuple[EmailMessage, dict]:
        data, meta = self.raw(msg_id)
        return _FULL_PARSER.parsebytes(data), meta


# ---------------------------------------------------------------- helpers


def not_read(folders: list[str]) -> str:
    """A note about folders that refresh could not read."""
    return f"Could not read {', '.join(folders)}, so mail there may be missing from this result or out of date."


def _identity(data, start: int, end: int) -> tuple | None:
    """What tells a message in a mail file from others: its date, sender, recipients, subject and Message-ID."""
    row = _header_row(data, start, end, "", "", "")
    return row and row[5:10]


def _same_as(offset, length, *identity) -> tuple:
    """Equal for a message before and after its folder is indexed again."""
    return (length, *identity) if identity[-1] else (offset, length, *identity)


def _load(path, offset, length, identity) -> bytes:
    """An indexed message from its mail file. Raises LookupError if another message is there now."""
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read(length)
    if not data.startswith(SEP) or _identity(data, 0, len(data)) != tuple(identity):
        raise LookupError("the folder changed")
    return _unwrap(data)


def header(msg: EmailMessage, name: str) -> str:
    """One header as text.

    Python's parser raises on some malformed headers and takes minutes over very long ones, and anyone can send
    either. Those are decoded in a simpler way instead. So are lists of message ids, which it cuts short.
    """
    raw = next((str(v) for k, v in msg.raw_items() if k.lower() == name.lower()), "")
    if len(raw) <= MAX_PARSED and name not in ("Message-ID", "In-Reply-To", "References"):
        try:
            return str(msg.get(name, "")).encode("utf-8", "replace").decode()
        except Exception:
            pass
    text = " ".join(raw.encode("utf-8", "surrogateescape").decode("utf-8", "replace").split())
    if "=?" not in text or len(text) > 5 * MAX_PARSED:
        return text
    try:
        parts = email.header.decode_header(text)
        return "".join(p if isinstance(p, str) else p.decode(charset or "ascii", "replace") for p, charset in parts)
    except Exception:  # an unknown character set or broken encoding
        return text


def message_ids(header: str) -> list[str]:
    """The ids in a Message-ID, In-Reply-To or References header, without the spaces and comments around them."""
    return ["<" + "".join(i.split()) + ">" for i in MESSAGE_ID.findall(header)]


def _header_row(mm, s, e, path, account, folder):
    chunk = mm[s : min(e, s + 65536)]
    first_nl = chunk.find(b"\n")
    if first_nl < 0:
        return None
    sep_line = chunk[:first_nl]
    hdr_bytes = chunk[first_nl + 1 :]
    m = HEADER_END.search(hdr_bytes)
    if m:
        hdr_bytes = hdr_bytes[: m.start()]
    h = _HEADER_PARSER.parsebytes(hdr_bytes + b"\r\n\r\n")

    def get(name):
        return header(h, name)

    status = 0
    try:
        status = int(get("X-Mozilla-Status") or "0", 16) & 0xFFFF
    except ValueError:
        pass
    ts = None
    try:
        ts = int(parsedate_to_datetime(get("Date")).timestamp())
        if not 0 < ts < MAX_DATE:  # the sender picks this, and an impossible date must not break search
            raise ValueError("impossible date")
    except Exception:
        try:
            when = sep_line.decode("ascii", "replace")[7:].strip()
            ts = int(datetime.strptime(when, "%a %b %d %H:%M:%S %Y").timestamp())
        except Exception:
            ts = 0
    recipients = ", ".join(x for x in (get("To"), get("Cc")) if x)
    mid = get("Message-ID")
    mid = (m[0] if (m := MESSAGE_ID.search(mid)) else mid)[:1000]
    parents = [" ".join(message_ids(get(name))) for name in ("In-Reply-To", "References")]
    return (path, account, folder, s, e - s, ts, get("From"), recipients, get("Subject"), mid, status, *parents)


def _unwrap(data: bytes) -> bytes:
    """The message itself: without the mbox "From - " separator line, and with >From lines un-escaped."""
    data = data.split(b"\n", 1)[1] if b"\n" in data else b""
    return re.sub(rb"\n>(>*From )", rb"\n\1", data)


def _body_matches(message: bytes, needle: str) -> bool:
    """Whether needle is in the text get_message shows, ignoring case and line breaks."""
    text = " ".join(body_text(_FULL_PARSER.parsebytes(message), sys.maxsize).lower().split())
    needle = " ".join(needle.lower().split())
    return needle in text or needle in without_targets(text)


def filename(part: EmailMessage) -> str:
    """An attachment's name exactly as sent. Show it with short(), and match on either."""
    try:
        return part.get_filename() or "(unnamed)"
    except Exception:  # a malformed header
        return "(unnamed)"


def attachments(msg: EmailMessage) -> list[dict]:
    out = []
    for position, part in enumerate(msg.iter_attachments(), 1):
        payload = part.get_payload(decode=True) or b""
        out.append(
            {
                "position": position,
                "filename": short(filename(part)),
                "type": short(part.get_content_type()),
                "bytes": len(payload),
            }
        )
    return out


def _day_ts(s: str) -> int:
    d = datetime.fromisoformat(s)
    return int((d if d.tzinfo else d.astimezone()).timestamp())


def _fmt_ts(ts) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else ""
