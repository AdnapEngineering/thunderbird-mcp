"""MCP server for a local Thunderbird profile: read mail, and move mail to Trash via the add-on."""

from __future__ import annotations

import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from . import bridge
from .store import Store, attachments, body_text, list_folders

mcp = MCPServer(
    "thunderbird",
    instructions=(
        "The user's Thunderbird mail (offline copies of every account). "
        "Use search_messages to find mail, then get_message with an id to read it. "
        "To clear out a sender, call preview_trash, show the user what matched, then call trash_messages. "
        "Those two use live data through the Thunderbird add-on; nothing here can delete mail permanently. "
        "The first search over a large folder builds an index and can take a minute."
    ),
)
_store: Store | None = None


def store() -> Store:
    global _store
    if _store is None:
        _store = Store()
    return _store


@mcp.tool()
def list_accounts() -> list[dict]:
    """List the mail accounts in Thunderbird and their folders (with mbox size in MB)."""
    s = store()
    out = []
    for a in s.accounts():
        out.append(
            {
                "account": a.key,
                "login": a.label,
                "type": a.type,
                "folders": [
                    {"name": name, "mb": round(p.stat().st_size / 1e6, 1)} for name, p in list_folders(a)
                ],
            }
        )
    return out


@mcp.tool()
def search_messages(
    query: str | None = None,
    sender: str | None = None,
    recipient: str | None = None,
    subject: str | None = None,
    body: str | None = None,
    account: str | None = None,
    folder: str | None = None,
    since: str | None = None,
    before: str | None = None,
    unread_only: bool = False,
    limit: int = 25,
) -> list[dict]:
    """Search mail, newest first. All filters are optional, case-insensitive substrings, combined with AND.

    query: matches sender, recipients or subject. sender/recipient/subject: match that header only.
    body: text in the message body (slower; scans up to 3000 newest candidates, so narrow with other filters).
    account: e.g. "zoho", "yahoo", "gmail", or a login address. folder: e.g. "INBOX", "Sent", "[Gmail]/All Mail".
    since/before: dates as YYYY-MM-DD (since inclusive, before exclusive).
    With no filters, returns the newest messages across every account and folder.
    """
    return store().search(
        account=account,
        folder=folder,
        text=query,
        sender=sender,
        recipient=recipient,
        subject=subject,
        since=since,
        before=before,
        unread_only=unread_only,
        body=body,
        limit=max(1, min(limit, 200)),
    )


@mcp.tool()
def get_message(id: int, max_chars: int = 20000) -> dict:
    """Read one message by the id from search_messages: headers, plain-text body and attachment list."""
    msg, meta = store().message(id)
    hdr = {k: str(msg.get(k, "")) for k in ("From", "To", "Cc", "Reply-To", "Date", "Subject", "Message-ID")}
    return {
        **meta,
        "headers": {k: v for k, v in hdr.items() if v},
        "body": body_text(msg, max_chars),
        "attachments": attachments(msg),
    }


@mcp.tool()
def save_attachment(id: int, filename: str, dest_dir: str = "~/Downloads/thunderbird-attachments") -> str:
    """Save an attachment (by filename, from get_message) to disk and return its path, so it can be read."""
    msg, _ = store().message(id)
    for part in msg.iter_attachments():
        if (part.get_filename() or "(unnamed)") == filename:
            dest = Path(dest_dir).expanduser()
            dest.mkdir(parents=True, exist_ok=True)
            target = dest / Path(filename).name
            target.write_bytes(part.get_payload(decode=True) or b"")
            return str(target)
    raise ValueError(f"No attachment named {filename!r} in message {id}")


@mcp.tool()
def preview_trash(
    senders: list[str], account: str | None = None, since: str | None = None, before: str | None = None
) -> dict:
    """List the messages from these exact sender addresses that trash_messages would move. Changes nothing.

    senders: full addresses, e.g. ["news@example.com"]; other addresses at the same domain don't match.
    account: optional, part of the account name or address. since/before: YYYY-MM-DD.
    Skips Trash, Sent, Drafts, Templates and Outbox. Returns a preview_id, valid once for 15 minutes.
    """
    return bridge.preview(senders, account=account, since=since, before=before)


@mcp.tool()
def trash_messages(preview_id: str) -> dict:
    """Move exactly the messages listed by preview_trash to their account's Trash folder.

    Only call this after the user has seen the preview or asked for these senders to be cleared.
    """
    return bridge.trash(preview_id)


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "install-addon":
        from .setup_addon import install

        install()
        return
    if len(sys.argv) > 1 and sys.argv[1] == "index":
        s = Store()
        print(f"Indexing {s.profile} ...", flush=True)
        targets = s.resolve(None, None)
        for t in targets:
            print(f"  {t[0].key}/{t[1]}", flush=True)
            s.refresh([t])
        n = s.db.execute("SELECT COUNT(*) FROM msgs").fetchone()[0]
        print(f"Done: {n} messages indexed")
        return
    mcp.run()
