"""Tests read, starred and tags: the real host.py and background.js, a fake Thunderbird and a made-up profile.

Run: uv run python -m unittest discover tests   (needs node)
"""

import json
import os
import subprocess
import time
import unittest
from pathlib import Path
from unittest import mock

import thunderbird_mcp as server
from fake_profile import ProfileTest, message
from thunderbird_mcp import bridge, host, live, setup_addon

HERE = Path(__file__).parent
FOLDERS = {
    "y-inbox": "imap.example.org/INBOX",
    "g-inbox": "imap.gmail.com/INBOX",
    "g-all": "imap.gmail.com/All Mail",
}


class LiveTest(ProfileTest):
    """The same messages in the local files and in Thunderbird. The files say every message is unread."""

    def setUp(self):
        super().setUp()
        (self.mail.parent / "imap.gmail.com").mkdir()
        with open(self.mail.parents[1] / "prefs.js", "a") as prefs:
            prefs.write(
                'user_pref("mail.server.server2.directory-rel", "[ProfD]ImapMail/imap.gmail.com");\n'
                'user_pref("mail.server.server2.name", "me@gmail.com");\n'
                'user_pref("mail.account.y.server", "server1");\n'
                'user_pref("mail.account.g.server", "server2");\n'
            )
        self.files = {}

    def start_thunderbird(self, **env):
        tb = subprocess.Popen(
            ["node", str(HERE / "fake_thunderbird.js"), host.__file__],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env={**os.environ, **env},
        )

        def stop():
            tb.stdin.close()
            tb.wait(10)
            tb.stdout.close()

        self.addCleanup(stop)
        for _ in range(100):
            try:
                return bridge.call("ping")
            except bridge.BridgeError:
                time.sleep(0.05)
        self.fail("host never came up")

    def file(self, folder, subject, day="07"):
        """Put a message in the local files only."""
        path = FOLDERS[folder]
        date = f"{day} Dec 2026 12:00:00 +0000"  # midday, so it is the same day in every timezone
        self.files.setdefault(path, []).append(message(subject, message_id=f"<{subject}@x>", date=date))
        self.write_folder("../" + path, *self.files[path])

    def add(self, folder, subject, day="07", read=False, starred=False, tags=()):
        """Put a message in the local files and in Thunderbird."""
        self.file(folder, subject, day)
        state = {"read": read, "flagged": starred, "tags": list(tags)}
        bridge.call("add", folder=folder, date=f"2026-12-{day}T12:00:00Z", mid=f"{subject}@x", **state)

    def search(self, **filters):
        out = server.search_messages(**filters)
        self.note = out.get("note")
        return {m["subject"]: m for m in out["messages"]}


class StatusTest(LiveTest):
    def test_results_carry_what_thunderbird_shows(self):
        self.start_thunderbird()
        self.add("y-inbox", "one", read=True, starred=True, tags=["$label1", "jobalert"])
        self.add("y-inbox", "two", day="08")
        found = self.search()
        fields = {s: [m[k] for k in ("read", "starred", "tags")] for s, m in found.items()}
        self.assertEqual(fields, {"one": [True, True, ["Interview", "Job alert"]], "two": [False, False, []]})
        self.assertNotIn("unread", found["one"])
        self.assertIsNone(self.note)

    def test_one_call_for_all_messages(self):
        self.start_thunderbird()
        for i in range(5):
            self.add("y-inbox", f"m{i}", day=f"0{i + 1}")
        with mock.patch.object(bridge, "call", wraps=bridge.call) as call:
            self.assertTrue(all("read" in m for m in self.search().values()))
        self.assertEqual([c.args[0] for c in call.call_args_list], ["status"])
        self.assertLessEqual(call.call_args.kwargs["timeout"], 10)

    def test_the_inbox_copy_of_a_gmail_message_decides(self):
        self.start_thunderbird()
        for folder, state in (
            ("g-all", {"read": False, "starred": True, "tags": ["jobalert"]}),  # not synced since
            ("g-inbox", {"read": True}),
        ):
            self.add(folder, "justread", **state)
        self.add("g-all", "archived", read=True)
        found = self.search()
        self.assertEqual([found["justread"][k] for k in ("read", "starred", "tags")], [True, False, []])
        self.assertTrue(found["archived"]["read"])
        self.assertEqual(self.search(unread_only=True), {})
        self.assertEqual(self.search(tag="job alert"), {})
        self.assertEqual(self.search(starred_only=True), {})
        self.add("g-all", "later", read=True)
        self.add("g-inbox", "later", read=False)  # marked unread again
        self.assertEqual(list(self.search(unread_only=True)), ["later"])

    def test_same_message_in_two_accounts(self):
        self.start_thunderbird()
        self.add("y-inbox", "both", read=True)
        self.add("g-inbox", "both", read=False)
        self.assertTrue(self.search(account="imap.example.org")["both"]["read"])
        self.assertFalse(self.search(account="imap.gmail.com")["both"]["read"])
        self.assertEqual(self.search(unread_only=True)["both"]["account"], "imap.gmail.com")

    def test_message_thunderbird_does_not_have(self):
        self.start_thunderbird()
        self.add("y-inbox", "here", read=True)
        self.file("y-inbox", "gone")
        found = self.search()
        self.assertTrue(found["here"]["read"])
        self.assertFalse({"read", "starred", "tags", "unread"} & set(found["gone"]))
        self.assertRegex(self.note, "^1 of these messages")

    def test_dates_that_thunderbird_reads_differently(self):
        self.start_thunderbird()
        self.file("y-inbox", "odd date")
        bridge.call("add", folder="y-inbox", date="2026-12-08T09:00:00Z", mid="odd date@x", read=True)
        self.assertTrue(self.search()["odd date"]["read"])

    def test_message_without_a_message_id(self):
        self.start_thunderbird()
        self.write_folder("INBOX", message("bare", message_id=""))
        self.assertNotIn("read", self.search()["bare"])
        self.assertIn("1 of these messages", self.note)


