#!/usr/bin/python3 -I
"""Native messaging host: started by Thunderbird, relays requests to the add-on.

Thunderbird talks to this process over stdin/stdout (4-byte native-endian length + JSON).
The MCP server talks to it over a private Unix socket (one JSON line each way), so any
number of Claude sessions can share the one host. Standard library only: Thunderbird runs
this file directly with the system Python, outside the project's virtualenv.
"""

import itertools
import json
import os
import socket
import struct
import sys
import threading
from pathlib import Path

REPLY_TIMEOUT = 300


def socket_path() -> Path:
    override = os.environ.get("THUNDERBIRD_MCP_SOCKET")
    if override:
        return Path(override)
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "thunderbird-mcp.sock"


class Host:
    def __init__(self, stdin, stdout):
        self.stdin, self.stdout = stdin, stdout
        self.write_lock = threading.Lock()
        self.pending: dict[int, dict] = {}
        self.ids = itertools.count(1)

    def ask(self, cmd, args):
        rid = next(self.ids)
        slot = {"event": threading.Event(), "reply": None}
        self.pending[rid] = slot
        try:
            data = json.dumps({"id": rid, "cmd": cmd, "args": args}).encode()
            with self.write_lock:
                self.stdout.write(struct.pack("=I", len(data)) + data)
                self.stdout.flush()
            if not slot["event"].wait(REPLY_TIMEOUT):
                return {"ok": False, "error": "Thunderbird did not answer in time; check the mailbox before retrying"}
            return slot["reply"]
        finally:
            self.pending.pop(rid, None)

    def read_replies(self):
        """Runs until Thunderbird closes the pipe."""
        while True:
            head = self.stdin.read(4)
            if len(head) < 4:
                return
            body = self.stdin.read(struct.unpack("=I", head)[0])
            msg = json.loads(body)
            slot = self.pending.get(msg.get("id"))
            if slot:
                slot["reply"] = {k: v for k, v in msg.items() if k != "id"}
                slot["event"].set()

    def serve_client(self, conn):
        with conn:
            try:
                line = conn.makefile("rb").readline()
                req = json.loads(line)
                reply = self.ask(req["cmd"], req.get("args") or {})
            except Exception as e:
                reply = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            try:
                conn.sendall(json.dumps(reply).encode() + b"\n")
            except OSError:
                pass  # client went away

    def accept_loop(self, server):
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=self.serve_client, args=(conn,), daemon=True).start()


def open_socket(path: Path) -> socket.socket:
    if path.exists():
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            probe.connect(str(path))
        except OSError:
            path.unlink()  # left over from a crash
        else:
            raise SystemExit("another Thunderbird is already connected")
        finally:
            probe.close()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o177)
    try:
        server.bind(str(path))
    finally:
        os.umask(old)
    server.listen(8)
    return server


def main():
    path = socket_path()
    server = open_socket(path)
    host = Host(sys.stdin.buffer, sys.stdout.buffer)
    threading.Thread(target=host.accept_loop, args=(server,), daemon=True).start()
    try:
        host.read_replies()
    finally:
        path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
