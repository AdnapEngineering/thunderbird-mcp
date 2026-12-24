"""Tests get_thread and the index columns it needs, on a made-up profile."""

import sqlite3
import threading
import unittest
from unittest import mock

import thunderbird_mcp as server
from fake_profile import ProfileTest, message, store
from thunderbird_mcp import threads


def reply(subject, *parents, **headers):
    """A message that answers the last of parents, and lists them all in References."""
    refs = [f"<{p}@example.com>" for p in parents]
    return message(subject, in_reply_to=refs[-1], references=" ".join(refs), **headers)


class ThreadCase(ProfileTest):
    def setUp(self):
        super().setUp()
        self.without_live_state()

    def thread(self, subject, folder=None):
        found = server.search_messages(subject=subject, folder=folder, limit=200)["messages"]
        return server.get_thread(next(m["id"] for m in found if m["subject"] == subject))

    def subjects(self, subject, folder=None):
        return [m["subject"] for m in self.thread(subject, folder)["messages"]]


class ThreadTest(ThreadCase):
    def test_whole_conversation_from_any_message(self):
        self.write_folder("INBOX", reply("c", "a", "b", minute=3), message("a", minute=1), message("other", minute=9))
        self.write_folder("Sent", reply("b", "a", minute=2), reply("d", "a", "b", "c", minute=4))
        for asked in "abcd":
            with self.subTest(asked=asked):
                found = self.thread(asked)
                self.assertEqual([m["subject"] for m in found["messages"]], ["a", "b", "c", "d"])
                self.assertEqual([m["folder"] for m in found["messages"]], ["INBOX", "Sent", "INBOX", "Sent"])
                self.assertEqual([m["subject"] for m in found["messages"] if m.get("asked_for")], [asked])
                self.assertEqual((found["missing"], found["truncated"]), (0, False))
                self.assertNotIn("note", found)

    def test_same_fields_as_search(self):
        self.write_folder("INBOX", message("a", x_mozilla_status="0001"), message("b", minute=1))
        for listed in server.search_messages()["messages"]:
            self.assertEqual(server.get_thread(listed["id"])["messages"], [{**listed, "asked_for": True}])

    def test_same_subject_is_not_a_thread(self):
        self.write_folder("INBOX", message("hi"), message("Re: hi", minute=1))
        self.assertEqual(self.subjects("hi"), ["hi"])

    def test_unknown_id(self):
        self.write_folder("INBOX", message("a"))
        with self.assertRaisesRegex(KeyError, "run a search again"):
            server.get_thread(99)

    def test_loop(self):
        a = message("a", in_reply_to="<b@example.com>")
        self.write_folder("INBOX", a, reply("b", "a", minute=1), reply("self", "self", minute=2))
        self.assertEqual(self.subjects("a"), ["a", "b"])
        self.assertEqual(self.subjects("self"), ["self"])

    def test_two_branches(self):
        left = [reply("left", "a", minute=1), reply("left2", "a", "left", minute=3)]
        self.write_folder("INBOX", message("a"), *left, reply("right", "a", minute=2))
        self.assertEqual(self.subjects("left2"), ["a", "left", "right", "left2"])

    def test_missing_messages_are_counted(self):
        self.write_folder("INBOX", message("a"), reply("c", "a", "b", minute=2), reply("d", "b", minute=3))
        found = self.thread("d")
        self.assertEqual([m["subject"] for m in found["messages"]], ["a", "c", "d"])
        self.assertEqual(found["missing"], 1)
        self.assertIn("1 message", found["note"])

    def test_deleted_messages_are_missing(self):
        gone = reply("b", "a", minute=1, x_mozilla_status="0009")
        self.write_folder("INBOX", message("a"), gone, reply("c", "a", "b", minute=2))
        found = self.thread("c")
        self.assertEqual([m["subject"] for m in found["messages"]], ["a", "c"])
        self.assertEqual(found["missing"], 1)

    def test_asked_message_deleted_since_the_search(self):
        self.write_folder("INBOX", message("a"), reply("b", "a", minute=1))
        id = server.search_messages(subject="b")["messages"][0]["id"]
        self.write_folder("INBOX", message("a"), reply("b", "a", minute=1, x_mozilla_status="0008"))
        found = server.get_thread(id)
        self.assertEqual([m["subject"] for m in found["messages"]], ["a"])
        self.assertIn("deleted", found["note"])
        self.write_folder("Archive", reply("b", "a", minute=1))  # moved, so the copy there stands in for it
        found = server.get_thread(id)
        listed = [(m["folder"], m.get("asked_for")) for m in found["messages"]]
        self.assertEqual(listed, [("INBOX", None), ("Archive", True)])

    def test_gmail_copies_are_listed_once(self):
        (self.mail / "[Gmail].sbd").mkdir()
        a, b, c = message("a"), reply("b", "a", minute=1), reply("c", "a", "b", minute=2)
        self.write_folder("[Gmail].sbd/All Mail", a, b, c)
        self.write_folder("[Gmail].sbd/Important", a, b)
        self.write_folder("[Gmail].sbd/Sent Mail", b)
        self.write_folder("INBOX", a)
        found = self.thread("c")["messages"]
        self.assertEqual([m["folder"] for m in found], ["INBOX", "[Gmail]/Sent Mail", "[Gmail]/All Mail"])
        # The copy that was asked for is the one listed.
        self.assertEqual(self.thread("b", folder="[Gmail]/Important")["messages"][1]["folder"], "[Gmail]/Important")

    def test_messages_without_a_message_id(self):
        nameless = message("b", message_id="", minute=1, in_reply_to="<a@example.com>")
        self.write_folder("INBOX", message("a"), nameless, message("c", message_id="", minute=2))
        self.assertEqual(self.subjects("b"), ["a", "b"])
        self.assertEqual(self.subjects("a"), ["a", "b"])
        self.assertEqual(self.subjects("c"), ["c"])

    def test_messy_headers(self):
        parents = [message("a"), message("b", minute=1)]
        for header in (
            "<a@example.com> <b@example.com>",
            "<a@example.com>,<b@example.com>;",
            "<a@example.com><b@example.com>",
            "< a@example.com >\n\t<b@exam\n ple.com>",
            'Your message of "Mon, 7 Dec" <a@example.com> (was: b) <b@example.com>',
            "<<a@example.com>> <b@example.com> <cut@off",
        ):
            for name in ("in_reply_to", "references"):
                with self.subTest(header=header, name=name):
                    self.write_folder("INBOX", *parents, message("c", minute=2, **{name: header}))
                    found = self.thread("c")
                    self.assertEqual([m["subject"] for m in found["messages"]], ["a", "b", "c"])
                    self.assertEqual(found["missing"], 0)
        self.write_folder("INBOX", *parents, message("c", minute=2, in_reply_to="a@example.com, Bob's message"))
        self.assertEqual(self.subjects("c"), ["c"])

    def test_message_id_with_a_comment(self):
        odd = message("a", message_id="<a@example.com> (added by postmaster)")
        self.write_folder("INBOX", odd, reply("b", "a", minute=1))
        self.assertEqual(self.subjects("b"), ["a", "b"])