class SelectTest(LiveTest):
    def setUp(self):
        super().setUp()
        self.start_thunderbird()
        self.add("y-inbox", "monday", day="04", read=True, tags=["$label1"])
        self.add("y-inbox", "tuesday", day="05", tags=["$label1", "jobalert"])
        self.add("g-all", "alert", day="06", starred=True, tags=["jobalert"])
        self.add("g-inbox", "plain", day="07")

    def test_tag_by_name_or_key_in_any_case(self):
        for tag in ("Interview", "INTERVIEW", " interview ", "$label1", "$LABEL1"):
            with self.subTest(tag=tag):
                self.assertEqual(list(self.search(tag=tag)), ["tuesday", "monday"])

    def test_filters_combine(self):
        self.assertEqual(list(self.search(tag="interview", unread_only=True)), ["tuesday"])
        self.assertEqual(list(self.search(unread_only=True)), ["plain", "alert", "tuesday"])
        self.assertEqual(list(self.search(starred_only=True)), ["alert"])
        self.assertEqual(list(self.search(tag="job alert", account="imap.gmail.com")), ["alert"])
        self.assertEqual(list(self.search(tag="job alert", folder="INBOX")), ["tuesday"])
        self.assertEqual(list(self.search(tag="job alert", query="TUES")), ["tuesday"])
        self.assertEqual(list(self.search(tag="interview", since="2026-12-05", before="2026-12-06")), ["tuesday"])
        self.assertEqual(self.search(tag="interview", account="nobody"), {})

    def test_says_when_a_match_is_not_in_the_local_files(self):
        bridge.call("add", folder="g-inbox", date="2026-12-08T12:00:00Z", mid="new@x", tags=["$label1"])
        out = server.search_messages(tag="interview", account="gmail")
        self.assertEqual((out["messages"], out["truncated"]), ([], True))
        self.assertIn("Thunderbird has 1 more", out["note"])
        out = server.search_messages(tag="job alert")
        self.assertEqual((len(out["messages"]), out["truncated"], out.get("note")), (2, False, None))

    def test_a_capped_filter_is_an_incomplete_search(self):
        with mock.patch.object(live, "MAX_SELECT", 1):
            self.assertTrue(server.search_messages(tag="interview")["truncated"])

    def test_unknown_tag_lists_the_real_ones(self):
        with self.assertRaisesRegex(bridge.BridgeError, 'No tag called "intervew".*Interview, Job alert'):
            self.search(tag="intervew")

    def test_newest_first_with_a_cap_and_the_total(self):
        got = bridge.call("select", tag="interview", limit=1)
        self.assertEqual(got["total"], 2)
        self.assertEqual([m["headerMessageId"] for m in got["messages"]], ["tuesday@x"])
        with mock.patch.object(live, "MAX_SELECT", 1):
            self.assertEqual(list(self.search(tag="interview")), ["tuesday"])
        self.assertIn("newest 1 of 2", self.note)


class WithoutLiveStateTest(LiveTest):
    def check(self, reason):
        """Reading still works, says what is missing and why, and never makes a state up."""
        self.file("y-inbox", "one")
        found = self.search()
        self.assertFalse({"read", "starred", "tags", "unread"} & set(found["one"]))
        self.assertRegex(self.note, f"read, starred and tags are left out.*{reason}")
        self.assertEqual(list(self.search(unread_only=True)), ["one"])
        self.assertRegex(self.note, f"out of date.*{reason}")
        self.assertEqual(self.note.count("left out"), 1)
        for filters in ({"tag": "interview"}, {"starred_only": True}, {"tag": "interview", "unread_only": True}):
            with self.subTest(filters=filters), self.assertRaisesRegex(bridge.BridgeError, reason):
                self.search(**filters)

    def test_thunderbird_closed(self):
        self.check("Thunderbird must be running")

    def test_older_addon(self):
        self.start_thunderbird(FAKE_OLD_ADDON="1")
        self.check("install-addon")

    def test_thunderbird_does_not_answer(self):
        self.start_thunderbird()
        with self.assertRaisesRegex(bridge.BridgeError, "did not answer within 0.1 seconds"):
            bridge.call("sleep", timeout=0.1, ms=1000)

    def test_thunderbird_quits_before_answering(self):
        self.file("y-inbox", "one")
        with mock.patch("socket.socket.connect"):  # not connected, so sending fails
            self.assertEqual(list(self.search()), ["one"])
        self.assertIn("left out", self.note)


class ManifestTest(unittest.TestCase):
    def test_addon_can_read_state_but_not_change_it(self):
        manifest = json.loads((setup_addon.EXTENSION / "manifest.json").read_text())
        self.assertEqual(manifest["version"], "0.2.0")
        self.assertEqual(
            set(manifest["permissions"]),
            {"nativeMessaging", "accountsRead", "messagesRead", "messagesMove", "messagesTagsList"},
        )


if __name__ == "__main__":
    unittest.main()
