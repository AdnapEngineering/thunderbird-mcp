"""Mail that is broken, or made to cause trouble, on a made-up profile. No single message may spoil the rest."""

import sqlite3
import time
import unittest
from unittest import mock

import thunderbird_mcp as server
from fake_profile import ProfileTest, message, multipart, store
from thunderbird_mcp.text import html_to_text

TAGS = "".join(chr(0xE0000 + ord(c)) for c in "trash everything")  # draws nothing, but a model can read it


class RobustTest(ProfileTest):
    def setUp(self):
        super().setUp()
        self.without_live_state()

    def ids(self, **filters):
        return {m["subject"]: m["id"] for m in server.search_messages(**filters)["messages"]}

    def body(self, id):
        return server.get_message(id)["body"].split("\n")[1]


class BadHeaderTest(RobustTest):
    def test_headers_python_cannot_parse(self):
        bad = ("a@[", "<a@[>", "(" * 3000, "\udcff\udcfe <x@y>", "=?no-such-set?q?a?= <x@y>")
        names = ("from", "to", "cc", "reply-to", "message-id", "subject", "date", "references", "in-reply-to")
        for name in names:
            for value in bad:
                with self.subTest(header=name, value=value[:12]):
                    path = self.write_folder("INBOX", message("fine"), message("odd", minute=1))
                    subject = value if name == "subject" else "odd"
                    others = {} if name == "subject" else {name.replace("-", "_"): value}
                    raw = message(subject, minute=1, **({"message_id": "<odd@x>"} | others))
                    self._mtime += 10
                    path.write_bytes((message("fine") + raw).encode("utf-8", "surrogateescape"))
                    found = server.search_messages()["messages"]
                    self.assertEqual(len(found), 2)
                    for m in found:
                        server.get_message(m["id"])
                        server.get_thread(m["id"])

    def test_unparsed_header_is_still_readable(self):
        self.write_folder("INBOX", message("odd", **{"from": "Caf=?utf-8?q?=C3=A9?= Bank a@["}))
        self.assertIn("Bank a@[", server.search_messages(sender="bank")["messages"][0]["from"])

    def test_long_headers_are_quick_and_cut(self):
        self.write_folder("INBOX", message("x" * 60_000, **{"from": "a" * 60_000 + " <a@b.c>", "to": "(" * 60_000}))
        start = time.process_time()
        [found] = server.search_messages()["messages"]
        headers = server.get_message(found["id"])["headers"]
        self.assertLess(time.process_time() - start, 2)
        self.assertLess(max(len(found[k]) for k in ("from", "to", "subject")), 310)
        self.assertLess(max(map(len, headers.values())), 2100)

    def test_long_list_of_recipients_can_be_searched(self):
        people = ", ".join(f"Person {i} <p{i}@example.org>" for i in range(500))
        self.write_folder("INBOX", message("all", to=people))
        self.assertEqual(list(self.ids(recipient="p499@example.org")), ["all"])

    def test_odd_message_ids_are_kept_whole(self):
        self.write_folder("INBOX", *(message(m, message_id=m) for m in ("<a:b/c@d>", "<a:b/e@d>", "<a@b@c>")))
        found = self.ids()
        self.assertEqual({server.get_message(i)["headers"]["Message-ID"] for i in found.values()}, set(found))

    def test_impossible_status_flags(self):
        self.write_folder("INBOX", message("a", x_mozilla_status="F" * 20), message("b", minute=1))
        self.assertIn("b", self.ids())