@mock.patch.object(threads, "MAX_MESSAGES", 10)
class LongThreadTest(ThreadCase):
    def test_long_thread_keeps_the_messages_around_the_one_asked_for(self):
        names = [f"m{i:02d}" for i in range(30)]
        self.write_folder("INBOX", message("m00"), *(reply(n, *names[:i], minute=i) for i, n in enumerate(names) if i))
        found = self.thread("m15")
        listed = [m["subject"] for m in found["messages"]]
        self.assertEqual(len(listed), 10)
        self.assertEqual(listed, names[int(listed[0][1:]):][:10])
        self.assertIn("m15", listed[3:7])
        self.assertTrue(found["truncated"])
        self.assertIn("10 of 30", found["note"])
        self.assertEqual(self.subjects("m29"), names[-10:])

    def test_reference_shared_by_unrelated_messages(self):
        alerts = [reply(f"alert{i:02d}", "made-up", minute=i) for i in range(30)]
        self.write_folder("INBOX", *alerts, reply("answer", "made-up", "alert07", minute=31))
        found = self.thread("alert07")
        self.assertEqual([m["subject"] for m in found["messages"]], ["alert07", "answer"])
        self.assertEqual((found["missing"], found["truncated"]), (0, True))
        self.assertIn("29 other messages", found["note"])

    def test_many_replies_to_a_message_we_have(self):
        self.write_folder("INBOX", message("root"), *(reply(f"r{i:02d}", "root", minute=i + 1) for i in range(30)))
        self.assertEqual(self.subjects("r20"), ["root", "r20"])
        self.assertEqual(self.subjects("root"), ["root", *(f"r{i:02d}" for i in range(9))])


