"""Builds a small made-up Thunderbird profile on disk, for testing the mail reader."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import thunderbird_mcp

# The package also has a function called store, which hides the module on normal import.
store = sys.modules["thunderbird_mcp.store"]


def message(subject, *, minute=0, body="hi", content_type="text/plain; charset=utf-8", message_id=None, **headers):
    """One message as it sits in a Thunderbird mbox file. Extra headers: list_unsubscribe="..." etc."""
    mid = f"<{subject}@example.com>" if message_id is None else message_id
    top = {
        "X-Mozilla-Status": "0000",
        "From": "Shop <news@example.com>",
        "To": "me@example.org",
        "Subject": subject,
        "Date": f"Mon, 07 Dec 2026 10:{minute:02d}:00 +0000",
        "Message-ID": mid,
        "Content-Type": content_type,
    }
    top.update({k.replace("_", "-").title(): v for k, v in headers.items()})
    lines = "".join(f"{k}: {v}\n" for k, v in top.items() if v != "")
    return f"From - Mon Dec 07 10:{minute:02d}:00 2026\n{lines}\n{body}\n\n"


def multipart(*parts):
    """(content_type, body) for a message with attachments: parts are (filename, text) pairs."""
    out = "--BB\nContent-Type: text/plain\n\nsee attached\n"
    for name, text in parts:
        out += (
            "--BB\nContent-Type: application/octet-stream\n"
            f'Content-Disposition: attachment; filename="{name}"\n\n{text}\n'
        )
    return {"content_type": 'multipart/mixed; boundary="BB"', "body": out + "--BB--\n"}


class ProfileTest(unittest.TestCase):
    """Gives each test an empty profile, index and home. Never touches the real ones."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        profile = self.tmp / "profile"
        self.mail = profile / "ImapMail" / "imap.example.org"
        self.mail.mkdir(parents=True)
        (profile / "prefs.js").write_text(
            'user_pref("mail.server.server1.directory-rel", "[ProfD]ImapMail/imap.example.org");\n'
            'user_pref("mail.server.server1.name", "me@example.org");\n'
            'user_pref("mail.server.server1.type", "imap");\n'
        )
        self.home = self.tmp / "home"
        self.home.mkdir()
        env = {"THUNDERBIRD_PROFILE": str(profile), "HOME": str(self.home)}
        for patch in (
            mock.patch.dict(os.environ, env),
            mock.patch.object(store, "CACHE_DIR", self.tmp / "cache"),
            mock.patch.object(thunderbird_mcp, "_store", None),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("THUNDERBIRD_MCP_ATTACHMENTS", None)
        # Nothing listens here, as when Thunderbird is closed. Without it, searches would ask the real Thunderbird.
        os.environ["THUNDERBIRD_MCP_SOCKET"] = str(self.tmp / "tb.sock")
        self.addCleanup(lambda: thunderbird_mcp._store and thunderbird_mcp._store.db.close())
        self._mtime = 1_800_000_000

    def without_live_state(self):
        """For tests about something else: act as if Thunderbird had nothing to add, so there is no note about it."""
        patch = mock.patch.object(thunderbird_mcp.live, "add_state", return_value=None)
        patch.start()
        self.addCleanup(patch.stop)

    def write_folder(self, name, *messages):
        """Replace a folder's file, as Thunderbird does when it compacts. Always looks changed to the index."""
        path = self.mail / name
        path.write_text("".join(messages))
        self._mtime += 10
        os.utime(path, (self._mtime, self._mtime))
        return path