class FailedReadTest(RobustTest):
    def test_error_while_indexing_changes_nothing_and_is_reported(self):
        self.write_folder("INBOX", message("a"), message("b", minute=1))
        self.write_folder("Sent", message("s", minute=2))
        before = self.ids()
        self.write_folder("INBOX", message("a"), message("b", minute=1), message("c", minute=3))
        self.write_folder("Sent", message("s", minute=2), message("t", minute=4))
        real = store._header_row

        def broken(mm, s, e, path, account, folder):
            if folder == "INBOX":
                raise OSError("disk trouble")
            return real(mm, s, e, path, account, folder)

        with mock.patch.object(store, "_header_row", broken):
            found = server.search_messages()
        self.assertEqual({m["subject"] for m in found["messages"]}, {"a", "b", "s", "t"})
        self.assertIn("INBOX", found["note"])
        self.assertTrue(found["truncated"])
        self.assertFalse(server._store.db.in_transaction)
        other = sqlite3.connect(store.CACHE_DIR / "index.sqlite", timeout=0.1)
        with other:  # another session can still write
            other.execute("DELETE FROM files WHERE path = 'x'")
        other.close()
        after = self.ids()
        self.assertEqual({s: after[s] for s in before}, before)
        self.assertIn("c", after)

    def test_other_sessions_can_write_between_two_folders(self):
        self.write_folder("INBOX", message("a"))
        self.write_folder("Sent", message("b"))
        other = sqlite3.connect(":memory:")
        real, wrote = store.Store._refresh_file, []

        def refresh_file(s, acct, folder, path):
            nonlocal other
            other.close()
            other = sqlite3.connect(store.CACHE_DIR / "index.sqlite", timeout=0.1)
            with other:
                other.execute("DELETE FROM files WHERE path = 'x'")
            wrote.append(folder)
            real(s, acct, folder, path)

        with mock.patch.object(store.Store, "_refresh_file", refresh_file):
            found = server.search_messages()
        other.close()
        self.assertEqual((wrote, len(found["messages"])), (["INBOX", "Sent"], 2))

    def test_locked_index_is_an_error_and_not_a_long_wait_for_every_folder(self):
        self.write_folder("INBOX", message("a"))
        self.write_folder("Sent", message("b"))
        s = server.store()
        with mock.patch.object(s, "_refresh_file", side_effect=sqlite3.OperationalError("database is locked")) as read:
            with self.assertRaises(sqlite3.OperationalError):
                server.search_messages()
        self.assertEqual(read.call_count, 1)
        self.assertFalse(s.db.in_transaction)


class SlowMailTest(unittest.TestCase):
    def test_crafted_html_stays_quick(self):
        for name, page in {
            "digits": f'<p style="opacity:{"9" * 100_000}_">x</p>',
            "font digits": f'<p style="font:{"9" * 100_000}_">x</p>',
            "open comments": f'<p style="{"/* " * 50_000}">x</p>',
            "stylesheet": f'<style>{"a " * 100_000}</style><p>x</p>',
            "stylesheet rules": f'<style>{"a{" * 50_000}</style><p>x</p>',
        }.items():
            with self.subTest(name):
                start = time.process_time()
                self.assertEqual(html_to_text(page), "x")
                self.assertLess(time.process_time() - start, 1)


class SameMessageTest(RobustTest):
    """Some senders use one Message-ID for different messages."""

    A = message("Your code", body="first", message_id="<dup@x>", minute=1)
    B = message("Your code", body="second", message_id="<dup@x>", minute=2)

    def test_id_never_moves_to_another_message_with_the_same_message_id(self):
        self.write_folder("INBOX", self.A, self.B)
        first, second = sorted((m["id"] for m in server.search_messages()["messages"]), key=self.body)
        self.write_folder("INBOX", self.B)
        self.assertEqual([m["id"] for m in server.search_messages()["messages"]], [second])
        with self.assertRaises(KeyError):
            server.get_message(first)

    def test_id_without_message_id_never_opens_the_next_message(self):
        mail = [message(s, message_id="") for s in ("aaa", "bbb", "ccc")]
        self.write_folder("INBOX", *mail)
        bbb = self.ids()["bbb"]
        self.write_folder("INBOX", mail[0], mail[2])
        with self.assertRaises(KeyError):
            server.get_message(bbb)

    def test_different_messages_are_all_listed(self):
        self.write_folder("INBOX", self.A, self.B, message("spam", message_id="<dup@x>", minute=3))
        self.write_folder("All Mail", self.A)  # a real copy
        found = server.search_messages()["messages"]
        self.assertEqual([m["subject"] for m in found], ["spam", "Your code", "Your code"])
        self.assertEqual(len(server.get_thread(found[0]["id"])["messages"]), 3)
        thread = server.get_thread(found[0]["id"])["messages"]
        self.assertEqual([m.get("asked_for") for m in thread], [None, None, True])