class UpgradeTest(ProfileTest):
    def index(self):
        db = sqlite3.connect(store.CACHE_DIR / "index.sqlite")
        self.addCleanup(db.close)
        return db

    def make_v1(self, *mail):
        """An index as version 1 left it, holding every message of INBOX but the second, which it lost."""
        path = self.write_folder("INBOX", *mail)
        store.CACHE_DIR.mkdir()
        db = self.index()
        db.executescript(
            "CREATE TABLE files(path TEXT PRIMARY KEY, size INTEGER, mtime REAL, last_start INTEGER);"
            "CREATE TABLE msgs(id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT, account TEXT, folder TEXT,"
            " offset INTEGER, length INTEGER, date_ts INTEGER, sender TEXT, recipients TEXT, subject TEXT,"
            " message_id TEXT, status INTEGER);"
            "CREATE INDEX msgs_path ON msgs(path, offset); CREATE INDEX msgs_date ON msgs(date_ts);"
            "PRAGMA user_version = 1;"
        )
        offset = 0
        for i, m in enumerate(mail):
            row = store._header_row(m.encode(), 0, len(m), str(path), "imap.example.org", "INBOX")[:11]
            if i != 1:
                db.execute(self.OLD_INSERT, (40 + i, *row[:3], offset, *row[4:]))
            offset += len(m)
        db.execute("INSERT INTO msgs(id, path) VALUES (70, 'gone')")
        db.execute("DELETE FROM msgs WHERE id = 70")
        db.execute(self.OLD_FILES, (str(path), offset, path.stat().st_mtime, offset - len(mail[-1])))
        db.commit()
        return path

    OLD_INSERT = (
        "INSERT INTO msgs(id, path, account, folder, offset, length, date_ts, sender, recipients,"
        " subject, message_id, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
    )
    OLD_FILES = "INSERT OR REPLACE INTO files(path, size, mtime, last_start) VALUES (?,?,?,?)"
    MAIL = (
        message("a"),
        reply("lost", "a", minute=1),
        message("b", message_id="", minute=2),
        reply("c", "a", minute=3),
    )

    def ids(self):
        return {m["subject"]: m["id"] for m in server.search_messages()["messages"]}

    def test_upgrade_keeps_ids_and_reads_folders_again(self):
        self.make_v1(*self.MAIL)
        # 71: the id 70 was given out before, so it is not used again.
        self.assertEqual(self.ids(), {"a": 40, "lost": 71, "b": 42, "c": 43})
        self.assertEqual([m["id"] for m in server.get_thread(40)["messages"]], [40, 71, 43])

    def test_new_columns_come_last(self):
        self.make_v1(*self.MAIL)
        self.ids()
        columns = [c[1] for c in self.index().execute("PRAGMA table_info(msgs)")]
        self.assertEqual(columns[-3:], ["status", "in_reply_to", "refs"])

    def test_several_sessions_upgrade_at_once(self):
        self.make_v1(*self.MAIL)
        start, results = threading.Barrier(8), []

        def session():
            start.wait()
            s = store.Store()
            results.append([m["id"] for m in threads.find(s, 40)["messages"]])
            s.db.close()

        sessions = [threading.Thread(target=session) for _ in range(8)]
        for s in sessions:
            s.start()
        for s in sessions:
            s.join()
        self.assertEqual(results, [[40, 71, 43]] * 8)
        self.assertEqual(self.ids(), {"a": 40, "lost": 71, "b": 42, "c": 43})

    def test_folder_read_by_an_older_session_is_read_again(self):
        self.write_folder("INBOX", message("a"))
        a = self.ids()["a"]
        new = reply("b", "a", minute=1)
        path = self.write_folder("INBOX", message("a"), new)
        # An older session is first to see b, and loses a, which was last until then.
        db, row = self.index(), store._header_row(new.encode(), 0, len(new), str(path), "imap.example.org", "INBOX")
        offset = len(message("a"))
        db.execute("DELETE FROM msgs")
        db.execute(self.OLD_INSERT, (50, *row[:3], offset, *row[4:11]))
        db.execute(self.OLD_FILES, (str(path), path.stat().st_size, path.stat().st_mtime, offset))
        db.commit()
        found = server.get_thread(50)["messages"]
        self.assertEqual([(m["subject"], m["id"]) for m in found], [("a", 51), ("b", 50)])
        self.assertNotEqual(a, 50)

    def test_an_unchanged_folder_is_read_once(self):
        self.write_folder("INBOX", *self.MAIL)
        self.ids()
        with mock.patch.object(store, "_header_row", side_effect=AssertionError("read again")):
            self.assertEqual(len(self.ids()), 4)


if __name__ == "__main__":
    unittest.main()
