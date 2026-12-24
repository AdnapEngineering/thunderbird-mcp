"""Runs the real host.py and the real background.js against a fake Thunderbird API.

Run: uv run python -m unittest discover tests   (needs node)
"""

import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from thunderbird_mcp import bridge, host, setup_addon

HERE = Path(__file__).parent


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sock = Path(self.tmp.name) / "s.sock"
        os.environ["THUNDERBIRD_MCP_SOCKET"] = str(self.sock)
        self.sock.touch()  # a stale leftover must not stop the host
        self.tb = subprocess.Popen(
            ["node", str(HERE / "fake_thunderbird.js"), host.__file__], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        for _ in range(100):
            try:
                bridge.call("ping")
                break
            except bridge.BridgeError:
                time.sleep(0.05)
        else:
            self.fail("host never came up")

    def tearDown(self):
        self.tb.stdin.close()
        self.tb.wait(10)
        self.tb.stdout.close()
        self.tmp.cleanup()

    def state(self):
        return bridge.call("state")

    def test_preview_matches_exact_sender_and_changes_nothing(self):
        before = self.state()
        p = bridge.preview(["NEWS@shop.com"], account="yahoo")
        self.assertEqual([m["subject"] for m in p["messages"]], ["sale 2", "sale 1"])
        self.assertEqual(self.state(), before)

    def test_trash_moves_only_the_preview_and_token_is_single_use(self):
        p = bridge.preview(["news@shop.com"], account="yahoo")
        res = bridge.trash(p["preview_id"])
        self.assertEqual((res["moved"], res["failed"]), (2, []))
        s = self.state()
        self.assertEqual([s[k] for k in ("1", "2", "3", "4")], ["y-trash", "y-trash", "y-inbox", "y-trash"])
        self.assertEqual(s["10"], "g-inbox")  # other account untouched
        with self.assertRaises(ValueError):
            bridge.trash(p["preview_id"])
        self.assertEqual(bridge.preview(["news@shop.com"], account="yahoo")["count"], 0)

    def test_gmail_copies_collapse_to_the_inbox_one(self):
        p = bridge.preview(["news@shop.com"], account="gmail")
        self.assertEqual([m["folder"] for m in p["messages"]], ["/INBOX"])
        bridge.trash(p["preview_id"])
        self.assertEqual(self.state()["10"], "g-trash")

    def test_reused_id_is_not_moved(self):
        for now in ({"headerMessageId": "other@x"}, {"author": "Friend <friend@home.org>"}):
            with self.subTest(now=now):
                p = bridge.preview(["orders@shop.com"], account="yahoo")
                bridge.call("swap", id=3, **now)
                res = bridge.trash(p["preview_id"])
                self.assertEqual((res["moved"], len(res["failed"])), (0, 1))
                self.assertEqual(self.state()["3"], "y-inbox")

    def test_only_mail_that_may_be_cleared_out_is_found(self):
        # The fake also has mail from this sender in Sent, Drafts, Templates, Outbox, an old folder in Trash and a
        # saved search, and mail from a sender whose address only ends the same.
        p = bridge.preview(["news@shop.com"])
        self.assertEqual({m["folder"] for m in p["messages"]}, {"/Inbox", "/INBOX"})
        self.assertEqual({m["from"] for m in p["messages"]}, {"Shop <news@shop.com>", "news@shop.com"})
        self.assertEqual(p["count"], 3)

    def test_preview_expires(self):
        p = bridge.preview(["news@shop.com"], account="yahoo")
        late = time.monotonic() + bridge.PREVIEW_TTL + 1
        with mock.patch.object(bridge.time, "monotonic", return_value=late), self.assertRaises(ValueError):
            bridge.trash(p["preview_id"])
        self.assertEqual(self.state()["1"], "y-inbox")

    def test_cut_off_answer_is_a_bridge_error(self):
        path = Path(self.tmp.name) / "cut.sock"
        with socket.socket(socket.AF_UNIX) as server, mock.patch.dict(os.environ, THUNDERBIRD_MCP_SOCKET=str(path)):
            server.bind(str(path))
            server.listen()

            def answer():
                conn, _ = server.accept()
                with conn:
                    conn.recv(1000)
                    conn.sendall(b'{"ok": true, "resu')

            thread = threading.Thread(target=answer)
            thread.start()
            with self.assertRaises(bridge.BridgeError):
                bridge.call("ping")
            thread.join()

    def test_dates_and_bad_input(self):
        self.assertEqual(bridge.preview(["news@shop.com"], account="yahoo", since="2026-12-02")["count"], 1)
        for bad in ([], ["shop.com"], ["@shop.com"], [""]):
            with self.assertRaises(ValueError):
                bridge.preview(bad)
        with self.assertRaises(bridge.BridgeError):
            bridge.preview(["a@b.com"], account="nope")

    def test_socket_is_private(self):
        self.assertEqual(self.sock.stat().st_mode & 0o777, 0o600)


class SetupTest(unittest.TestCase):
    def test_install_files(self):
        with tempfile.TemporaryDirectory() as d:
            m = json.loads(setup_addon.register_host(Path(d) / "hosts").read_text())
            self.assertTrue(os.access(m["path"], os.X_OK))
            with zipfile.ZipFile(setup_addon.build_xpi(Path(d))) as z:
                man = json.loads(z.read("manifest.json"))
            self.assertNotIn("messagesDelete", man["permissions"])
            self.assertEqual(m["allowed_extensions"], [man["browser_specific_settings"]["gecko"]["id"]])


if __name__ == "__main__":
    unittest.main()