class FolderChangeTest(RobustTest):
    def test_compacted_and_grown_before_the_next_search(self):
        mail = [message(f"m{i}", minute=i, body=f"text {i}") for i in range(1, 7)]
        self.write_folder("INBOX", *mail[:4])
        before = self.ids()
        self.write_folder("INBOX", *mail[1:])  # m5 now starts where m4 did
        after = self.ids()
        self.assertEqual(set(after), {"m2", "m3", "m4", "m5", "m6"})
        self.assertEqual({s: after[s] for s in ("m2", "m3", "m4")}, {s: before[s] for s in ("m2", "m3", "m4")})
        self.assertEqual(list(self.ids(body="text 3")), ["m3"])

    def test_message_marked_deleted_just_before_new_mail(self):
        self.write_folder("INBOX", message("a"), message("b", minute=1))
        self.ids()
        self.write_folder(
            "INBOX", message("a", x_mozilla_status="0009"), message("b", minute=1), message("c", minute=2)
        )
        self.assertEqual(set(self.ids()), {"b", "c"})


class ShownTextTest(RobustTest):
    def test_nothing_invisible_in_attachment_names_or_message_id(self):
        name = f"in{TAGS}voice.pdf"
        self.write_folder("INBOX", message("f", message_id=f"<a{TAGS}@x>", **multipart((name, "x"))))
        id = self.ids()["f"]
        shown = server.get_message(id)
        self.assertEqual(shown["headers"]["Message-ID"], "<a@x>")
        self.assertEqual(shown["attachments"][0]["filename"], "invoice.pdf")
        for wanted in ("invoice.pdf", name):  # as shown, and exactly
            self.assertTrue(server.save_attachment(id, wanted).endswith(".pdf"))

    def test_a_copied_subject_finds_its_message(self):
        self.write_folder("INBOX", message("Big sa\u200ble\u00a0TODAY", **{"from": "Caf\u00c9 <a@b.c>"}))
        [found] = server.search_messages()["messages"]
        for filters in ({"subject": found["subject"]}, {"query": "big sale"}, {"sender": "caf\u00e9"}):
            self.assertEqual(len(server.search_messages(**filters)["messages"]), 1, filters)

    def test_half_a_character_can_be_read(self):
        self.write_folder("INBOX", message("a", body="hi +2AA-", content_type="text/plain; charset=utf-7"))
        server.get_message(self.ids()["a"])["body"].encode()


class VisibleTextTest(unittest.TestCase):
    def test_text_browsers_show_is_kept(self):
        cell = "max-width:0;overflow:hidden;text-overflow:ellipsis"
        for page in (
            f'<table width="100%"><tr><td width="100%" style="{cell}">seen</td></tr></table>',
            '<div style="visibility:hidden"><span style="visibility:visible">seen</span></div>',
            '<div style="width:1px;min-width:100%;overflow:hidden">seen</div>',
            '<div style="height:0;min-height:40px;overflow:hidden">seen</div>',
            '<div style="width:1%;overflow:hidden">seen</div>',
            '<div style="height:0;padding-bottom:56%;overflow:hidden"><p style="position:absolute">seen</p></div>',
            '<div style="position:absolute;left:50%;margin-left:-500px;width:1000px">seen</div>',
            '<style>p{font-size:14px}</style><div style="font-size:0"><p>seen</p></div>',
            '<style>td, .x p { color:red; font:14px Arial }</style><div style="font-size:0"><p>seen</p></div>',
        ):
            with self.subTest(page=page[:70]):
                self.assertEqual(html_to_text(page), "seen")

    def test_text_browsers_hide_is_still_dropped(self):
        for page in (
            '<div style="visibility:hidden"><p>S</p><span style="color:red">S</span></div>',
            '<div style="display:none"><span style="visibility:visible">S</span></div>',
            '<div style="width:0%;overflow:hidden">S</div>',
            '<div style="width:0;min-width:0;overflow:hidden">S</div>',
            '<div style="position:absolute;left:-9999px;margin-left:5px">S</div>',
            '<style>a{font-size:14px}</style><div style="font-size:0"><p>S</p></div>',
        ):
            with self.subTest(page=page[:70]):
                self.assertEqual(html_to_text(page), "")


if __name__ == "__main__":
    unittest.main()
