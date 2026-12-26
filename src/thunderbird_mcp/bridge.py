"""Client side of the add-on bridge, plus the preview step that guards trashing."""

from __future__ import annotations

import json
import secrets
import socket
import time
from collections import Counter

from .host import REPLY_TIMEOUT, socket_path
from .text import short

PREVIEW_TTL = 15 * 60
MAX_MESSAGES = 500
_previews: dict[str, tuple[float, list[dict]]] = {}


class BridgeError(RuntimeError):
    pass


def call(cmd: str, *, timeout: float = REPLY_TIMEOUT + 10, **args):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        try:
            s.connect(str(socket_path()))
        except OSError as e:
            raise BridgeError(
                "Can't reach the Thunderbird add-on. Thunderbird must be running with the "
                "'Thunderbird MCP Bridge' add-on enabled (setup: README.md)."
            ) from e
        try:
            s.sendall(json.dumps({"cmd": cmd, "args": args}).encode() + b"\n")
            line = s.makefile("rb").readline()
        except TimeoutError as e:
            raise BridgeError(f"Thunderbird did not answer within {timeout} seconds") from e
        except OSError:
            line = b""
    try:
        reply = json.loads(line)
    except ValueError as e:  # nothing, or only part of an answer
        raise BridgeError(
            "Thunderbird closed the connection before answering; check the mailbox before retrying"
        ) from e
    if not reply.get("ok"):
        raise BridgeError(reply.get("error") or "unknown add-on error")
    return reply["result"]


def preview(senders: list[str], account=None, since=None, before=None) -> dict:
    senders = [s.strip() for s in senders if s.strip()]
    bad = [s for s in senders if "@" not in s.strip("@") or any(c in s for c in " <>,;")]
    if not senders or bad:
        raise ValueError(f"senders must be full email addresses like news@example.com (got {bad or senders})")
    found = call("find", senders=senders, account=account, since=since, before=before, limit=MAX_MESSAGES)
    # Only what is shown is cleaned. The add-on checks the message id and address again, so those stay exact.
    messages = [{**m, "from": short(m["from"]), "subject": short(m["subject"])} for m in found["messages"]]
    out = {
        "count": len(messages),
        "by_sender": dict(Counter(f"{m['address']} in {m['account']}" for m in messages)),
        "messages": [{k: m[k] for k in ("date", "from", "subject", "account", "folder")} for m in messages],
    }
    if found["total"] > len(messages):
        out["note"] = f"{found['total']} matched; only the newest {len(messages)} are in this preview"
    if messages:
        now = time.monotonic()
        for old in [t for t, (exp, _) in _previews.items() if exp < now]:
            del _previews[old]
        token = secrets.token_hex(4)
        _previews[token] = (now + PREVIEW_TTL, messages)
        out["preview_id"] = token
    return out


def trash(preview_id: str) -> dict:
    expires, messages = _previews.pop(preview_id, (0, None))
    if messages is None or expires < time.monotonic():
        raise ValueError("Unknown, used or expired preview_id; run preview_trash again")
    keys = ("id", "headerMessageId", "address", "account", "subject")
    res = call("trash", messages=[{k: m[k] for k in keys} for m in messages])
    return {
        "moved": len(res["moved"]),
        "moved_to": dict(Counter(f"{m['account']}{m['trash']}" for m in res["moved"])),
        "failed": [{k: m[k] for k in ("account", "subject", "error")} for m in res["failed"]],
    }
